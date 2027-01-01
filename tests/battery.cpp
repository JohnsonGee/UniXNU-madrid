// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Runs iokit/Battery.cpp with threads of the host. Below it are stand-ins for the
// bus, the channel to the firmware and the Linux runtime, which have tests of their own.
// tests/test_battery.py starts one process for each case.
#include "BatteryFixture.h"
#include "iokit/Battery.cpp"

static std::atomic<bool> installed, gaugeFails, pumpStuck, linkMissing, busMissing, linkFails, edge;
static std::atomic<int> milliamps, percent, busy, runs, moduleSteps, answers, halts, states, irqs, opens, startsLinux;
static std::atomic<bool> online, bound, wantsStop, overlap, slowHandler;
static mdr_charge_state charge;
static MdrSoccpOwner channel;
static unsigned char pending[8];
static std::atomic<unsigned> pendingBytes;

// Everything below runs under the one lock.
static void locked()
{
    EXPECT(shared.lock->owner == current_thread());
}

extern "C" {
// The bus
bool mdr_peripherals_run(void (*)(void *, MdrPower *), void *) { return false; }
bool mdr_peripherals_io(unsigned window, uint32_t polls, ArtIo *io)
{
    locked();
    *io = {};
    io->polls = polls;
    return !(busMissing && window == MDR_CHARGER_WINDOW);
}
const MdrWindow *mdr_power_window(unsigned window)
{
    static const MdrWindow bus{0xa94000, 0x4000}, memory{0x82700000, 0x400000};
    return window == MDR_CHARGER_WINDOW ? &bus : &memory;
}
bool mdr_charger_on(MdrCharger *, const MdrChargerOwner *owner)
{
    locked();
    EXPECT(owner->run == mdr_peripherals_run && owner->sleep_ms && owner->engine.polls);
    return ++opens > 2;
}
int mdr_charger_gauge(MdrCharger *, MdrGauge *g)
{
    locked();
    *g = {percent, 4321, milliamps, 5000, 8000, -15, 12};
    return gaugeFails ? -6 : 0;
}
int mdr_charger_i2c(MdrCharger *, uint8_t address, const uint8_t *, unsigned, uint8_t *, unsigned)
{
    locked();
    return address;
}
int mdr_charger_pin(MdrCharger *, uint32_t controller, unsigned pin, MdrChargerPin request)
{
    return int(controller + pin + request);
}
int mdr_charger_watch(MdrCharger *, uint32_t, unsigned pin) { return pin == 67 ? 0 : -22; }
bool mdr_charger_fired(MdrCharger *) { locked(); return edge.exchange(false); }
int mdr_charger_temperature(MdrCharger *, const char *zone, int *value)
{
    *value = 25000;
    return std::strcmp(zone, "conn_therm") ? -19 : 0;
}

// The channel
bool mdr_soccp_open(MdrSoccp *, const MdrSoccpOwner *owner)
{
    locked();
    EXPECT(startsLinux == 1 && owner->memory_bytes == 0x400000 && owner->memory.polls && owner->locks.polls);
    channel = *owner;
    return !linkMissing;
}
bool mdr_soccp_run(MdrSoccp *)
{
    locked();
    if (!runs++) channel.opened(channel.context, true);
    if (linkFails) {
        channel.opened(channel.context, false);
        return false;
    }
    if (pendingBytes) {
        const unsigned bytes = pendingBytes.exchange(0);
        channel.receive(channel.context, pending, bytes);
    }
    return true;
}
int mdr_soccp_send(MdrSoccp *, const void *message, uint32_t bytes)
{
    locked();
    if (linkMissing) return -19;
    if (busy > 0) { --busy; return -11; }
    std::memcpy(pending, message, bytes);
    pendingBytes = bytes;
    return 0;
}

// The modules. Each thread holds the lock until it waits.
static char reply;
bool linux_installed(void) { locked(); return installed; }
static void section()
{
    locked();
    EXPECT(!overlap.exchange(true));
    std::this_thread::yield();
    overlap = false;
}
static void worker(void *context)
{
    EXPECT(context == &reply);
    for (;;) {
        section();
        if (wantsStop) linux_port_stop("a test");
        ++moduleSteps;
        unsigned char request[4] = {1, 2, 3, 4};
        const int before = answers;
        if (!mdr_charge_glink(request, sizeof request)) {
            while (answers == before)
                if (!linux_port_wait(&reply, linux_port_time() + SECOND)) break;
            EXPECT(answers > before);
        }
        linux_port_wait(&moduleSteps, linux_port_time() + 20 * MS);
    }
}
static void sleeper(void *)
{
    static char channel;
    for (;;) {
        linux_port_wait(&channel, LINUX_PORT_FOREVER);
        fail("nobody wakes this");
    }
}
bool linux_start(void)
{
    locked();
    ++startsLinux;
    EXPECT(linux_port_irq(0x148, 67, &edge) && !linux_port_irq(0x148, 67, &edge));
    void *const memory = linux_port_alloc(100);
    EXPECT(memory && !(reinterpret_cast<uintptr_t>(memory) & 7) && !static_cast<char *>(memory)[99]);
    linux_port_free(memory, 100);
    int value = 0;
    EXPECT(!linux_port_adc("thermal-zones", "conn_therm", &value) && value == 25000);
    EXPECT(linux_port_adc("other", "conn_therm", &value) == -19 && linux_port_adc("thermal-zones", "x", &value) == -19);
    EXPECT(linux_port_gpio(0x148, 105, LINUX_GPIO_HIGH) == 0x148 + 105 + 2);
    EXPECT(mdr_charge_i2c(0xa94000, 0x6e, nullptr, 0, nullptr, 0) == 0x6e);
    EXPECT(mdr_charge_i2c(0xa90000, 0x6e, nullptr, 0, nullptr, 0) == -19);
    EXPECT(mdr_charge_glink(nullptr, MDR_SOCCP_SEND + 1) == -22);
    EXPECT(linux_port_clock() == 1800000000ull * 1000000000 + 5);
    linux_port_log("one line\n", 9);
    return linux_port_thread(worker, &reply) && linux_port_thread(sleeper, nullptr);
}
void linux_thread(void (*function)(void *), void *context) { locked(); function(context); }
void linux_irq(void *cookie) { locked(); EXPECT(cookie == &edge); ++irqs; }
void linux_glink_state(bool up)
{
    locked();
    // A handler that asks the firmware something must not stop the thread that fetches the answer.
    if (slowHandler && up) {
        unsigned char request[1] = {9};
        const int before = answers;
        EXPECT(!mdr_charge_glink(request, 1));
        while (answers == before) EXPECT(linux_port_wait(&reply, linux_port_time() + SECOND));
    }
    states += up ? 1 : 100;
}
void linux_glink_receive(const void *message, size_t bytes)
{
    section();
    EXPECT(message == pending && (bytes == 4 || bytes == 1));
    ++answers;
    linux_port_wake(&reply);
}
bool mdr_charge_start(bool allow_pump) { locked(); EXPECT(!allow_pump); return true; }
void mdr_charge_read(mdr_charge_state *state)
{
    locked();
    *state = charge;
    state->online = online;
    state->bound = bound;
    state->percent = uint8_t(percent + 1);
    state->charging = online;
}
bool mdr_charge_halt(void) { locked(); return ++halts > (pumpStuck ? 3 : 0); }
}

