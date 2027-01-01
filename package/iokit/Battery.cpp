// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// The battery as iOS reads it, and the kernel side of the vendor's charging modules. powerd
// finds every IOPMPowerSource. Without modules this only reports the fuel gauge, and the
// charging firmware goes on with the limits that the boot firmware left. It matches the
// charger node of dts/madrid.dts, which is disabled.
//
// One lock guards the modules, the bus and the channel to the firmware, as charging/linux/LinuxPort.h
// asks for. The thread that holds it may wait for the peripherals. Nothing that runs
// there takes this lock.
#include <IOKit/IOLib.h>
#include <IOKit/IOLocks.h>
#include <IOKit/IOService.h>
#include <IOKit/pwr_mgt/IOPM.h>
#include <IOKit/pwr_mgt/IOPMPowerSource.h>
#include <kern/clock.h>
#include <kern/thread.h>
#include <string.h>
#include "charging/ChargerBus.h"
#include "charging/ChargePolicy.h"
#include "iokit/Peripherals.h"
#include "charging/SoccpLink.h"
#include "board/BoardData.inc"
#include "charging/linux/LinuxPort.h"

// kern/thread.h shows it only to osfmk.
extern "C" kern_return_t thread_terminate(thread_t thread);

class MdrBattery : public IOPMPowerSource {
    OSDeclareDefaultStructors(MdrBattery)

    bool published = false, external = false, charging = false, full = false;
    unsigned percent = 0, misses = 0;
    uint64_t updated = 0;

    void report();
    void show(const MdrGauge &gauge, const mdr_charge_state &state, bool managed);
    void property(const char *name, uint64_t value);
    void property(const char *name, bool value);
public:
    void run();
    bool init(OSDictionary *dictionary) override;
    bool start(IOService *provider) override;
    void stop(IOService *provider) override;
};

OSDefineMetaClassAndStructors(MdrBattery, IOPMPowerSource)

