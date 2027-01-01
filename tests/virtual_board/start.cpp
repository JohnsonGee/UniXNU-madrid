// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Runs iokit/Peripherals.cpp of the board on stand-ins for XNU, as far as it gets on the virtual
// board. Every window is mapped to an address that no program can have, so the first access to a
// register ends the process. No ABI of XNU is inferred from it.
//
// usage: start CASE COMPATIBLE, with the property of the root node as hexadecimal digits
#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>

#define EXPECT(x) do { if (!(x)) { std::fprintf(stderr, "line %d: %s\n", __LINE__, #x); std::exit(2); } } while (0)

using IOReturn = int;
using IOOptionBits = unsigned;
using IOByteCount = uint64_t;
using addr64_t = uint64_t;
enum { kIOReturnSuccess, kIOReturnNotReady, kIODirectionInOut = 3, kIOMapInhibitCache = 0x100,
       kIOMemoryPhysicallyContiguous = 0x10, kIOMemoryMapperNone = 0x800 };
static void *const kernel_task = nullptr;
static const int gIODTPlane = 0;

static unsigned char compatible[256];
static size_t compatibleBytes;
static bool refuseMap;
static int live, maps, registered, stops;
static uint32_t timeout;

struct OSObject {
    int references = 1;
    OSObject() { ++live; }
    virtual ~OSObject() { --live; }
    void retain() { ++references; }
    void release() { if (!--references) free(); }
    virtual void free() { delete this; }
};
#define OSSafeReleaseNULL(p) do { if (p) (p)->release(); (p) = nullptr; } while (0)
#define OSDynamicCast(type, object) dynamic_cast<type *>(object)
#define OSDeclareDefaultStructors(type)
#define OSDefineMetaClassAndStructors(type, base)

struct OSData : OSObject {
    const void *getBytesNoCopy() const { return compatible; }
    unsigned getLength() const { return unsigned(compatibleBytes); }
};
struct IORegistryEntry : OSObject {
    OSData data;
    static IORegistryEntry *fromPath(const char *path, int)
    {
        EXPECT(!std::strcmp(path, "/"));
        return new IORegistryEntry;
    }
    OSObject *getProperty(const char *name)
    {
        EXPECT(!std::strcmp(name, "compatible"));
        return &data;
    }
};
class IOService : public OSObject {
public:
    virtual bool start(IOService *provider) { return provider; }
    virtual void stop(IOService *) { ++stops; }
    void registerService() { ++registered; }
    bool setProperty(const char *name, unsigned long long value, unsigned bits)
    {
        return !std::strcmp(name, "TouchRunning") && !value && bits == 32;
    }
    OSObject *getProperty(const char *) { return nullptr; }
    static IOService *getResourceService() { static IOService resources; return &resources; }
};
struct IOMemoryMap : OSObject {
    uint64_t address;
    explicit IOMemoryMap(uint64_t where) : address(where) { ++maps; }
    ~IOMemoryMap() override { --maps; }
    uint64_t getVirtualAddress() const { return 0xdead000000000000 | address; }
};
struct IOMemoryDescriptor : OSObject {
    uint64_t address, bytes;
    static IOMemoryDescriptor *withAddressRange(uint64_t address, uint64_t bytes, IOOptionBits direction, void *task)
    {
        EXPECT(direction == kIODirectionInOut && !task);
        auto *range = new IOMemoryDescriptor;
        range->address = address;
        range->bytes = bytes;
        return range;
    }
    IOMemoryMap *map(IOOptionBits options)
    {
        EXPECT(options == kIOMapInhibitCache);
        if (refuseMap && maps == 5) return nullptr;
        std::printf("window %#llx %#llx\n", static_cast<unsigned long long>(address),
                    static_cast<unsigned long long>(bytes));
        return new IOMemoryMap(address);
    }
};
struct IOBufferMemoryDescriptor : OSObject {
    alignas(4096) char data[4096];
    static IOBufferMemoryDescriptor *inTaskWithPhysicalMask(void *, IOOptionBits, uint64_t, uint64_t)
    {
        return new IOBufferMemoryDescriptor;
    }
    addr64_t getPhysicalSegment(unsigned, IOByteCount *length, IOOptionBits) { return *length = 0; }
    void *getBytesNoCopy() { return data; }
};
struct IOTimerEventSource : OSObject {
    using Action = void (*)(OSObject *, IOTimerEventSource *);
    OSObject *owner;
    Action action;
    static IOTimerEventSource *last;
    static IOTimerEventSource *timerEventSource(OSObject *owner, Action action)
    {
        last = new IOTimerEventSource;
        last->owner = owner;
        last->action = action;
        return last;
    }
    void setTimeoutMS(uint32_t ms) { timeout = ms; }
};
IOTimerEventSource *IOTimerEventSource::last;
struct IOWorkLoop : OSObject {
    using Action = IOReturn (*)(OSObject *, void *, void *, void *, void *);
    static IOWorkLoop *workLoop() { return new IOWorkLoop; }
    IOReturn addEventSource(IOTimerEventSource *) { return kIOReturnSuccess; }
    void removeEventSource(IOTimerEventSource *) {}
    IOReturn runAction(Action action, OSObject *owner, void *argument)
    {
        return action(owner, argument, nullptr, nullptr, nullptr);
    }
};

