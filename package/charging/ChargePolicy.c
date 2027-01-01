// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

#include "charging/ChargePolicy.h"
#include "charging/linux/LinuxPort.h"

#define MSEC 1000000ull
#define SEC (1000 * MSEC)

// Numbers in the kernel of the modules
enum { SUPPLY_STATUS = 0, SUPPLY_ONLINE = 5, SUPPLY_CAPACITY = 48, SUPPLY_TEMP = 53 };
enum { STATUS_CHARGING = 1, STATUS_FULL = 4 };

// Devices on the charging bus and the registers that matter here
enum { GAUGE = 0x55, PUMP = 0x6e };
enum { GAUGE_TEMP = 0x06, GAUGE_VOLT = 0x08, GAUGE_CURRENT = 0x0c, GAUGE_COMMAND = 0x3e, GAUGE_SUM = 0x60 };
enum { PUMP_CONTROL = 0x0b, PUMP_ON = 0x80 };
enum { PUMP_TIMERS = 0x0d, WATCHDOG = 0x07, WATCHDOG_5S = 0x04 };

static struct {
    struct mdr_charge_state state;
    bool started, allow, screen_off, verified;
    uint64_t online_since, next_thermal;
    uint32_t bus;
    int shell[3];                 // newest first
    unsigned shells, glitches, shell_misses, connector_misses, gauge_misses, overs;
    uint8_t step_trips, level_trips;
    bool step_on[8], level_on[7];
} charging;

// The thermal policy of OS4.0.37.0 while the phone charges, from
// /vendor/etc/thermal-chg-only.conf. Temperatures are in mC.
static const char zones[][16] = {"charger_therm", "cpu_therm", "pa_therm1", "pa_therm2", "quiet_therm", "wifi_therm"};
enum { ZONES = sizeof zones / sizeof *zones, SIDES = 5, COMPENSATION = 3000, GLITCH = 10000 };
// The battery comes first. The sum is in units of 1/1000.
static const int16_t weights[SIDES][1 + ZONES] = {
    {50, -19, -800, 198, 432, 400, 600},   // front
    {50, -41, -800, 257, 548, 400, 433},   // back
    {50, -140, -800, 234, 552, 400, 568},  // left
    {50, -59, -526, 89, 293, 400, 600},    // right
    {50, -200, -414, 7, 479, 400, 540}};   // top

// A step starts at its trip temperature and ends at its clear temperature. Its
// controller moves the current towards the target temperature.
static const struct { int trip, clear, target; bool control; int max, min; } steps[] = {  // limits in mA
    {15000, 14000, 0, false, 17600, 17600}, {33000, 30000, 34000, false, 12000, 12000},
    {34500, 34200, 36900, true, 12000, 5000}, {38500, 37700, 39500, true, 8000, 5500},
    {41200, 40500, 43000, true, 4200, 2600}, {44500, 44000, 44500, true, 1000, 1000},
    {45000, 44500, 45000, true, 500, 500}, {46000, 45500, 46000, true, 300, 300}};
enum { STEPS = sizeof steps / sizeof *steps, PROPORTIONAL = 6650000, INTEGRAL = 150000, DERIVATIVE = 500000 };
// The level of the battery's cooling device while the screen is on
static const struct { int trip, clear; uint8_t level; } levels[] = {
    {34000, 32000, 5}, {37000, 36000, 8}, {39000, 38500, 10}, {41000, 39500, 12},
    {43000, 42000, 13}, {44000, 43200, 14}, {45000, 44200, 15}};
enum { LEVELS = sizeof levels / sizeof *levels };
enum {
    NO_LIMIT_UA = 22000000,
    BLIND_UA = 1000000,        // without the board sensors, as at 44.5 C
    MAX_MISSES = 5,            // seconds
};

// The guard stops the pump beyond these. The modules stop well before them.
enum { MAX_MV = 4580, MAX_MA = 19500, MAX_DECIKELVIN = 2732 + 520, MIN_DECIKELVIN = 2732 + 50, MAX_OVERS = 3 };