namespace {
constexpr uint64_t MS = 1000000, SECOND = 1000 * MS;
enum {
    ATTEMPTS = 60,       // one per second until the bus of the gauge is ready
    POLLS = 2000,        // 20 ms, as long as the largest transfer with a stretched clock
    LOCK_POLLS = 1000,
};

// There is one battery. Modules and threads cannot be unloaded, so this stays.
struct {
    IOLock *lock;
    MdrBattery *battery;
    MdrCharger charger;
    MdrSoccp soccp;
    void *irq;           // of the charge pump, for linux_irq
    uint64_t answer_by;  // an answer of the firmware is expected until then
    bool running, stopped, pump_off;
} shared;

struct Start {
    void (*function)(void *);
    void *context;
    bool module;
};

[[noreturn]] void park()
{
    for (;;) IOSleep(3600 * 1000);
}

// Give up the lock for a while, without the modules.
bool rest(const void *channel, uint64_t deadline)
{
    void *const event = const_cast<void *>(channel);
    if (deadline == LINUX_PORT_FOREVER) {
        IOLockSleep(shared.lock, event, THREAD_UNINT);
        return true;
    }
    AbsoluteTime end;
    nanoseconds_to_absolutetime(deadline, &end);
    return IOLockSleepDeadline(shared.lock, event, end, THREAD_UNINT) != THREAD_TIMED_OUT;
}

void enter(void *parameter, wait_result_t)
{
    const Start start = *static_cast<Start *>(parameter);
    linux_port_free(parameter, sizeof start);
    IOLockLock(shared.lock);
    if (!shared.stopped) {
        if (start.module) linux_thread(start.function, start.context);
        else start.function(start.context);
    }
    IOLockUnlock(shared.lock);
    thread_terminate(current_thread());
}

bool spawn(void (*function)(void *), void *context, bool module)
{
    auto *const start = static_cast<Start *>(linux_port_alloc(sizeof(Start)));
    if (!start) return false;
    *start = {function, context, module};
    thread_t thread;
    if (kernel_thread_start(enter, start, &thread) != KERN_SUCCESS) {
        linux_port_free(start, sizeof *start);
        return false;
    }
    thread_deallocate(thread);
    return true;
}

void sleepMs(unsigned ms) { IOSleep(ms); }

// The handlers of the modules may wait for an answer, which this thread could not fetch.
void opened(void *, bool up)
{
    IOLog("MdrBattery: charging firmware %s\n", up ? "connected" : "disconnected");
    spawn([](void *now) { linux_glink_state(now != nullptr); }, up ? &shared : nullptr, false);
}

void receive(void *, const void *message, uint32_t bytes)
{
    // Another answer may be on its way.
    const uint64_t soon = linux_port_time() + 20 * MS;
    if (shared.answer_by > soon) shared.answer_by = soon;
    linux_glink_receive(message, bytes);
}

// Load the modules, then carry messages and interrupts to them.
void modules(void *)
{
    if (!linux_start() || !mdr_charge_start(MDR_CHARGE_PUMP)) {
        IOLog("MdrBattery: charging modules did not start\n");
        return;
    }
    shared.running = true;
    MdrSoccpOwner owner{};
    bool link = mdr_peripherals_io(MDR_SMEM_WINDOW, LOCK_POLLS, &owner.memory) &&
                mdr_peripherals_io(MDR_LOCKS_WINDOW, LOCK_POLLS, &owner.locks) &&
                mdr_peripherals_io(MDR_IPCC_WINDOW, LOCK_POLLS, &owner.ipcc);
    owner.memory_bytes = mdr_power_window(MDR_SMEM_WINDOW)->bytes;
    owner.opened = opened;
    owner.receive = receive;
    link = link && mdr_soccp_open(&shared.soccp, &owner);
    if (!link) IOLog("MdrBattery: no channel to the charging firmware\n");
    for (uint64_t next_irq = 0;;) {
        if (link && !mdr_soccp_run(&shared.soccp)) {
            IOLog("MdrBattery: channel to the charging firmware failed\n");
            link = false;
        }
        const uint64_t now = linux_port_time();
        mdr_charge_state state;
        mdr_charge_read(&state);
        const uint64_t idle = (state.online ? 20 : 100) * MS;
        if (shared.irq && now >= next_irq) {
            next_irq = now + idle;
            if (mdr_charger_fired(&shared.charger)) linux_irq(shared.irq);
        }
        linux_port_wait(&shared.soccp, now + (link && now < shared.answer_by ? MS : idle));
    }
}
}  // namespace

// What the modules need, see charging/linux/LinuxPort.h

uint64_t linux_port_time(void)
{
    uint64_t now;
    absolutetime_to_nanoseconds(mach_absolute_time(), &now);
    return now;
}

uint64_t linux_port_clock(void)
{
    clock_sec_t seconds;
    clock_nsec_t nanoseconds;
    clock_get_calendar_nanotime(&seconds, &nanoseconds);
    return seconds * SECOND + nanoseconds;
}

void *linux_port_alloc(size_t size) { return IOMallocZero(size); }
void linux_port_free(void *memory, size_t size) { IOFree(memory, size); }
bool linux_port_thread(void (*function)(void *), void *context) { return spawn(function, context, true); }
uintptr_t linux_port_self(void) { return reinterpret_cast<uintptr_t>(current_thread()); }

bool linux_port_wait(const void *channel, uint64_t deadline)
{
    const bool woken = rest(channel, deadline);
    if (shared.stopped) {
        IOLockUnlock(shared.lock);
        park();
    }
    return woken;
}

void linux_port_wake(const void *channel) { IOLockWakeup(shared.lock, const_cast<void *>(channel), false); }

void linux_port_delay(uint64_t nanoseconds) { IODelay(unsigned((nanoseconds + 999) / 1000)); }

void linux_port_log(const char *text, size_t length)
{
    while (length && text[length - 1] == '\n') --length;
    IOLog("charging: %.*s\n", int(length), text);
}

