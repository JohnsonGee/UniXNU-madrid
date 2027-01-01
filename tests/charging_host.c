// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// The Linux runtime as charging/ChargePolicy.c sees it, without any module.
// tests/test_charging_service.py sets the values and reads what was asked for.
#include "charging/ChargePolicy.h"
#include "charging/linux/LinuxPort.h"

#ifdef _WIN32
#define EXPORT __declspec(dllexport)
#else
#define EXPORT __attribute__((visibility("default")))
#endif

EXPORT struct {
    uint64_t time;
    int online, temperature;     // supplies, the latter in 1/10 C
    int zones[6], connector;     // in mC, INT32_MIN for no answer
    int chip_ok, match;
    int authentic, log_level, verify, verify_writes;
    int current, current_writes, level;
    int gauge_fails, kelvin, volt, milliamps;
    int pump_control, pump_fails, pump_sticks;
    int pump_timers, timers_stick, feeds;
    int transactions, messages;
} host = {.verify = 1};

static bool same(const char *a, const char *b)
{
    while (*a && *a == *b) ++a, ++b;
    return *a == *b;
}

uint64_t linux_port_time(void) { return host.time; }
bool linux_port_thread(void (*function)(void *), void *context) { return function && !context; }
bool linux_port_wait(const void *channel, uint64_t deadline) { (void)channel; (void)deadline; return false; }
unsigned linux_probe(void) { return 0; }

int linux_port_adc(const char *device, const char *channel, int *value)
{
    static const char *const names[] = {"charger_therm", "cpu_therm", "pa_therm1", "pa_therm2", "quiet_therm",
                                        "wifi_therm"};
    if (!same(device, "thermal-zones")) return -19;
    *value = INT32_MIN;
    if (same(channel, "conn_therm")) *value = host.connector;
    for (unsigned i = 0; i < 6; ++i) if (same(channel, names[i])) *value = host.zones[i];
    return *value == INT32_MIN ? -19 : 0;
}

int linux_supply_get(const char *supply, int property, int *value)
{
    if (same(supply, "usb") && property == 5) *value = host.online;
    else if (same(supply, "battery") && property == 53) *value = host.temperature;
    else return -19;
    return 0;
}

static int *field(const char *device, const char *name)
{
    static const struct { const char *device, *name; int *value; } all[] = {
        {"fg_master", "chip_ok", &host.chip_ok}, {"strategy-fg", "batt_power_match", &host.match},
        {"strategy-fg", "authentic", &host.authentic}, {"charge_log", "log_level", &host.log_level},
        {"mca_strategy_pd_auth", "verify_process", &host.verify},
        {"mca_charger_thermal", "wired_chg_curr", &host.current}};
    for (unsigned i = 0; i < sizeof all / sizeof *all; ++i)
        if (same(all[i].device, device) && same(all[i].name, name)) return all[i].value;
    return NULL;
}

int linux_attribute_read(const char *device, const char *name, char *page, size_t size)
{
    const int *const value = field(device, name);
    if (!value || *value < 0 || size < 12) return -2;
    char digits[12];
    unsigned n = 0, out = 0;
    for (int v = *value; v || !n; v /= 10) digits[n++] = (char)('0' + v % 10);
    while (n) page[out++] = digits[--n];
    page[out++] = '\n';
    page[out] = 0;
    return (int)out;
}

int linux_attribute_write(const char *device, const char *name, const char *text)
{
    int *const value = field(device, name), old = value ? *value : 0;
    if (!value) return -2;
    int length = 0;
    for (*value = 0; text[length]; ++length) *value = 10 * *value + (text[length] - '0');
    if (value == &host.current && old != host.current) ++host.current_writes;
    if (value == &host.verify) ++host.verify_writes;
    return length;
}

int linux_cooling_set(const char *type, unsigned long state)
{
    if (!same(type, "battery")) return -19;
    host.level = (int)state;
    return 0;
}

int mdr_charge_i2c(uint32_t bus, uint8_t address, const uint8_t *out, unsigned out_bytes, uint8_t *in,
                        unsigned in_bytes)
{
    (void)bus;
    ++host.transactions;
    if (address == 0x6e) {
        if (host.pump_fails) return --host.pump_fails, -5;
        if (out_bytes == 2 && out[0] == 0x0b && !(host.pump_sticks && !(out[1] & 0x80))) host.pump_control = out[1];
        if (out_bytes == 2 && out[0] == 0x0d) {
            ++host.feeds;
            if (!host.timers_stick) host.pump_timers = out[1];
        }
        if (in_bytes) in[0] = (uint8_t)(out[0] == 0x0d ? host.pump_timers : host.pump_control);
        return 0;
    }
    if (host.gauge_fails) return --host.gauge_fails, -5;
    const int words[] = {host.kelvin, host.volt, 0, host.milliamps};
    if (out_bytes == 1 && out[0] == 6)
        for (unsigned i = 0; i < in_bytes; ++i) in[i] = (uint8_t)(words[i / 2] >> i % 2 * 8);
    return 0;
}

int mdr_charge_glink(const void *message, size_t length) { (void)message; (void)length; return ++host.messages, 0; }

EXPORT bool start(bool allow) { return mdr_charge_start(allow); }
EXPORT void allow_pump(bool allow) { mdr_charge_allow_pump(allow); }
EXPORT void screen(bool on) { mdr_charge_screen(on); }
EXPORT void tick(void) { host.time += 1000000000; mdr_charge_tick(); }
EXPORT void read_state(struct mdr_charge_state *out) { mdr_charge_read(out); }
EXPORT int i2c(uint8_t address, const uint8_t *out, unsigned bytes)
{
    return linux_port_i2c(1, address, out, bytes, NULL, 0);
}
EXPORT int glink(const void *message, size_t length) { return linux_port_glink(message, length); }

#ifdef _WIN32
int _fltused;
void *memset(void *out, int value, size_t n)
{
    for (volatile uint8_t *p = out; n--;) *p++ = (uint8_t)value;
    return out;
}
void *memcpy(void *out, const void *in, size_t n)
{
    const uint8_t *from = in;
    for (volatile uint8_t *p = out; n--;) *p++ = *from++;
    return out;
}
#endif