static int attribute(const char *device, const char *name)
{
    char text[64] = "";
    const int length = linux_attribute_read(device, name, text, sizeof text - 1);
    if (length <= 0 || text[0] < '0' || text[0] > '9') return -1;
    int value = 0;
    for (const char *p = text; *p >= '0' && *p <= '9' && value < 100000000; ++p) value = 10 * value + (*p - '0');
    return value;
}

static bool store(const char *device, const char *name, int value)
{
    char text[12], *p = text + sizeof text;
    *--p = 0;
    do *--p = (char)('0' + value % 10); while (value /= 10);
    return linux_attribute_write(device, name, p) > 0;
}

static bool pump_allowed(void) { return !charging.state.blocked; }

// The modules see that the pump is off.
bool mdr_charge_halt(void)
{
    uint8_t out[2] = {PUMP_CONTROL}, in = 0;
    for (unsigned i = 0; i < 3; ++i) {
        if (mdr_charge_i2c(charging.bus, PUMP, out, 1, &in, 1)) continue;
        out[1] = in & (uint8_t)~PUMP_ON;
        if (mdr_charge_i2c(charging.bus, PUMP, out, 2, NULL, 0) ||
            mdr_charge_i2c(charging.bus, PUMP, out, 1, &in, 1) || in & PUMP_ON) continue;
        charging.state.pumping = false;
        return true;
    }
    return false;
}

// With its watchdog the pump stops by itself 5 s after the kernel has. The modules leave it
// off most of the time, so that it is switched on here before the pump, and fed while it runs.
static bool feed(void)
{
    uint8_t out[2] = {PUMP_TIMERS}, in = 0;
    if (mdr_charge_i2c(charging.bus, PUMP, out, 1, &in, 1)) return false;
    out[1] = (in & (uint8_t)~WATCHDOG) | WATCHDOG_5S;
    return !mdr_charge_i2c(charging.bus, PUMP, out, 2, NULL, 0) &&
        !mdr_charge_i2c(charging.bus, PUMP, out, 1, &in, 1) && in == out[1];
}

static void block(uint8_t reason, bool on)
{
    if (on) charging.state.blocked |= reason;
    else charging.state.blocked &= (uint8_t)~reason;
}

static void trip(enum mdr_charge_trip reason)
{
    charging.state.trip = reason;
    block(MDR_CHARGE_TRIPPED, true);
}

// Feed the pump and ask the gauge without the modules while the pump runs.
static void watch(void)
{
    if (!charging.state.pumping) {
        charging.gauge_misses = charging.overs = 0;
        return;
    }
    feed();
    const uint8_t first = GAUGE_TEMP;
    uint8_t in[8];
    if (mdr_charge_i2c(charging.bus, GAUGE, &first, 1, in, sizeof in)) {
        if (++charging.gauge_misses >= MAX_MISSES) trip(MDR_TRIP_GAUGE);
        return;
    }
    charging.gauge_misses = 0;
    const int temperature = in[0] | in[1] << 8;
    const int volt = in[GAUGE_VOLT - GAUGE_TEMP] | in[GAUGE_VOLT - GAUGE_TEMP + 1] << 8;
    const int current = (int16_t)(in[GAUGE_CURRENT - GAUGE_TEMP] | in[GAUGE_CURRENT - GAUGE_TEMP + 1] << 8);
    const enum mdr_charge_trip reason = volt > MAX_MV ? MDR_TRIP_VOLTAGE
        : current > MAX_MA ? MDR_TRIP_CURRENT
        : temperature > MAX_DECIKELVIN || temperature < MIN_DECIKELVIN ? MDR_TRIP_TEMPERATURE : MDR_TRIP_NONE;
    charging.overs = reason ? charging.overs + 1 : 0;
    if (charging.overs >= MAX_OVERS) trip(reason);
}

// The hottest side of the phone from the sensors on the board
static bool shell_temperature(int *out)
{
    int values[1 + ZONES];
    if (linux_supply_get("battery", SUPPLY_TEMP, values)) return false;
    values[0] *= 100;
    for (unsigned i = 0; i < ZONES; ++i) {
        // These are also what an open or a shorted thermistor looks like.
        int *const v = &values[1 + i];
        if (linux_port_adc("thermal-zones", zones[i], v) || *v == 0 || *v <= -40000 || *v >= 125000) return false;
    }
    int hottest = 0;
    for (unsigned side = 0; side < SIDES; ++side) {
        int64_t sum = 0;
        for (unsigned i = 0; i < 1 + ZONES; ++i) sum += (int64_t)weights[side][i] * values[i];
        const int value = (int)(sum / 1000) + COMPENSATION;
        if (!side || value > hottest) hottest = value;
    }
    *out = hottest;
    return true;
}