// The phone goes on without the modules. The charging firmware keeps its last limits and
// has protections of its own. The charge pump has nobody who watches it, so stop it.
void linux_port_stop(const char *reason)
{
    shared.pump_off = mdr_charge_halt();
    IOLog("MdrBattery: charging modules stopped: %s, charge pump %s\n", reason,
          shared.pump_off ? "off" : "does not answer");
    shared.stopped = true;
    IOLockUnlock(shared.lock);
    park();
}

int linux_port_gpio(uint32_t controller, unsigned pin, enum linux_port_gpio request)
{
    static_assert(int(LINUX_GPIO_INPUT) == MDR_PIN_INPUT && int(LINUX_GPIO_LOW) == MDR_PIN_LOW &&
                  int(LINUX_GPIO_HIGH) == MDR_PIN_HIGH, "the same requests");
    return mdr_charger_pin(&shared.charger, controller, pin, MdrChargerPin(request));
}

bool linux_port_irq(uint32_t controller, unsigned pin, void *cookie)
{
    if (shared.irq || mdr_charger_watch(&shared.charger, controller, pin)) return false;
    shared.irq = cookie;
    return true;
}

int linux_port_adc(const char *device, const char *channel, int *value)
{
    return strcmp(device, "thermal-zones") ? -19 : mdr_charger_temperature(&shared.charger, channel, value);
}

void linux_port_changed(const char *) { linux_port_wake(shared.battery); }

int mdr_charge_i2c(uint32_t bus, uint8_t address, const uint8_t *out, unsigned out_bytes, uint8_t *in,
                        unsigned in_bytes)
{
    return bus == mdr_power_window(MDR_CHARGER_WINDOW)->address
               ? mdr_charger_i2c(&shared.charger, address, out, out_bytes, in, in_bytes) : -19;
}

int mdr_charge_glink(const void *message, size_t length)
{
    const uint64_t end = linux_port_time() + SECOND;
    for (;;) {
        const int result = length > MDR_SOCCP_SEND ? -22
                                                     : mdr_soccp_send(&shared.soccp, message, uint32_t(length));
        const uint64_t now = linux_port_time();
        shared.answer_by = now + SECOND;
        linux_port_wake(&shared.soccp);
        if (result != -11 || now >= end) return result;
        linux_port_wait(&shared.answer_by, now + MS);  // for a buffer of the firmware
    }
}

// The power source

void MdrBattery::property(const char *name, uint64_t value)
{
    const OSSymbol *key = OSSymbol::withCString(name);
    OSNumber *number = OSNumber::withNumber(value, 32);
    if (key && number) setPSProperty(key, number);
    OSSafeReleaseNULL(number);
    OSSafeReleaseNULL(key);
}

void MdrBattery::property(const char *name, bool value)
{
    const OSSymbol *key = OSSymbol::withCString(name);
    if (key) setPSProperty(key, value ? kOSBooleanTrue : kOSBooleanFalse);
    OSSafeReleaseNULL(key);
}

