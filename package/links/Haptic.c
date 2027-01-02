// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

#include "links/Haptic.h"

// Registers of the AW86938S, which are not all those of the AW86938 in the public
// data sheet. The values are the vendor's for this phone. See docs/haptic-hardware.md.
enum {
    EVENTS = 0x02, BOOST = 0x06, MODE = 0x08, CONTROL = 0x09, DRIVE = 0x18, EXPECTED = 0x19, BRAKE_GAIN = 0x1c,
    PULSE = 0x1d, BRAKE_TIME = 0x21, MARGIN = 0x22, MEASURED = 0x27, STATE = 0x3f, SYSTEM = 0x45, DC_LEVEL = 0x4a,
    DC_TIME = 0x4b, FEEDBACK = 0x4c, VOLTAGE = 0x4d, DETECTION = 0x4e, UNDERVOLTAGE = 0x5b, MEASURED_ANY = 0x85
};
enum {
    GO = 1, STOP = 2,
    TRACK = 0x80,       // follow the resonance of the motor
    // Square waves, a stop at once and then the brake
    WAVES = 0x0e, WAVES_MASK = 0x0f,
    FORCE = 0x20,       // into standby
    STANDBY = 0, BRAKING = 11, STATES = 15,
    // Overtemperature, overcurrent, undervoltage, overvoltage and short circuit
    FAULTS = 1 << 1 | 1 << 2 | 1 << 5 | 1 << 6 | 1 << 7,
    COUNT_MAX = 254,    // of each of the two counters. 255 means without end.
    KICK = 2,           // half waves that are stronger, so that the motor starts quickly
    KICK_LEVEL = 127,   // for MDR_HAPTIC_FULL
    POLL_MS = 5,
    STOP_MS = 250       // what the vendor waits for the standby
};

static const struct { uint8_t reg, mask, value; } settings[] = {
    {BOOST, 0x3f, 0x0f},         // converter off, so the battery drives the motor. 8.5 V if it was on.
    {MODE, WAVES_MASK, WAVES},
    {DRIVE, 0x60, 0},            // no measurement instead of a pulse
    {EXPECTED, 0xff, 0},         // from the owner
    {BRAKE_GAIN, 0x0f, 8},
    {BRAKE_TIME, 0xff, 1},       // half waves
    {MARGIN, 0x1f, 15},
    {DC_LEVEL, 0xff, 0xb2},
    {DC_TIME, 0xff, 0x3f},
    {FEEDBACK, 0x77, 0x30},      // no brake between waves
    {VOLTAGE, 0xf0, 0xb0},       // the same strength whatever the battery has
    {DETECTION, 0x07, 3},
    {UNDERVOLTAGE, 0x70, 0x40}};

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
    if (hertz < MDR_HAPTIC_HERTZ*9/10 || hertz > MDR_HAPTIC_HERTZ*11/10 ||
        !mdr_chips_open(&h->bus, MDR_CHIPS_HAPTIC, owner)) return false;
    h->expected_hertz = (uint16_t)hertz;
    return true;
}

// Every setting has to read back, because another revision may not know it. Bits
// that nobody has explained stay as they are.
static bool prepare(struct MdrHaptic *h)
{
    uint8_t value;
    for (unsigned i = 0; i < sizeof(settings)/sizeof(*settings); ++i) {
        const uint8_t reg = settings[i].reg, mask = settings[i].mask;
        const uint8_t want = reg == EXPECTED ? (uint8_t)(24000/h->expected_hertz) : settings[i].value;
        if (!get(h, reg, &value, 1) || !set(h, reg, (uint8_t)((value & ~mask) | want)) || !get(h, reg, &value, 1) ||
            (value & mask) != want) return false;
    }
    // Reading the events clears those of the power-up.
    return get(h, STATE, &value, 1) && (value & STATES) == STANDBY && get(h, EVENTS, &h->events, 1);
}

bool mdr_haptic_on(struct MdrHaptic *h)
{
    if (!h || h->state != MDR_HAPTIC_OFF || !h->expected_hertz) return false;
    h->status = ART_I2C_CLOSED;
    h->count = h->dropped = h->hertz = h->events = 0;
    h->forced = false;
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
    if (!get(h, MODE, &mode, 1) || (mode & WAVES_MASK) != WAVES || !get(h, STATE, &state, 1) ||
        (state & STATES) != STANDBY) return false;
    // A pulse that needs both counters is so long that its start does not matter.
    const unsigned count = half_waves(h, p->ms);
    const bool kick = count <= KICK + COUNT_MAX;
    const unsigned first = !kick ? count/2 : count > KICK ? KICK : 1;
    const unsigned level = kick ? p->level*KICK_LEVEL/MDR_HAPTIC_FULL : p->level;
    const uint8_t pulse[5] = {PULSE, (uint8_t)(TRACK | level), p->level, (uint8_t)first, (uint8_t)(count - first)};
    h->forced = false;
    // The pulse may have started even if this fails.
    h->state = MDR_HAPTIC_PLAYING;
    h->until = now + duration(h, count);
    return put(h, pulse, 5) && set(h, CONTROL, GO);
}

// The motor is still. Only now may another pulse start.
static bool finish(struct MdrHaptic *h)
{
    uint8_t any, wave[2];
    if (!get(h, EVENTS, &h->events, 1) || !get(h, MEASURED_ANY, &any, 1) || !get(h, MEASURED, wave, 2)) return false;
    const unsigned ticks = any ? (unsigned)wave[0] << 8 | wave[1] : 0;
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

// What the vendor does when a stop has no effect. The reset comes after it.
static bool force(struct MdrHaptic *h, uint64_t now)
{
    uint8_t value;
    h->forced = true;
    h->until = now + POLL_MS;
    return get(h, SYSTEM, &value, 1) && set(h, SYSTEM, value | FORCE) && set(h, SYSTEM, (uint8_t)(value & ~FORCE));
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
            if (now >= h->until && (h->forced || !force(h, now))) return fail(h);
            return now + POLL_MS;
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
