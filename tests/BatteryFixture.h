// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Just enough of XNU for iokit/Battery.cpp on a host, with real threads and a lock
// that knows its owner. Time runs SPEED times as fast. No ABI is inferred from it.
#pragma once
#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cstdarg>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <list>
#include <map>
#include <mutex>
#include <string>
#include <thread>

struct host;  // names of mach/mach_types.h
struct task;
struct thread;
struct processor;
using IOReturn = int;
using kern_return_t = int;
using wait_result_t = int;
using AbsoluteTime = uint64_t;
using clock_sec_t = unsigned long;
using clock_nsec_t = unsigned;
enum { KERN_SUCCESS, THREAD_UNINT = 0, THREAD_AWAKENED = 0, THREAD_TIMED_OUT = 1 };
enum { SPEED = 50 };

[[noreturn]] inline void fail(const char *what)
{
    std::fprintf(stderr, "%s\n", what);
    std::fflush(stderr);
    std::_Exit(1);
}
#define EXPECT(x) do { if (!(x)) fail("battery.cpp:" + std::to_string(__LINE__) + ": " #x); } while (0)
[[noreturn]] inline void fail(const std::string &what) { fail(what.c_str()); }

// Time

inline uint64_t mach_absolute_time()
{
    static const auto start = std::chrono::steady_clock::now();
    return SPEED * uint64_t(std::chrono::nanoseconds(std::chrono::steady_clock::now() - start).count()) + 1;
}
inline void absolutetime_to_nanoseconds(uint64_t in, uint64_t *out) { *out = in; }
inline void nanoseconds_to_absolutetime(uint64_t in, uint64_t *out) { *out = in; }
inline void clock_get_calendar_nanotime(clock_sec_t *s, clock_nsec_t *ns) { *s = 1800000000, *ns = 5; }
inline void IOSleep(unsigned ms) { std::this_thread::sleep_for(std::chrono::microseconds(1000ull * ms / SPEED)); }
inline void IODelay(unsigned) {}

// Memory and threads

inline std::atomic<long> allocated;
inline void *IOMallocZero(size_t n) { allocated += long(n); return std::calloc(1, n); }
inline void IOFree(void *p, size_t n) { allocated -= long(n); std::free(p); }
using thread_t = const void *;
using thread_continue_t = void (*)(void *, wait_result_t);
inline thread_t current_thread() { static thread_local char self; return &self; }
inline std::atomic<unsigned> threads;
inline kern_return_t kernel_thread_start(thread_continue_t f, void *context, thread_t *out)
{
    ++threads;
    *out = nullptr;
    std::thread([=] { f(context, 0); --threads; }).detach();
    return KERN_SUCCESS;
}
inline void thread_deallocate(thread_t) {}
extern "C" inline kern_return_t thread_terminate(thread_t) { return KERN_SUCCESS; }

// The lock. Only its owner may wait, wake or unlock.
struct IOLock {
    std::mutex mutex;
    std::condition_variable changed;
    std::atomic<thread_t> owner{};
    struct Waiter { const void *event; bool woken; };
    std::list<Waiter> waiters;
};
inline IOLock *IOLockAlloc() { return new IOLock; }
inline void IOLockFree(IOLock *lock) { delete lock; }
inline void IOLockLock(IOLock *l)
{
    EXPECT(l->owner != current_thread());
    l->mutex.lock();
    l->owner = current_thread();
}
inline void IOLockUnlock(IOLock *l)
{
    EXPECT(l->owner == current_thread());
    l->owner = nullptr;
    l->mutex.unlock();
}
inline int IOLockSleepDeadline(IOLock *l, void *event, AbsoluteTime deadline, unsigned)
{
    EXPECT(l->owner == current_thread());
    const auto waiter = l->waiters.insert(l->waiters.end(), {event, false});
    l->owner = nullptr;
    std::unique_lock<std::mutex> held(l->mutex, std::adopt_lock);
    while (!waiter->woken) {
        if (deadline == UINT64_MAX) l->changed.wait(held);
        else {
            const uint64_t now = mach_absolute_time();
            if (now >= deadline) break;
            l->changed.wait_for(held, std::chrono::nanoseconds((deadline - now) / SPEED + 1));
        }
    }
    held.release();
    l->owner = current_thread();
    const bool woken = waiter->woken;
    l->waiters.erase(waiter);
    return woken ? THREAD_AWAKENED : THREAD_TIMED_OUT;
}
inline int IOLockSleep(IOLock *l, void *event, unsigned how) { return IOLockSleepDeadline(l, event, UINT64_MAX, how); }
inline void IOLockWakeup(IOLock *l, void *event, bool one)
{
    EXPECT(l->owner == current_thread());
    for (auto &w : l->waiters) if (w.event == event && !w.woken) {
        w.woken = true;
        if (one) break;
    }
    l->changed.notify_all();
}

