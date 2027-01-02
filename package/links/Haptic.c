// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

#include "links/Haptic.h"

// Registers of the AW86938S, which are not all those of the AW86938 in the public
// data sheet. The values are the vendor's for this phone. See docs/haptic-hardware.md.
enum {
    EVENTS = 0x02, BOOST = 0x06, GAIN = 0x07, MODE = 0x08, CONTROL = 0x09, SEQUENCE = 0x0a, REPEAT = 0x12, DRIVE = 0x18,
    EXPECTED = 0x19, BRAKE_GAIN = 0x1c, PULSE = 0x1d, BRAKE_TIME = 0x21, MARGIN = 0x22, MEASURED = 0x27, BASE = 0x2d,
    STATE = 0x3f, ADDRESS = 0x40, DATA = 0x42, SYSTEM = 0x45, SAMPLING = 0x46, DC_LEVEL = 0x4a, DC_TIME = 0x4b,
    FEEDBACK = 0x4c, VOLTAGE = 0x4d, DETECTION = 0x4e, LOW_BATTERY = 0x54, FIRST_LIMIT = 0x55, SECOND_LIMIT = 0x56,
    UNDERVOLTAGE = 0x5b, MEASURED_ANY = 0x85
};
enum {
    GO = 1, STOP = 2,
    TRACK = 0x80,       // follow the resonance of the motor
    // Mode of playing. AT_ONCE is how it stops, and with 0x10 the converter would switch itself on.
    MODES = 0x1f, FROM_MEMORY = 0, SQUARE = 2, BRAKE = 4, AT_ONCE = 8,
    FORCE = 0x20,       // into standby
    OPEN = 0x04,        // the memory, for us
    STANDBY = 0, BRAKING = 11, STATES = 15,
    // Overtemperature, overcurrent, undervoltage, overvoltage and short circuit
    FAULTS = 1 << 1 | 1 << 2 | 1 << 5 | 1 << 6 | 1 << 7,
    COUNT_MAX = 254,    // of each of the two counters. 255 means without end.
    KICK = 2,           // half waves that are stronger, so that the motor starts quickly
    KICK_LEVEL = 127,   // for MDR_HAPTIC_FULL
    POLL_MS = 5,
    STOP_MS = 250       // what the vendor waits for the standby
};

// The file of the waves: a sum, the address, and from there what goes into the
// memory. That starts with a version and the first and last address of each wave.
enum { START = 0x0800, LIMIT = 0x2000, HEAD = 4, VERSION = 1, WAVES_MAX = 127, SAMPLES_MS = 24 };

struct Setting { uint8_t reg, mask, value; };
static const struct Setting settings[] = {
    {DRIVE, 0x60, 0},            // no measurement instead of a pulse
    {EXPECTED, 0xff, 0},         // from the owner
    {BRAKE_GAIN, 0x0f, 8},
    {BRAKE_TIME, 0xff, 1},       // half waves
    {MARGIN, 0x1f, 15},
    {SAMPLING, 0x61, 0x01},      // 24 kHz, and the bypass of the gain
    {DC_LEVEL, 0xff, 0xb2},
    {DC_TIME, 0xff, 0x3f},
    {FEEDBACK, 0x77, 0x30},      // no brake between waves
    {DETECTION, 0x07, 3},
    // What the converter may take from a low battery: 8.5 V with 4 A, then 5 V with 1.5 A, then half the gain
    {LOW_BATTERY, 0x70, 0x50},
    {FIRST_LIMIT, 0xff, 0x7a},
    {SECOND_LIMIT, 0xff, 0},
    {UNDERVOLTAGE, 0x70, 0x40}};
// The battery drives the motor in a pulse, with the same strength whatever its
// voltage. A tap uses the converter with 8.5 V.
static const struct Setting drives[2][2] = {{{BOOST, 0x3f, 0x0f}, {VOLTAGE, 0xf0, 0xb0}},
                                           {{BOOST, 0x3f, 0x2f}, {VOLTAGE, 0xf0, 0x30}}};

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

