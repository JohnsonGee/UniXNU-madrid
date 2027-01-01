// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Stands for the power state, the kits and the chips below charging/ChargerBus.c.
// tests/test_charger.py sets the values and reads what was done.
#include "charging/ChargerBus.h"

#ifdef _WIN32
#define EXPORT __declspec(dllexport)
#else
#define EXPORT __attribute__((visibility("default")))
#endif

EXPORT struct {
    int absent, no_supply, no_rate, no_spmi;  // faults
    int on, ons, opens, open_result, transfers, results[4], runs, inside, outside, slept;
    int address, out_bytes, in_bytes, pin, level, drive, pull;
    int pmic, pmic_pin, pmic_level, pmic_fails, supply, strength;
    int armed, pending, acknowledged;
    int input, busy, adc_result, code;
    uint8_t memory[256];
} fake;

static struct MdrCharger charger;
static struct MdrPower power;

static bool run(void (*function)(void *, struct MdrPower *), void *context)
{
    if (fake.absent) return false;
    power.supply.spmi = fake.no_spmi ? NULL : &power.spmi;
    ++fake.runs;
    fake.inside = 1;
    function(context, &power);
    fake.inside = 0;
    return true;
}

static void sleep_ms(unsigned ms) { fake.slept += (int)ms; }
// Everything that others share has to happen inside of run.
static void shared(void) { fake.outside += !fake.inside; }

bool mdr_supply_is_on(const struct MdrSupply *s, unsigned block)
{
    shared();
    return s == &power.supply && block == MDR_CHARGER_BLOCK && fake.on;
}
bool mdr_supply_on(struct MdrSupply *s, unsigned block)
{
    shared();
    ++fake.ons;
    return fake.on = s == &power.supply && block == MDR_CHARGER_BLOCK && !fake.no_supply;
}
bool art_qup_rate(const struct ArtQup *q, unsigned engine, uint32_t hz, uint32_t limit,
                     uint32_t step, struct ArtQupRate *rate)
{
    shared();
    rate->level = 5;
    rate->source_hz = fake.no_rate ? 75000000 : 19200000;
    return q == &power.supply.qup && engine == ART_QUP1_SE5 && hz == 19200000 && limit == hz && step == 1;
}
enum ArtI2cStatus art_i2c_open(struct ArtI2c *i2c, const struct ArtIo *io, uint8_t level)
{
    ++fake.opens;
    return i2c == &charger.i2c && io->context == &fake && level == 5 ? (enum ArtI2cStatus)fake.open_result
                                                                     : ART_I2C_ARGUMENT;
}
enum ArtI2cStatus art_i2c_transfer(struct ArtI2c *i2c, uint8_t address, const uint8_t *out,
                                         unsigned out_bytes, uint8_t *in, unsigned in_bytes)
{
    (void)i2c;
    const int result = fake.results[fake.transfers++ % 4];
    fake.address = address;
    fake.out_bytes = (int)out_bytes;
    fake.in_bytes = (int)in_bytes;
    for (unsigned i = 0; i < in_bytes; ++i) in[i] = fake.memory[(uint8_t)(out[0] + i)];
    return (enum ArtI2cStatus)result;
}
bool art_pin_set(const struct ArtTlmm *t, unsigned pin, const struct ArtPin *config)
{
    shared();
    fake.pin = (int)pin;
    fake.drive = config->drive;
    fake.pull = config->pull;
    return t == &power.supply.tlmm && !config->function && config->milliamps == 2;
}
bool art_pin_read(const struct ArtTlmm *t, unsigned pin, bool *high)
{
    shared();
    fake.pin = (int)pin;
    *high = fake.level;
    return t == &power.supply.tlmm;
}
bool art_pin_arm(const struct ArtTlmm *t, unsigned pin, bool falling)
{
    shared();
    fake.armed = falling ? (int)pin : -1;
    return t == &power.supply.tlmm;
}
bool art_pin_pending(const struct ArtTlmm *t, unsigned pin, bool *pending)
{
    shared();
    *pending = fake.pending && (int)pin == fake.armed;
    return t == &power.supply.tlmm;
}
bool art_pin_acknowledge(const struct ArtTlmm *t, unsigned pin)
{
    shared();
    fake.pending = 0;
    ++fake.acknowledged;
    return t == &power.supply.tlmm && (int)pin == fake.armed;
}
bool art_pmic_pin_drive(struct ArtSpmi *s, const struct ArtPmicPin *pin, bool high)
{
    shared();
    fake.pmic = pin->slave;
    fake.pmic_pin = pin->pin;
    fake.supply = pin->supply;
    fake.strength = pin->strength;
    fake.pmic_level = high;
    return s == &power.spmi && !fake.pmic_fails;
}
bool art_pmic_pin_read(struct ArtSpmi *s, uint8_t slave, uint8_t pin, bool *high)
{
    shared();
    fake.pmic = slave;
    fake.pmic_pin = pin;
    *high = fake.pmic_level;
    return s == &power.spmi && !fake.pmic_fails;
}
enum ArtAdc art_adc_start(struct ArtSpmi *s, uint8_t slave, uint8_t channel)
{
    shared();
    fake.input = slave << 8 | channel;
    return s != &power.spmi ? ART_ADC_FAILED : fake.busy && fake.busy-- ? ART_ADC_BUSY : ART_ADC_DONE;
}
enum ArtAdc art_adc_result(struct ArtSpmi *s, uint16_t *code)
{
    shared();
    *code = (uint16_t)fake.code;
    return s != &power.spmi ? ART_ADC_FAILED : fake.busy && fake.busy-- ? ART_ADC_BUSY
                                                                          : (enum ArtAdc)fake.adc_result;
}
int art_thermistor(uint16_t code) { return -code; }

static uint32_t read32(void *context, uint32_t at) { (void)context; return at; }
static void write32(void *context, uint32_t at, uint32_t value) { (void)context; (void)at; (void)value; }
static void pause(void *context) { (void)context; }
EXPORT bool start(void)
{
    const struct MdrChargerOwner owner = {run, sleep_ms, {&fake, read32, write32, pause, 100}};
    return mdr_charger_on(&charger, &owner);
}
EXPORT bool refused(unsigned missing)
{
    struct MdrChargerOwner owner = {run, sleep_ms, {&fake, read32, write32, pause, 100}};
    if (missing == 0) owner.run = NULL;
    if (missing == 1) owner.sleep_ms = NULL;
    if (missing == 2) owner.engine.read32 = NULL;
    return !mdr_charger_on(&charger, missing == 3 ? NULL : &owner) && !mdr_charger_on(NULL, &owner);
}
EXPORT int transfer(uint8_t address, uint8_t reg, uint8_t *in, unsigned count)
{
    return mdr_charger_i2c(&charger, address, &reg, 1, in, count);
}
EXPORT int gauge(struct MdrGauge *out) { return mdr_charger_gauge(&charger, out); }
EXPORT int pin(uint32_t controller, unsigned number, unsigned request)
{
    return mdr_charger_pin(&charger, controller, number, (enum MdrChargerPin)request);
}
EXPORT int watch(uint32_t controller, unsigned number) { return mdr_charger_watch(&charger, controller, number); }
EXPORT bool fired(void) { return mdr_charger_fired(&charger); }
EXPORT int temperature(const char *zone, int *value) { return mdr_charger_temperature(&charger, zone, value); }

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
