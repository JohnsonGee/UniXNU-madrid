// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

#include "links/ChipBus.h"
// The SoC fixes the bus pins. The other pins come from the audio table.
static const struct {
    uint8_t block, engine, sda, scl;
    uint8_t first, chips;       // in mdr_chip
    uint8_t reset_milliamps, boot_ms;
    uint8_t checks, check_count;  // in identities
} buses[MDR_CHIPS_BUSES] = {
    [MDR_CHIPS_AMPS] = {MDR_AMPS_BLOCK, ART_QUP1_SE3, 44, 45, 0, 3, 16, 1, 0, 1},
    [MDR_CHIPS_HAPTIC] = {MDR_HAPTIC_BLOCK, ART_QUP2_SE4, 208, 209, 3, 1, 2, 8, 1, 3}};

// Big-endian registers that the vendor drivers check
static const struct { uint8_t reg, bytes; uint16_t mask, want; } identities[] = {
    {0x03, 2, 0x00ff, 0x0066},   // TFA986x. The high byte is the revision.
    {0x00, 1, 0x007c, 0x0000},   // the newer family, whose number is in 0x57
    {0x57, 2, 0xffff, 0x9381},   // AW86938S
    {0x67, 1, 0x0080, 0x0080}};  // passed the factory test

// In the order of their activation. Each depends on the ones before it.
enum { SUPPLY = 1, LINES = 2, RESET = 4 };
enum {
    // The vendor tree sets this pin high with the first amplifier and gives no
    // reason. No other Madrid device uses it.
    COMPANION = 106,
    SOURCE_HZ = 19200000,
    RESET_MS = 1,
    // The vendor driver reads the identity of an amplifier this often.
    TRIES = 30, RETRY_MS = 3
};

static const struct MdrChip *node(const struct MdrChipBus *b, unsigned chip)
{
    return mdr_chip(buses[b->bus].first + chip);
}

static bool gpio(const struct MdrChipBus *b, unsigned pin, unsigned milliamps, enum ArtPull pull, bool high)
{
    const struct ArtPin config = {0, (uint8_t)milliamps, pull, high ? ART_PIN_HIGH : ART_PIN_LOW};
    return art_pin_set(&b->supply->tlmm, pin, &config);
}

// A low level holds a chip in reset. One bad pin must not spare the others.
static bool release(const struct MdrChipBus *b, bool run)
{
    bool ok = true;
    for (unsigned i = 0; i < buses[b->bus].chips; ++i)
        ok = gpio(b, node(b, i)->reset, buses[b->bus].reset_milliamps, ART_PULL_NONE, run) && ok;
    return ok;
}

static void wait(const struct MdrChipBus *b, unsigned ms) { b->supply->sleep_us(b->supply->context, ms * 1000); }

// Neither a level nor a pull-up may feed a chip without its supply.
static bool quiet(const struct MdrChipBus *b)
{
    const struct ArtPin rest = {0, 2, ART_PULL_DOWN, ART_PIN_INPUT};
    bool ok = art_pin_set(&b->supply->tlmm, buses[b->bus].scl, &rest) &&
              art_pin_set(&b->supply->tlmm, buses[b->bus].sda, &rest);
    if (b->bus == MDR_CHIPS_AMPS) ok = ok && art_pin_set(&b->supply->tlmm, COMPANION, &rest);
    for (unsigned i = 0; i < buses[b->bus].chips; ++i) {
        const unsigned pin = node(b, i)->speaker_switch;
        if (pin) ok = ok && art_pin_set(&b->supply->tlmm, pin, &rest);
    }
    return ok;
}

bool mdr_chips_open(struct MdrChipBus *b, unsigned which, const struct MdrChipBusOwner *o)
{
    // Opening again would forget what is still on.
    if (!b || b->held) return false;
    b->supply = NULL;
    if (which >= MDR_CHIPS_BUSES || !o || !o->supply || !o->supply->rsc ||
        !art_io_bind(&b->io, &o->engine)) return false;
    b->bus = which;
    b->supply = o->supply;
    return true;
}

static bool undo(const struct MdrChipBus *b, unsigned stage)
{
    switch (stage) {
    case RESET:
        if (!release(b, false)) return false;
        wait(b, RESET_MS);
        return true;
    case LINES: return quiet(b);
    default: return mdr_supply_off(b->supply, buses[b->bus].block);
    }
}

