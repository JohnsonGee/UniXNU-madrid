// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

#include "links/Haptic.h"

// Registers of the AW86938, from the public data sheet of the AW8693X (V1.7).
enum {
    EVENTS = 0x02, BOOST = 0x06, MODE = 0x08, CONTROL = 0x09, DRIVE = 0x18, EXPECTED = 0x19, BRAKE_GAIN = 0x1c,
    PULSE = 0x1d, BRAKE_TIME = 0x21, MEASURED = 0x27, STATE = 0x3f, VOLTAGE_MODE = 0x4c, VOLTAGE = 0x4d
};
enum {
    GO = 1, STOP = 2,
    TRACK = 0x80,       // follow the resonance of the motor
    // Square waves, a stop at once and then the brake
    WAVES = 0x1e,
    STANDBY = 0, BRAKING = 11, STATES = 15,
    // Overtemperature, overcurrent and undervoltage
    FAULTS = 1 << 1 | 1 << 2 | 1 << 5,
    // Each of the two counters has eight bits. The data sheet does not say
    // whether 255 means forever, as it does for the loops of a stored wave.
    COUNT_MAX = 254,
    POLL_MS = 5,
    STOP_MS = 250       // what the Linux driver waits for the standby
};

static const struct { uint8_t reg, value; } settings[] = {
    {BOOST, 0x11},         // converter off, so the battery drives the motor
    {MODE, WAVES},
    {DRIVE, 0x1e},         // soft edges, no measurement instead of a pulse
    {EXPECTED, 0},         // from the owner
    {BRAKE_GAIN, 0x58},
    {BRAKE_TIME, 8},       // half waves
    {VOLTAGE_MODE, 0x40},  // the same strength whatever the battery has
    {VOLTAGE, 0x04}};      // 3.3 V for the full level

static bool put(struct MdrHaptic *h, const uint8_t *out, unsigned bytes)
{
    h->status = mdr_chips_transfer(&h->bus, 0, out, bytes, 0, 0);
    return h->status == ART_I2C_OK;
}

static bool get(struct MdrHaptic *h, uint8_t reg, uint8_t *in, unsigned bytes)
{
    h->status = mdr_chips_transfer(&h->bus, 0, &reg, 1, in, bytes);
    return h->status == ART_I2C_OK;
}

static bool set(struct MdrHaptic *h, uint8_t reg, uint8_t value)
{
    const uint8_t out[2] = {reg, value};
    return put(h, out, 2);
}

// The reset pin works without the I2C bus.
static uint64_t fail(struct MdrHaptic *h)
{
    h->state = MDR_HAPTIC_FAILED;
    h->count = 0;
    (void)mdr_chips_off(&h->bus);
    return MDR_HAPTIC_IDLE;
}

static unsigned half_waves(const struct MdrHaptic *h, unsigned ms)
{
    const unsigned count = (2*ms*h->expected_hertz + 500)/1000;
    return count < 2 ? 2 : count;
}

static unsigned duration(const struct MdrHaptic *h, unsigned count)
{
    return (500*count + h->expected_hertz - 1)/h->expected_hertz;
}

bool mdr_haptic_open(struct MdrHaptic *h, const struct MdrChipBusOwner *owner, unsigned hertz)
{
    if (!h || h->state != MDR_HAPTIC_OFF) return false;
    h->expected_hertz = 0;
    if (hertz < 100 || hertz > 300 || !mdr_chips_open(&h->bus, MDR_CHIPS_HAPTIC, owner)) return false;
    h->expected_hertz = (uint16_t)hertz;
    return true;
}

// Every setting has to read back, because another revision may not know it.
static bool prepare(struct MdrHaptic *h)
{
    uint8_t value;
    for (unsigned i = 0; i < sizeof(settings)/sizeof(*settings); ++i) {
        const uint8_t reg = settings[i].reg;
        const uint8_t want = reg == EXPECTED ? (uint8_t)(24000/h->expected_hertz) : settings[i].value;
        if (!set(h, reg, want) || !get(h, reg, &value, 1) || value != want) return false;
    }
    // Reading the events clears those of the power-up.
    return get(h, STATE, &value, 1) && (value & STATES) == STANDBY && get(h, EVENTS, &h->events, 1);
}

bool mdr_haptic_on(struct MdrHaptic *h)
{
    if (!h || h->state != MDR_HAPTIC_OFF || !h->expected_hertz) return false;
    h->status = ART_I2C_CLOSED;
    h->count = h->dropped = h->hertz = h->events = 0;
    h->state = MDR_HAPTIC_READY;
    if (mdr_chips_on(&h->bus) && prepare(h)) return true;
    (void)mdr_haptic_off(h);
    return false;
}