// Every setting has to read back, because another revision may not know it. Bits
// that nobody has explained stay as they are.
static bool change(struct MdrHaptic *h, uint8_t reg, uint8_t mask, uint8_t value)
{
    uint8_t now;
    return get(h, reg, &now, 1) && set(h, reg, (uint8_t)((now & ~mask) | value)) && get(h, reg, &now, 1) &&
           (now & mask) == value;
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

static unsigned word(const uint8_t *p) { return (unsigned)p[0] << 8 | p[1]; }

static const uint8_t *wave(const struct MdrHaptic *h, unsigned number) { return h->memory + 1 + 4*(number - 1); }

static uint8_t resonance(const struct MdrHaptic *h) { return (uint8_t)(24000/h->expected_hertz); }

bool mdr_haptic_waves(struct MdrHaptic *h, const uint8_t *file, size_t bytes)
{
    if (!h || h->state != MDR_HAPTIC_OFF) return false;
    h->memory = 0;
    h->memory_bytes = h->waves = 0;
    if (!file || bytes < HEAD + 1 + 4 || bytes > HEAD + LIMIT - START || word(file + 2) != START ||
        file[HEAD] != VERSION) return false;
    unsigned sum = 0;
    for (size_t i = 2; i < bytes; ++i) sum += file[i];
    const uint8_t *const table = file + HEAD + 1;
    const unsigned first = word(table), end = START + (unsigned)bytes - HEAD;
    if ((sum & 0xffff) != word(file) || first < START + 1 + 4 || first >= end || (first - START - 1) % 4) return false;
    const unsigned waves = (first - START - 1)/4;
    if (waves > WAVES_MAX) return false;
    for (unsigned i = 0; i < waves; ++i) {
        const unsigned from = word(table + 4*i), to = word(table + 4*i + 2);
        if (from < first || to < from || to >= end) return false;
    }
    h->memory = file + HEAD;
    h->memory_bytes = end - START;
    h->waves = waves;
    return true;
}

// The chip forgets its memory without power. The address moves on with each byte
// of DATA, and the register stays.
static bool load(struct MdrHaptic *h)
{
    if (!h->memory) return true;
    const struct MdrSupply *const supply = h->bus.supply;
    const uint8_t low[2] = {BASE + 1, START & 0xff}, address[3] = {ADDRESS, START >> 8, START & 0xff};
    if (!change(h, SYSTEM, OPEN, OPEN)) return false;
    supply->sleep_us(supply->context, 1000);
    if (!change(h, BASE, 0x1f, START >> 8) || !put(h, low, 2)) return false;
    for (unsigned check = 0; check < 2; ++check) {
        if (!put(h, address, 3)) return false;
        for (unsigned at = 0, n; at < h->memory_bytes; at += n) {
            n = h->memory_bytes - at < MDR_HAPTIC_CHUNK ? h->memory_bytes - at : MDR_HAPTIC_CHUNK;
            if (check) {
                if (!get(h, DATA, h->block, n)) return false;
                for (unsigned i = 0; i < n; ++i) if (h->block[i] != h->memory[at + i]) return false;
            } else {
                h->block[0] = DATA;
                for (unsigned i = 0; i < n; ++i) h->block[1 + i] = h->memory[at + i];
                if (!put(h, h->block, 1 + n)) return false;
            }
        }
    }
    return change(h, SYSTEM, OPEN, 0);
}

// Set up what differs between a tap and another pulse. The mode is written last,
// so the rest is right if the chip already has it.
static bool enter(struct MdrHaptic *h, bool tap)
{
    const uint8_t mode = tap ? FROM_MEMORY | AT_ONCE | (h->charging ? 0 : BRAKE) : SQUARE | AT_ONCE | BRAKE;
    const struct Setting *const drive = drives[tap];
    uint8_t now;
    if (!get(h, MODE, &now, 1)) return false;
    return (now & MODES) == mode || (change(h, drive[0].reg, drive[0].mask, drive[0].value) &&
                                     change(h, drive[1].reg, drive[1].mask, drive[1].value) &&
                                     change(h, MODE, MODES, mode));
}

static bool prepare(struct MdrHaptic *h)
{
    uint8_t value;
    for (unsigned i = 0; i < sizeof(settings)/sizeof(*settings); ++i) {
        const struct Setting *const s = &settings[i];
        if (!change(h, s->reg, s->mask, s->reg == EXPECTED ? resonance(h) : s->value)) return false;
    }
    // Reading the events clears those of the power-up.
    return enter(h, false) && load(h) && get(h, STATE, &value, 1) && (value & STATES) == STANDBY &&
           get(h, EVENTS, &h->events, 1);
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
        !p->level || p->at_ms > UINT64_MAX/2) return false;
    struct MdrHapticPulse added = *p;
    if (p->wave) {
        if (p->ms || p->wave > h->waves || p->level > MDR_HAPTIC_TAP_FULL) return false;
        const uint8_t *const at = wave(h, p->wave);
        added.ms = (uint16_t)((word(at + 2) - word(at) + SAMPLES_MS)/SAMPLES_MS);
    } else if (!p->ms || half_waves(h, p->ms) > 2*COUNT_MAX || p->level > MDR_HAPTIC_FULL) {
        return false;
    }
    if (h->count) {
        const struct MdrHapticPulse *last = &h->pulses[h->count - 1];
        if (p->at_ms < last->at_ms + last->ms) return false;
    }
    h->pulses[h->count++] = added;
    return true;
}