// The vendor driver starts with both speaker switches high.
static bool connect_speakers(const struct MdrChipBus *b)
{
    if (!gpio(b, COMPANION, 2, ART_PULL_NONE, true)) return false;
    for (unsigned i = 0; i < buses[b->bus].chips; ++i) {
        const unsigned pin = node(b, i)->speaker_switch;
        if (pin && !gpio(b, pin, 2, ART_PULL_UP, true)) return false;
    }
    return true;
}

static bool identify(struct MdrChipBus *b, unsigned chip)
{
    for (unsigned i = 0; i < buses[b->bus].check_count; ++i) {
        const unsigned check = buses[b->bus].checks + i, bytes = identities[check].bytes;
        const uint8_t reg = identities[check].reg;
        enum ArtI2cStatus status;
        uint8_t in[2];
        for (unsigned tries = 1;; ++tries) {
            status = art_i2c_transfer(&b->i2c, (uint8_t)node(b, chip)->address, &reg, 1, in, bytes);
            // The chip may still be starting. Other failures do not go away.
            if (status < ART_I2C_NACK || tries == TRIES) break;
            wait(b, RETRY_MS);
        }
        b->chips[chip].status = status;
        b->chips[chip].reg = reg;
        if (status != ART_I2C_OK) return false;
        const unsigned value = bytes == 1 ? in[0] : (unsigned)in[0] << 8 | in[1];
        b->chips[chip].value = (uint16_t)value;
        if ((value & identities[check].mask) != identities[check].want) return false;
    }
    return true;
}

static bool start(struct MdrChipBus *b)
{
    // The firmware may have left the chips running.
    if (!undo(b, RESET) || !undo(b, LINES)) return false;
    b->held |= SUPPLY;
    struct ArtQupRate rate;
    if (!mdr_supply_on(b->supply, buses[b->bus].block) ||
        !art_qup_rate(&b->supply->qup, buses[b->bus].engine, SOURCE_HZ, SOURCE_HZ, 1, &rate) ||
        rate.source_hz != SOURCE_HZ) return false;
    b->held |= LINES;
    const struct ArtPin line = {1, 2, ART_PULL_I2C, ART_PIN_INPUT};
    if (!art_pin_set(&b->supply->tlmm, buses[b->bus].sda, &line) ||
        !art_pin_set(&b->supply->tlmm, buses[b->bus].scl, &line)) return false;
    b->engine = art_i2c_open(&b->i2c, &b->io, rate.level);
    if (b->engine != ART_I2C_OK || (b->bus == MDR_CHIPS_AMPS && !connect_speakers(b))) return false;

    b->held |= RESET;
    if (!release(b, true)) return false;
    wait(b, buses[b->bus].boot_ms);
    // Ask every chip so that the outcome names each one that is missing.
    bool ok = true;
    for (unsigned i = 0; i < buses[b->bus].chips; ++i) ok = identify(b, i) && ok;
    return ok;
}

bool mdr_chips_on(struct MdrChipBus *b)
{
    if (!b || !b->supply || b->held || !mdr_supply_is_off(b->supply, buses[b->bus].block)) return false;
    b->engine = ART_I2C_CLOSED;
    for (unsigned i = 0; i < MDR_CHIPS_PER_BUS; ++i) {
        b->chips[i].status = ART_I2C_CLOSED;
        b->chips[i].reg = 0;
        b->chips[i].value = 0;
    }
    b->ready = start(b);
    if (!b->ready) mdr_chips_off(b);
    return b->ready;
}

enum ArtI2cStatus mdr_chips_transfer(struct MdrChipBus *b, unsigned chip, const uint8_t *out,
                                         unsigned out_bytes, uint8_t *in, unsigned in_bytes)
{
    if (!b || !b->supply || chip >= buses[b->bus].chips) return ART_I2C_ARGUMENT;
    // Access without clocks would hang the bus of the SoC.
    if (!b->ready) return ART_I2C_CLOSED;
    return art_i2c_transfer(&b->i2c, (uint8_t)node(b, chip)->address, out, out_bytes, in, in_bytes);
}

bool mdr_chips_off(struct MdrChipBus *b)
{
    if (!b || !b->supply) return false;
    b->ready = false;
    for (unsigned stage = RESET; stage; stage >>= 1) {
        if (!(b->held & stage)) continue;
        if (!undo(b, stage)) return false;
        b->held &= ~stage;
    }
    return true;
}
