// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

#include "charging/ChargerBus.h"

// Linux errors
enum { ENXIO = 6, EIO = 5, EAGAIN = 11, ENODEV = 19, EINVAL = 22, ETIMEDOUT = 110 };
enum {
    SOURCE_HZ = 19200000, GAUGE = 0x55,
    // Phandles of the pin controllers and the pins behind them
    TLMM = 0x148, PMIC = 0x69d, CHARGER_PMIC = 0x6a5,
    PUMP_IRQ = 67, PUMP_MODE = 105, BATTERY_PLUG = 4, BURN_SWITCH = 5,
    PMIC_ADDRESS = 1, CHARGER_ADDRESS = ART_SPMI_BUS1 + 7,
    TRIES = 60  // for the ADC, one per ms
};

// Thermal zones and their inputs of the ADC
static const struct { char name[16]; uint8_t pmic, channel; } zones[] = {
    {"conn_therm", CHARGER_ADDRESS, 0x47}, {"conn_therm2", PMIC_ADDRESS, 0x4b}, {"charger_therm", PMIC_ADDRESS, 0x4a},
    {"cpu_therm", PMIC_ADDRESS, 0x4d}, {"pa_therm1", PMIC_ADDRESS, 0x47}, {"pa_therm2", PMIC_ADDRESS, 0x49},
    {"quiet_therm", PMIC_ADDRESS, 0x44}, {"wifi_therm", PMIC_ADDRESS, 0x46}};

struct Job {
    struct MdrCharger *charger;
    unsigned number, channel;
    enum MdrChargerPin request;
    int result;
    uint16_t code;
};

static int run(struct MdrCharger *c, void (*function)(void *, struct MdrPower *), struct Job *job)
{
    job->charger = c;
    job->result = -ENODEV;
    return c && c->owner.run && c->owner.run(function, job) ? job->result : -ENODEV;
}

static void start(void *context, struct MdrPower *power)
{
    struct Job *const job = context;
    struct MdrCharger *const c = job->charger;
    struct ArtQupRate rate;
    c->engine = ART_I2C_CLOSED;
    job->result = -EIO;
    if (!mdr_supply_is_on(&power->supply, MDR_CHARGER_BLOCK) &&
        !mdr_supply_on(&power->supply, MDR_CHARGER_BLOCK)) return;
    if (!art_qup_rate(&power->supply.qup, ART_QUP1_SE5, SOURCE_HZ, SOURCE_HZ, 1, &rate) ||
        rate.source_hz != SOURCE_HZ) return;
    c->level = rate.level;
    c->engine = art_i2c_open(&c->i2c, &c->owner.engine, c->level);
    if (c->engine == ART_I2C_OK) job->result = 0;
}

bool mdr_charger_on(struct MdrCharger *c, const struct MdrChargerOwner *o)
{
    if (!c || !o || !o->run || !o->sleep_ms) return false;
    if (c->ready) return true;
    if (!art_io_bind(&c->owner.engine, &o->engine)) return false;
    c->owner.run = o->run;
    c->owner.sleep_ms = o->sleep_ms;
    struct Job job;
    c->ready = !run(c, start, &job);
    return c->ready;
}

int mdr_charger_i2c(struct MdrCharger *c, uint8_t address, const uint8_t *out, unsigned out_bytes,
                       uint8_t *in, unsigned in_bytes)
{
    // Access without clocks would hang the bus of the SoC.
    if (!c || !c->ready) return -ENODEV;
    enum ArtI2cStatus status = art_i2c_transfer(&c->i2c, address, out, out_bytes, in, in_bytes);
    // An engine that could not be stopped earlier may have recovered. Nothing was sent.
    if (status == ART_I2C_CLOSED) {
        c->engine = art_i2c_open(&c->i2c, &c->owner.engine, c->level);
        if (c->engine == ART_I2C_OK) status = art_i2c_transfer(&c->i2c, address, out, out_bytes, in, in_bytes);
    }
    switch (status) {
    case ART_I2C_OK: return 0;
    case ART_I2C_ARGUMENT: return -EINVAL;
    case ART_I2C_NACK: return -ENXIO;
    case ART_I2C_BUS: case ART_I2C_BUSY: return -EAGAIN;
    case ART_I2C_TIMEOUT: return -ETIMEDOUT;
    default: return -EIO;
    }
}

int mdr_charger_gauge(struct MdrCharger *c, struct MdrGauge *g)
{
    enum { FIRST = 0x06, LAST = 0x2d };
    const uint8_t first = FIRST;
    uint8_t in[LAST + 1 - FIRST];
    if (!g) return -EINVAL;
    const int result = mdr_charger_i2c(c, GAUGE, &first, 1, in, sizeof in);
    if (result) return result;
#define WORD(at) (in[(at) - FIRST] | in[(at) + 1 - FIRST] << 8)
    const struct MdrGauge now = {
        .percent = WORD(0x2c), .millivolts = WORD(0x08), .milliamps = (int16_t)WORD(0x0c), .remaining = WORD(0x10),
        .full = WORD(0x12), .decicelsius = WORD(0x06) - 2731, .cycles = WORD(0x2a)};
#undef WORD
    if (now.percent > 100 || now.millivolts < 2000 || now.millivolts > 5000 || now.decicelsius < -400 ||
        now.decicelsius > 1000 || !now.full || now.full > 20000 || now.remaining > 20000) return -EIO;
    *g = now;
    return 0;
}