static void thermal(void)
{
    struct mdr_charge_state *const s = &charging.state;
    int shell;
    if (!shell_temperature(&shell)) {
        if (charging.shell_misses < MAX_MISSES) ++charging.shell_misses;
        else {
            block(MDR_CHARGE_NO_SHELL, true);
            charging.shells = 0;
            s->limit_ua = BLIND_UA;
            store("mca_charger_thermal", "wired_chg_curr", s->limit_ua);
        }
        return;
    }
    // A jump has to last.
    if (charging.shells) {
        const int jump = shell - charging.shell[0];
        if ((jump > GLITCH || jump < -GLITCH) && ++charging.glitches <= 3) return;
    }
    charging.glitches = charging.shell_misses = 0;
    block(MDR_CHARGE_NO_SHELL, false);
    if (!charging.shells) charging.shell[0] = charging.shell[1] = shell;
    charging.shells = 1;
    charging.shell[2] = charging.shell[1];
    charging.shell[1] = charging.shell[0];
    charging.shell[0] = s->shell_mc = shell;

    unsigned step = 0, level = 0;
    for (unsigned i = 0; i < STEPS; ++i) {
        if (shell >= steps[i].trip) charging.step_on[i] = true;
        else if (shell <= steps[i].clear) charging.step_on[i] = false;
    }
    while (step < STEPS && charging.step_on[step]) ++step;
    for (unsigned i = 0; i < LEVELS; ++i) {
        if (shell >= levels[i].trip) charging.level_on[i] = true;
        else if (shell <= levels[i].clear) charging.level_on[i] = false;
    }
    while (level < LEVELS && charging.level_on[level]) ++level;

    int limit = NO_LIMIT_UA;
    if (step && s->online) {
        const int target = steps[step - 1].target;
        const int64_t now = shell - target, before = charging.shell[1] - target, older = charging.shell[2] - target;
        // A hotter phone takes current away, so every error counts negatively.
        const int64_t change = steps[step - 1].control
            ? -(PROPORTIONAL * (now - before) + INTEGRAL * now + DERIVATIVE * (now - 2 * before + older)) / 1000 : 0;
        const int64_t wanted = attribute("mca_charger_thermal", "wired_chg_curr") + change;
        const int max = steps[step - 1].max * 1000, min = steps[step - 1].min * 1000;
        limit = wanted > max ? max : wanted < min ? min : (int)wanted;
    }
    const unsigned wanted_level = level && !charging.screen_off ? levels[level - 1].level : 0;
    if (limit != s->limit_ua && store("mca_charger_thermal", "wired_chg_curr", limit)) s->limit_ua = limit;
    if (wanted_level != s->battery_level && !linux_cooling_set("battery", wanted_level))
        s->battery_level = (uint8_t)wanted_level;
    s->thermal_step = (uint8_t)step;
}

static void connector(void)
{
    int value;
    const bool known = !linux_port_adc("thermal-zones", "conn_therm", &value) ||
                       !linux_port_adc("thermal-zones", "conn_therm2", &value);
    if (known) charging.connector_misses = 0;
    else if (charging.connector_misses < MAX_MISSES) ++charging.connector_misses;
    block(MDR_CHARGE_NO_CONNECTOR, charging.connector_misses >= MAX_MISSES);
}