void MdrBattery::show(const MdrGauge &gauge, const mdr_charge_state &state, bool managed)
{
    const uint64_t now = linux_port_time();
    // Without the modules only the current tells that a charger is connected.
    const bool connected = managed ? state.online : gauge.milliamps > 0;
    const bool fills = gauge.milliamps > 0 && connected;
    const bool done = managed ? state.full : connected && gauge.percent == 100;
    const unsigned level = managed && state.percent <= 100 ? state.percent : unsigned(gauge.percent);
    if (published && connected == external && fills == charging && done == full && level == percent &&
        now < updated + 20 * SECOND) return;
    external = connected;
    charging = fills;
    full = done;
    percent = level;
    updated = now;

    setBatteryInstalled(true);
    setExternalConnected(connected);
    setExternalChargeCapable(connected);
    setIsCharging(fills && !done);
    property(kIOPMFullyChargedKey, done);
    setCurrentCapacity(level);
    setMaxCapacity(100);
    setAtWarnLevel(!connected && level <= 10);
    setAtCriticalLevel(!connected && !level);
    setVoltage(unsigned(gauge.millivolts));
    setAmperage(gauge.milliamps);
    setCycleCount(unsigned(gauge.cycles));
    const int missing = fills ? gauge.full - gauge.remaining : gauge.remaining;
    const int rate = fills ? gauge.milliamps : -gauge.milliamps;
    setTimeRemaining(done ? 0 : rate > 0 && missing >= 0 ? missing * 60 / rate : 0xffff);  // minutes or unknown
    property("InstantAmperage", uint64_t(int64_t(gauge.milliamps)));
    property(kIOPMPSBatteryTemperatureKey, uint64_t(int64_t(gauge.decicelsius) * 10));
    property("AppleRawCurrentCapacity", uint64_t(gauge.remaining));
    property("AppleRawMaxCapacity", uint64_t(gauge.full));
    // For the first runs on a phone, see charging/ChargePolicy.h
    if (managed) {
        property("MdrCharging", uint64_t(state.bound) | uint64_t(state.pumping) << 1 | uint64_t(state.blocked) << 8 |
                                       uint64_t(state.trip) << 16 | uint64_t(state.thermal_step) << 24);
        property("MdrShellTemperature", uint64_t(int64_t(state.shell_mc)));
        property("MdrCurrentLimit", uint64_t(int64_t(state.limit_ua)));
        property("MdrRefusedWrites", uint64_t(state.refused));
    }
    updateStatus();
    if (published) return;
    published = true;
    registerService();
    IOLog("MdrBattery: %u%%, %d mV, %d mA, %d.%d C, %d of %d mAh, %d cycles\n", level, gauge.millivolts,
          gauge.milliamps, gauge.decicelsius / 10, gauge.decicelsius % 10, gauge.remaining, gauge.full, gauge.cycles);
}

// The lock is held here and given up while the values are published.
void MdrBattery::report()
{
    MdrGauge gauge;
    mdr_charge_state state{};
    if (mdr_charger_gauge(&shared.charger, &gauge)) {
        if (++misses == 5) IOLog("MdrBattery: the fuel gauge does not answer\n");
        return;
    }
    misses = 0;
    if (shared.running) mdr_charge_read(&state);
    const bool managed = shared.running && !shared.stopped && state.bound;
    IOLockUnlock(shared.lock);
    show(gauge, state, managed);
    IOLockLock(shared.lock);
}

void MdrBattery::run()
{
    MdrChargerOwner owner{mdr_peripherals_run, sleepMs, {}};
    for (unsigned i = 0; !mdr_peripherals_io(MDR_CHARGER_WINDOW, POLLS, &owner.engine) ||
                         !mdr_charger_on(&shared.charger, &owner); ++i) {
        if (i == ATTEMPTS) {
            IOLog("MdrBattery: the bus did not open, engine status %u\n", unsigned(shared.charger.engine));
            return;
        }
        rest(this, linux_port_time() + SECOND);
    }
    if (!linux_installed()) IOLog("MdrBattery: no charging modules, only reporting\n");
    else if (!spawn(modules, nullptr, false)) IOLog("MdrBattery: no thread for the charging modules\n");
    for (;;) {
        report();
        if (shared.stopped && !shared.pump_off) shared.pump_off = mdr_charge_halt();
        const uint64_t now = linux_port_time();
        // The modules wake this at every change, which can be often.
        if (rest(this, now + 5 * SECOND)) rest(&published, linux_port_time() + SECOND / 2);
    }
}

// Matching calls this one, but only the other makes the table of the power source.
bool MdrBattery::init(OSDictionary *dictionary)
{
    return IOPMPowerSource::init() && IOService::init(dictionary);
}

bool MdrBattery::start(IOService *provider)
{
    if (shared.battery || !IOPMPowerSource::start(provider)) return false;
    shared.lock = IOLockAlloc();
    if (shared.lock) {
        shared.battery = this;
        if (spawn([](void *battery) { static_cast<MdrBattery *>(battery)->run(); }, this, false)) {
            retain();
            return true;
        }
        shared.battery = nullptr;
        IOLockFree(shared.lock);
        shared.lock = nullptr;
    }
    IOService::stop(provider);
    return false;
}

// The threads stay until the next boot.
void MdrBattery::stop(IOService *provider) { IOPMPowerSource::stop(provider); }