static long value(const char *name)
{
    std::lock_guard<std::mutex> hold(shownLock);
    return shown.count(name) ? shown[name] : -12345;
}
template <class Test> static void wait(const char *what, Test test)
{
    for (int i = 0; !test(); ++i) {
        if (i == 5000) fail(std::string("no ") + what + "\n" + logged);
        std::this_thread::sleep_for(std::chrono::milliseconds(1));
    }
}
static bool logs(const char *text)
{
    std::lock_guard<std::mutex> hold(logLock);
    return logged.find(text) != std::string::npos;
}

static MdrBattery battery;
// What IOService does when the node matches
static void begin()
{
    static OSDictionary personality;
    IOService *const service = &battery;
    EXPECT(service->init(&personality) && battery.table == &personality);
    percent = 63;
    milliamps = -850;
    EXPECT(battery.start(nullptr));
}

static void gauge()
{
    begin();
    MdrBattery second;
    EXPECT(!second.start(nullptr));
    wait("report", [] { return updates > 0; });
    EXPECT(IOService::registered == 1 && !startsLinux && logs("no charging modules"));
    EXPECT(value("CurrentCapacity") == 63 && value("MaxCapacity") == 100 && value("Voltage") == 4321);
    EXPECT(value("Amperage") == -850 && value("InstantAmperage") == -850 && value("Temperature") == -150);
    EXPECT(!value("ExternalConnected") && !value("IsCharging") && !value("FullyCharged") && value("BatteryInstalled"));
    EXPECT(value("TimeRemaining") == 5000 * 60 / 850 && value("AppleRawMaxCapacity") == 8000);
    EXPECT(value("MdrCharging") == -12345);
    milliamps = 2000;
    wait("charging", [] { return value("IsCharging") == 1; });
    EXPECT(value("ExternalConnected") == 1 && value("TimeRemaining") == 3000 * 60 / 2000);
    percent = 100;
    wait("full", [] { return value("FullyCharged") == 1; });
    EXPECT(!value("IsCharging") && !value("TimeRemaining"));
    milliamps = 0;
    percent = 0;
    wait("empty", [] { return value("AtCriticalLevel") == 1; });
    EXPECT(value("TimeRemaining") == 0xffff && value("AtWarnLevel") == 1);
    const int before = updates;
    gaugeFails = true;
    wait("complaint", [] { return logs("fuel gauge does not answer"); });
    gaugeFails = false;
    wait("more reports", [&] { return updates > before; });
    EXPECT(IOService::registered == 1 && !OSObject::live && !allocated);
    battery.stop(nullptr);
}