void mdr_charge_tick(void)
{
    struct mdr_charge_state *const s = &charging.state;
    const uint64_t now = linux_port_time();
    // The modules accept the battery and compare its power class with the device
    // tree. Android's service checks a signature first, which needs keys that
    // are not available here.
    if (!s->bound && attribute("fg_master", "chip_ok") == 1) {
        // Only errors. The modules keep up to 640 KB of text.
        store("charge_log", "log_level", 0);
        store("strategy-fg", "authentic", 1);
        s->bound = attribute("strategy-fg", "batt_power_match") == 1;
    }
    block(MDR_CHARGE_WRONG_BATTERY, !s->bound);

    int online = 0;
    linux_supply_get("usb", SUPPLY_ONLINE, &online);
    if (online && !s->online) charging.online_since = now;
    if (!online) {
        charging.verified = false;
        block(MDR_CHARGE_TRIPPED, false);
    }
    s->online = online;
    int percent = -1, status = 0;
    if (linux_supply_get("battery", SUPPLY_CAPACITY, &percent) || percent < 0 || percent > 100) percent = UINT8_MAX;
    linux_supply_get("battery", SUPPLY_STATUS, &status);
    s->percent = (uint8_t)percent;
    s->charging = status == STATUS_CHARGING;
    s->full = status == STATUS_FULL;

    watch();
    connector();
    if (now >= charging.next_thermal) {
        charging.next_thermal = now + 2 * SEC;
        thermal();
    }
    if (!pump_allowed() && s->pumping && !mdr_charge_halt()) s->trip = MDR_TRIP_STOP;
    // The modules hold the pump back until the adapter has been checked. There
    // is no check here, so that every adapter counts as a standard one.
    if (s->online && !charging.verified && pump_allowed() && now >= charging.online_since + SEC)
        charging.verified = store("mca_strategy_pd_auth", "verify_process", 0);
}

static void service(void *context)
{
    (void)context;
    for (;;) {
        // Modules whose dependencies have appeared since
        if (!charging.state.bound) linux_probe();
        mdr_charge_tick();
        linux_port_wait(&charging, linux_port_time() + SEC);
    }
}

bool mdr_charge_start(bool allow_pump)
{
    if (charging.started) return false;
    mdr_charge_allow_pump(allow_pump);
    charging.state.limit_ua = -1;
    charging.state.percent = UINT8_MAX;
    charging.connector_misses = MAX_MISSES;  // until the first answer
    charging.shell_misses = MAX_MISSES;
    block(MDR_CHARGE_WRONG_BATTERY | MDR_CHARGE_NO_SHELL | MDR_CHARGE_NO_CONNECTOR, true);
    return charging.started = linux_port_thread(service, NULL);
}

void mdr_charge_allow_pump(bool allow) { block(MDR_CHARGE_NOT_ALLOWED, !allow); }
void mdr_charge_screen(bool on) { charging.screen_off = !on; }
void mdr_charge_read(struct mdr_charge_state *state) { *state = charging.state; }

// The guard. Linux reports a refusal as EPERM.
static int refuse(uint32_t what)
{
    ++charging.state.refused;
    charging.state.refused_last = what;
    return -1;
}

// Subcommands that the gauge module only reads with
static bool gauge_read_command(unsigned command)
{
    static const uint16_t known[] = {
        0x0002, 0x0005, 0x0008, 0x004a, 0x004b, 0x004c, 0x004f, 0x0050, 0x0054, 0x0056, 0x0057, 0x005e, 0x005f,
        0x0060, 0x0061, 0x0062, 0x0069, 0x0070, 0x0071, 0x0073, 0x0075, 0x0077, 0x007b, 0x0080, 0x0083, 0x0085,
        0x009d, 0x00b8, 0x00d1, 0x00d4, 0x00d8, 0x00e5, 0x00f0, 0x00f5, 0x1031, 0x10a0, 0x10a1, 0x10a2, 0x10a3,
        0x2001, 0x2002, 0x2005, 0x3002, 0x3003, 0x3006, 0x3007, 0x3020, 0x3021};
    for (unsigned i = 0; i < sizeof known / sizeof *known; ++i) if (known[i] == command) return true;
    return command >= 0x4000 && command < 0x6000;  // the address of a data block
}

// What may be written: only values in volatile memory that steer a charge
static bool gauge_write_allowed(unsigned command, unsigned value)
{
    switch (command) {
    case 0x003e: case 0x003f: return value <= 1;                   // fast charge mode
    case 0x004f: case 0x0050: return value >= 2500 && value <= 3700;  // empty voltage in mV
    case 0x3002: case 0x3003: return value >= 4000 && value <= 4560;  // full voltage in mV
    case 0x00e5: return true;                                      // times in fast charge mode
    default: return false;
    }
}