// Objects

#pragma clang diagnostic ignored "-Woverloaded-virtual"  // as in OSObject.h
struct OSObject {
    long value = 0;
    std::string text;
    virtual ~OSObject() = default;
    virtual bool init() { return true; }
    void retain() {}
    void release() { --live; delete this; }
    static inline std::atomic<int> live;
};
struct OSSymbol : OSObject {
    static const OSSymbol *withCString(const char *s) { auto *o = new OSSymbol; o->text = s; ++live; return o; }
    void release() const { const_cast<OSSymbol *>(this)->OSObject::release(); }
};
struct OSNumber : OSObject {
    static OSNumber *withNumber(unsigned long long v, unsigned bits)
    {
        EXPECT(bits == 32);
        auto *o = new OSNumber;
        o->value = int32_t(v);
        ++live;
        return o;
    }
};
struct OSBoolean : OSObject { explicit OSBoolean(bool v) { value = v; } };
inline OSBoolean isTrue(true), isFalse(false);
inline OSBoolean *const kOSBooleanTrue = &isTrue, *const kOSBooleanFalse = &isFalse;
#define OSSafeReleaseNULL(x) do { if (x) (x)->release(); (x) = nullptr; } while (0)
#define OSDeclareDefaultStructors(type) public: type() = default; private:
#define OSDefineMetaClassAndStructors(type, base)
#define kIOPMFullyChargedKey "FullyCharged"
#define kIOPMPSBatteryTemperatureKey "Temperature"

struct OSDictionary : OSObject {};
struct IOService : OSObject {
    OSDictionary *table = nullptr;
    virtual bool init(OSDictionary *dictionary = nullptr)
    {
        if (dictionary) table = dictionary;
        return OSObject::init();
    }
    virtual bool start(IOService *) { ++starts; return true; }
    virtual void stop(IOService *) { ++stops; }
    void registerService() { ++registered; }
    static inline std::atomic<int> starts, stops, registered;
};

// What powerd would read
inline std::mutex shownLock;
inline std::map<std::string, long> shown;
inline std::atomic<int> updates;

struct IOPMPowerSource : IOService {
    std::map<std::string, long> properties;
    bool made = false;  // the table for these, which only this init makes
    bool init() override { return made = IOService::init(); }
    void set(const std::string &name, long value) { EXPECT(made); properties[name] = value; }
    void setPSProperty(const OSSymbol *key, OSObject *value) { set(key->text, value->value); }
#define SETTER(name, type) void set##name(type value) { set(#name, long(value)); }
    SETTER(ExternalConnected, bool) SETTER(ExternalChargeCapable, bool) SETTER(BatteryInstalled, bool)
    SETTER(IsCharging, bool) SETTER(AtWarnLevel, bool) SETTER(AtCriticalLevel, bool) SETTER(CurrentCapacity, unsigned)
    SETTER(MaxCapacity, unsigned) SETTER(TimeRemaining, int) SETTER(Amperage, int) SETTER(Voltage, unsigned)
    SETTER(CycleCount, unsigned)
#undef SETTER
    void updateStatus()
    {
        std::lock_guard<std::mutex> hold(shownLock);
        shown = properties;
        ++updates;
    }
};

inline std::mutex logLock;
inline std::string logged;
inline void IOLog(const char *format, ...)
{
    char line[512];
    va_list list;
    va_start(list, format);
    std::vsnprintf(line, sizeof line, format, list);
    va_end(list);
    std::lock_guard<std::mutex> hold(logLock);
    logged += line;
}