static void pin(void *context, struct MdrPower *power)
{
    struct Job *const job = context;
    const struct ArtPin mode = {0, 2, ART_PULL_UP, job->request == MDR_PIN_HIGH ? ART_PIN_HIGH : ART_PIN_LOW};
    // The input 0 of this PMIC feeds the gate. The vendor leaves the strength open.
    static const struct ArtPmicPin burn = {CHARGER_ADDRESS, BURN_SWITCH, 0, 2};
    bool high = false, ok;
    if (job->number == BURN_SWITCH)
        ok = power->supply.spmi && art_pmic_pin_drive(power->supply.spmi, &burn, job->request == MDR_PIN_HIGH);
    else if (job->number == BATTERY_PLUG)
        ok = power->supply.spmi && art_pmic_pin_read(power->supply.spmi, PMIC_ADDRESS, BATTERY_PLUG, &high);
    else if (job->request == MDR_PIN_INPUT) ok = art_pin_read(&power->supply.tlmm, job->number, &high);
    else ok = art_pin_set(&power->supply.tlmm, job->number, &mode);
    job->result = ok ? high : -EIO;
}

int mdr_charger_pin(struct MdrCharger *c, uint32_t controller, unsigned number, enum MdrChargerPin request)
{
    const bool input = request == MDR_PIN_INPUT;
    if (!c || !c->ready) return -ENODEV;
    // The PMIC reports no level for a pin that it drives.
    if (controller == CHARGER_PMIC && number == BURN_SWITCH && input) return c->burn_switch;
    if (!(controller == TLMM && (number == PUMP_MODE || (number == PUMP_IRQ && input))) &&
        !(controller == PMIC && number == BATTERY_PLUG && input) &&
        !(controller == CHARGER_PMIC && number == BURN_SWITCH)) return -EINVAL;
    struct Job job = {.number = number, .request = request};
    const int result = run(c, pin, &job);
    if (controller == CHARGER_PMIC && !result) c->burn_switch = request == MDR_PIN_HIGH;
    return result;
}

static void arm(void *context, struct MdrPower *power)
{
    ((struct Job *)context)->result = art_pin_arm(&power->supply.tlmm, PUMP_IRQ, true) ? 0 : -EIO;
}

int mdr_charger_watch(struct MdrCharger *c, uint32_t controller, unsigned number)
{
    struct Job job = {0};
    if (!c || !c->ready) return -ENODEV;
    return controller == TLMM && number == PUMP_IRQ ? run(c, arm, &job) : -EINVAL;
}

static void fired(void *context, struct MdrPower *power)
{
    bool pending = false;
    ((struct Job *)context)->result = art_pin_pending(&power->supply.tlmm, PUMP_IRQ, &pending) && pending &&
                                      art_pin_acknowledge(&power->supply.tlmm, PUMP_IRQ);
}

bool mdr_charger_fired(struct MdrCharger *c)
{
    struct Job job = {0};
    return c && c->ready && run(c, fired, &job) > 0;
}

// The result is a value of enum ArtAdc.
static void convert(void *context, struct MdrPower *power)
{
    struct Job *const job = context;
    job->result = power->supply.spmi ? (int)art_adc_start(power->supply.spmi, (uint8_t)job->number, (uint8_t)job->channel)
                                     : -ENODEV;
}

static void collect(void *context, struct MdrPower *power)
{
    struct Job *const job = context;
    job->result = power->supply.spmi ? (int)art_adc_result(power->supply.spmi, &job->code) : -ENODEV;
}

static int finish(struct MdrCharger *c, void (*function)(void *, struct MdrPower *), struct Job *job)
{
    for (unsigned i = 0; i < TRIES; ++i) {
        const int result = run(c, function, job);
        if (result < 0) return result;
        if (result == ART_ADC_DONE) return 0;
        if (result == ART_ADC_FAILED) return -EIO;
        c->owner.sleep_ms(1);
    }
    return -ETIMEDOUT;
}

int mdr_charger_temperature(struct MdrCharger *c, const char *zone, int *value)
{
    if (!c || !c->ready) return -ENODEV;
    if (!zone || !value) return -EINVAL;
    for (unsigned i = 0; i < sizeof zones / sizeof *zones; ++i) {
        unsigned at = 0;
        while (zone[at] && zone[at] == zones[i].name[at]) ++at;
        if (zone[at] != zones[i].name[at]) continue;
        struct Job job = {.number = zones[i].pmic, .channel = zones[i].channel};
        int result = finish(c, convert, &job);
        if (!result) result = finish(c, collect, &job);
        if (!result) *value = art_thermistor(job.code);
        return result;
    }
    return -ENODEV;
}