static bool gauge_passes(const uint8_t *out, unsigned bytes)
{
    static bool open;  // a write of data is waiting for its checksum
    if (out[0] == GAUGE_SUM && bytes == 3) {
        const bool pass = open;
        open = false;
        return pass;
    }
    open = false;
    if (out[0] != GAUGE_COMMAND || (bytes != 3 && bytes != 5)) return false;
    const unsigned command = out[1] | out[2] << 8;
    if (bytes == 3) return gauge_read_command(command);
    return open = gauge_write_allowed(command, out[3] | out[4] << 8);
}

static bool pump_passes(const uint8_t *out, unsigned bytes)
{
    if (bytes != 2 || !(out[0] <= 0x16 || out[0] == 0x42 || out[0] == 0x6c || out[0] == 0x6d)) return false;
    return out[0] != PUMP_CONTROL || !(out[1] & PUMP_ON) || pump_allowed();
}

int linux_port_i2c(uint32_t bus, uint8_t address, const uint8_t *out, unsigned out_bytes, uint8_t *in,
                   unsigned in_bytes)
{
    if (out_bytes > 1) {
        if (!(address == GAUGE ? gauge_passes(out, out_bytes) : address == PUMP && pump_passes(out, out_bytes)))
            return refuse((uint32_t)address << 24 | out[0] << 16 | out[1] << 8 | (out_bytes > 2 ? out[2] : 0));
    }
    uint8_t timers[2] = {PUMP_TIMERS};
    if (address == PUMP) {
        charging.bus = bus;
        if (out_bytes == 2 && out[0] == PUMP_CONTROL && out[1] & PUMP_ON && !feed()) return -5;  // EIO
        if (out_bytes == 2 && out[0] == PUMP_TIMERS && charging.state.pumping) {
            timers[1] = (out[1] & (uint8_t)~WATCHDOG) | WATCHDOG_5S;
            out = timers;
        }
    }
    const int result = mdr_charge_i2c(bus, address, out, out_bytes, in, in_bytes);
    if (address == PUMP) {
        // A failed write may have arrived.
        if (out_bytes == 2 && out[0] == PUMP_CONTROL) {
            if (out[1] & PUMP_ON) charging.state.pumping = true;
            else if (!result) charging.state.pumping = false;
        }
    }
    return result;
}

static bool property_allowed(uint32_t property, uint32_t value)
{
    switch (property) {
    // Charge current in mA. The modules ask for 22 A until their first limit.
    case 0x2005: return value <= 5000;
    case 0x2007: return value >= 3600 && value <= 4560;     // full voltage in mV
    case 0x2008: return value <= 5000;                      // input current in mA
    case 0x2101a: return (value >> 16) * 20 <= 21000 && (value & 0xffff) * 50 <= 6200;  // PPS voltage and current
    case 0x2101b: return value >= 5000 && value <= 20000;   // voltage of a fixed contract
    case 0x2003: case 0x2004: case 0x2006: case 0x2009: case 0x200a: case 0x200b:  // limits of the buck charger
    case 0x2014: case 0x2015: case 0x2016: case 0x2017: case 0x2018: case 0x2019:  // its input current search
    case 0x201c: case 0x201d: case 0x2029:                                         // suspend and configuration
    case 0x201f: case 0x2025: case 0x2026:                                         // liquid detection
    case 0x202d: case 0x202e: case 0x202f: case 0x2030: case 0x2031:
    case 0x21002: case 0x21014: case 0x2102b:                                      // adapter check and its contracts
        return true;
    default: return false;  // ship mode, shutdown, boost for accessories, hard reset and everything unknown
    }
}

int linux_port_glink(const void *message, size_t length)
{
    uint32_t word[6];
    if (length < sizeof word) return refuse(0);
    for (unsigned i = 0; i < sizeof word; ++i) ((uint8_t *)word)[i] = ((const uint8_t *)message)[i];
    // Owner, kind, operation, property, sequence and data. Operation 2 writes.
    if (word[0] == 0x800a && word[1] == 1 && word[2] != 1 && (word[2] != 2 || !property_allowed(word[3], word[5])))
        return refuse(word[3]);
    return mdr_charge_glink(message, length);
}