static void absent()
{
    busMissing = true;
    begin();
    wait("end", [] { return logs("the bus did not open") && !threads; });
    EXPECT(!updates && !IOService::registered && !opens);
}

static void modules_run()
{
    installed = bound = online = true;
    busy = 5;
    slowHandler = true;
    begin();
    wait("answers", [] { return answers > 50; });
    EXPECT(states == 1 && logs("charging firmware connected") && logs("charging: one line\n"));
    wait("managed report", [] { return value("CurrentCapacity") == 64; });
    EXPECT(value("ExternalConnected") == 1 && !value("IsCharging") && value("MdrCharging") == 1);
    edge = true;
    wait("interrupt", [] { return irqs == 1; });
    online = false;
    wait("unplugged", [] { return value("ExternalConnected") == 0; });
    // Without the battery's modules the gauge counts.
    bound = false;
    wait("gauge alone", [] { return value("CurrentCapacity") == 63; });
    linkFails = true;
    wait("lost link", [] { return states == 101; });
    EXPECT(logs("channel to the charging firmware failed"));
}

static void no_link()
{
    installed = bound = linkMissing = true;
    begin();
    wait("report", [] { return updates > 0 && moduleSteps > 20; });
    edge = true;
    wait("interrupt", [] { return irqs == 1; });
    EXPECT(logs("no channel to the charging firmware") && !states && !runs);
}

static void stopped()
{
    installed = bound = online = pumpStuck = true;
    begin();
    wait("managed report", [] { return value("CurrentCapacity") == 64; });
    wantsStop = true;
    wait("stop", [] { return logs("charging modules stopped: a test, charge pump does not answer"); });
    // The battery goes on alone, and keeps trying to stop the pump.
    wait("gauge alone", [] { return value("CurrentCapacity") == 63; });
    wait("pump", [] { return halts == 4; });
    edge = true;
    const int steps = moduleSteps, seen = updates, polls = runs;
    percent = 50;
    wait("later report", [&] { return value("CurrentCapacity") == 50 && updates > seen; });
    IOSleep(10000);
    EXPECT(moduleSteps == steps && halts == 4 && !irqs && runs <= polls + 1);
}

int main(int, char **argv)
{
    const struct { const char *name; void (*run)(); } cases[] = {
        {"gauge", gauge}, {"absent", absent}, {"modules", modules_run}, {"no_link", no_link}, {"stopped", stopped}};
    for (const auto &c : cases) if (!std::strcmp(c.name, argv[1])) {
        c.run();
        std::printf("done\n");
        std::fflush(stdout);
        std::_Exit(0);  // the threads never end
    }
    return 2;
}