bool mdr_haptic_play(struct MdrHaptic *h, const struct MdrHapticPulse *p)
{
    if (!h || !p || h->state == MDR_HAPTIC_OFF || h->state == MDR_HAPTIC_FAILED || h->count == MDR_HAPTIC_PULSES ||
        !p->ms || half_waves(h, p->ms) > 2*COUNT_MAX || !p->level || p->level > MDR_HAPTIC_FULL ||
        p->at_ms > UINT64_MAX/2) return false;
    if (h->count) {
        const struct MdrHapticPulse *last = &h->pulses[h->count - 1];
        if (p->at_ms < last->at_ms + last->ms) return false;
    }
    h->pulses[h->count++] = *p;
    return true;
}

static bool start(struct MdrHaptic *h, const struct MdrHapticPulse *p, uint64_t now)
{
    // A chip that has lost its settings would play whatever its memory holds.
    uint8_t mode, state;
    if (!get(h, MODE, &mode, 1) || mode != WAVES || !get(h, STATE, &state, 1) ||
        (state & STATES) != STANDBY) return false;
    const unsigned count = half_waves(h, p->ms);
    const uint8_t pulse[5] = {PULSE, (uint8_t)(TRACK | p->level), p->level, (uint8_t)(count - count/2),
                              (uint8_t)(count/2)};
    // The pulse may have started even if this fails.
    h->state = MDR_HAPTIC_PLAYING;
    h->until = now + duration(h, count);
    return put(h, pulse, 5) && set(h, CONTROL, GO);
}

// The motor is still. Only now may another pulse start.
static bool finish(struct MdrHaptic *h)
{
    uint8_t wave[2];
    if (!get(h, EVENTS, &h->events, 1) || !get(h, MEASURED, wave, 2)) return false;
    const unsigned ticks = (unsigned)wave[0] << 8 | wave[1];
    h->hertz = ticks > 384000/UINT16_MAX ? (uint16_t)(384000/ticks) : 0;
    h->state = MDR_HAPTIC_READY;
    return !(h->events & FAULTS);
}

static bool stop(struct MdrHaptic *h, uint64_t now)
{
    h->state = MDR_HAPTIC_STOPPING;
    h->until = now + STOP_MS;
    return set(h, CONTROL, STOP);
}

uint64_t mdr_haptic_run(struct MdrHaptic *h, uint64_t now)
{
    if (!h || h->state == MDR_HAPTIC_OFF || h->state == MDR_HAPTIC_FAILED) return MDR_HAPTIC_IDLE;
    if (h->state == MDR_HAPTIC_PLAYING && now < h->until) return h->until;
    if (h->state != MDR_HAPTIC_READY) {
        uint8_t state;
        if (!get(h, STATE, &state, 1)) return fail(h);
        state &= STATES;
        if (state == STANDBY) {
            if (!finish(h)) return fail(h);
        } else if (h->state == MDR_HAPTIC_PLAYING) {
            if (state != BRAKING) {
                if (!stop(h, now)) return fail(h);
            } else {
                h->state = MDR_HAPTIC_STOPPING;
                h->until = now + STOP_MS;
            }
            return now + POLL_MS;
        } else {
            return now < h->until ? now + POLL_MS : fail(h);
        }
    }
    while (h->count) {
        const struct MdrHapticPulse next = h->pulses[0];
        if (next.at_ms > now) return next.at_ms;
        --h->count;
        for (unsigned i = 0; i < h->count; ++i) h->pulses[i] = h->pulses[i + 1];
        if (now - next.at_ms <= MDR_HAPTIC_LATE_MS) return start(h, &next, now) ? h->until : fail(h);
        ++h->dropped;
    }
    return MDR_HAPTIC_IDLE;
}

uint64_t mdr_haptic_cancel(struct MdrHaptic *h, uint64_t now)
{
    if (!h) return MDR_HAPTIC_IDLE;
    h->count = 0;
    if (h->state == MDR_HAPTIC_PLAYING && !stop(h, now)) return fail(h);
    return mdr_haptic_run(h, now);
}

bool mdr_haptic_off(struct MdrHaptic *h)
{
    if (!h) return false;
    h->count = 0;
    if (h->state != MDR_HAPTIC_OFF) h->state = MDR_HAPTIC_FAILED;
    if (!mdr_chips_off(&h->bus)) return false;
    h->state = MDR_HAPTIC_OFF;
    return true;
}