static void IODelay(unsigned) {}
static void IOSleep(unsigned) {}
static uint64_t mach_absolute_time() { return 1; }
static void *IOMallocData(size_t bytes) { return std::malloc(bytes); }
static void IOFreeData(void *data, size_t) { std::free(data); }
__attribute__((format(printf, 1, 2))) static void IOLog(const char *format, ...)
{
    va_list arguments;
    va_start(arguments, format);
    std::vprintf(format, arguments);
    va_end(arguments);
}

// The host may have another architecture. None of this is reached before the first access.
#if !defined(__aarch64__)
#define __builtin_arm_dmb(kind) ((void)(kind))
#define __builtin_arm_dsb(kind) ((void)(kind))
#define __asm__ if (0) __asm
#endif
#include "iokit/Peripherals.cpp"
#undef __asm__

bool mdr_digitizer_register() { return false; }
MdrDigitizer *mdr_digitizer_open(IOService *, const MdrTouchProfile *, geni_spi *) { return nullptr; }
MdrTouchResult mdr_digitizer_irq(MdrDigitizer *, uint64_t, uint64_t) { return {}; }
MdrTouchResult mdr_digitizer_retry(MdrDigitizer *, uint64_t) { return {}; }
bool mdr_digitizer_close(MdrDigitizer **, uint64_t, uint64_t) { return false; }

int main(int count, char **words)
{
    EXPECT(count == 3);
    std::setvbuf(stdout, nullptr, _IONBF, 0);
    for (const char *at = words[2]; *at; at += 2) {
        const char digits[3] = { at[0], at[1], 0 };
        EXPECT(at[1] && compatibleBytes < sizeof(compatible));
        compatible[compatibleBytes++] = static_cast<unsigned char>(std::strtoul(digits, nullptr, 16));
    }
    refuseMap = !std::strcmp(words[1], "no-map");
    IOService provider;
    auto *service = new MdrPeripherals;
    const bool started = service->start(&provider);
    std::printf("start %d, registered %d, stopped %d, timer %u\n", started, registered, stops, timeout);
    if (!started) {
        service->release();
        EXPECT(!maps);
        return 0;
    }
    timeout = 0;
    IOTimerEventSource::last->action(IOTimerEventSource::last->owner, IOTimerEventSource::last);
    std::printf("next %u\n", timeout);
    if (!std::strcmp(words[1], "borrow")) {  // as iokit/Battery.cpp does
        const bool lent = mdr_peripherals_run([](void *, MdrPower *) {}, nullptr);
        std::printf("lent %d\n", lent);
    }
    return 0;
}