static bool start(struct MdrHaptic *h, const struct MdrHapticPulse *p, uint64_t now)
{
    // A chip that has lost its settings would play whatever its memory holds. Its
    // own resonance is none that we accept.
    uint8_t expected, state;
    if (!get(h, EXPECTED, &expected, 1) || expected != resonance(h) || !get(h, STATE, &state, 1) ||
        (state & STATES) != STANDBY || !enter(h, p->wave) ||
        !set(h, GAIN, p->wave ? p->level : MDR_HAPTIC_TAP_FULL)) return false;
    h->forced = false;
    h->tap = p->wave;
    if (p->wave) {
        const uint8_t sequence[3] = {SEQUENCE, p->wave, 0};
        h->state = MDR_HAPTIC_PLAYING;
        h->until = now + p->ms + POLL_MS;   // the converter starts first
        return put(h, sequence, 3) && set(h, REPEAT, 0) && set(h, CONTROL, GO);
    }
    // A pulse that needs both counters is so long that its start does not matter.
    const unsigned count = half_waves(h, p->ms);
    const bool kick = count <= KICK + COUNT_MAX;
    const unsigned first = !kick ? count/2 : count > KICK ? KICK : 1;
    const unsigned level = kick ? p->level*KICK_LEVEL/MDR_HAPTIC_FULL : p->level;
    const uint8_t pulse[5] = {PULSE, (uint8_t)(TRACK | level), p->level, (uint8_t)first, (uint8_t)(count - first)};
    // The pulse may have started even if this fails.
    h->state = MDR_HAPTIC_PLAYING;
    h->until = now + duration(h, count);
    return put(h, pulse, 5) && set(h, CONTROL, GO);
}

// The motor is still. Only now may another pulse start.
static bool finish(struct MdrHaptic *h)
{
    uint8_t any, measured[2];
    if (!get(h, EVENTS, &h->events, 1)) return false;
    if (!h->tap) {
        if (!get(h, MEASURED_ANY, &any, 1) || !get(h, MEASURED, measured, 2)) return false;
        const unsigned ticks = any ? word(measured) : 0;
        h->hertz = ticks > 384000/UINT16_MAX ? (uint16_t)(384000/ticks) : 0;
    }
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
