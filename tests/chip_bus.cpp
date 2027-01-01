// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Start and stop the I2C buses of the amplifiers and of the haptic driver on the
// simulated board, alone and next to both touch controllers, and damage every
// single register access once.
#include "PowerBoard.h"
#define EXPECT(x) do { if (!(x)) return __LINE__; } while (0)

#ifdef _WIN32
extern "C" void *memset(void *to, int value, size_t n) {
    for (volatile uint8_t *p = static_cast<uint8_t *>(to); n--;) *p++ = uint8_t(value);
    return to;
}
extern "C" void *memcpy(void *to, const void *from, size_t n) {
    volatile uint8_t *p = static_cast<uint8_t *>(to);
    for (const uint8_t *q = static_cast<const uint8_t *>(from); n--;) *p++ = *q++;
    return to;
}
#endif

using namespace powerboard;
static Setup s;
static Board &b = s.board;

enum { USERS = SIDES + BUSES };
static const struct { unsigned runs, chips, reads; } facts[BUSES] = {{AMPS_RUN, AMPS, 1}, {MOTOR_RUNS, 1, 3}};
static bool bus_on(unsigned bus) { return mdr_chips_on(&s.i2c[bus]); }
static bool bus_stop(unsigned bus) { return mdr_chips_off(&s.i2c[bus]); }
static bool at_floor() { return b.mx == HIGHEST_MX && b.cx == HIGHEST_CX; }
static bool touch_works(unsigned side) {
    const Chip &c = b.chips[side];
    return c.iovdd && c.avdd && booted(b, side) && wired(b, side) && clocked(b, side);
}
// Every chip has reported its identity.
static bool identified(unsigned bus) {
    const MdrChipBus &p = s.i2c[bus];
    bool ok = p.engine == ART_I2C_OK;
    for (unsigned i = 0; i < facts[bus].chips; ++i)
        ok = ok && p.chips[i].status == ART_I2C_OK && p.chips[i].reg == (bus ? 0x67 : 3) &&
             p.chips[i].value == (bus ? 0x80 : 0x0a66);
    return ok;
}
static enum ArtI2cStatus read(unsigned bus, unsigned chip, uint8_t reg, uint8_t in[2]) {
    return mdr_chips_transfer(&s.i2c[bus], chip, &reg, 1, in, 2);
}

// The firmware left everything off, this bus running, or the amplifier supply on.
static unsigned left_on(unsigned bus, unsigned which) {
    return !which ? 0 : which == 1 ? facts[bus].runs : +SUPPLY_RUNS;
}

static int sequences() {
    for (unsigned bus = 0; bus < BUSES; ++bus)
        for (unsigned left = 0; left < 3; ++left) {
            const unsigned running = left_on(bus, left);
            MdrChipBus &p = s.i2c[bus];
            MdrChipBusOwner &o = s.i2c_owner[bus];
            uint8_t in[2];
            EXPECT(prepare(s, running) && !b.accesses && !b.votes);
            EXPECT(bus_stop(bus) && !b.votes && read(bus, 0, 3, in) == ART_I2C_CLOSED);
            for (unsigned round = 0; round < 3; ++round) {
                const uint64_t before = b.us;
                EXPECT(bus_on(bus) && !b.broken && bus_works(b, bus) && identified(bus) && at_floor());
                EXPECT(b.us - before >= (bus ? 9000 : 5000));
                EXPECT(b.buses[bus].transfers == 2*facts[bus].chips*facts[bus].reads*(round + 1) + 2*round);
                // Neither a second start nor a new owner may forget what is on.
                EXPECT(!bus_on(bus) && !mdr_chips_open(&p, bus, &o) && bus_works(b, bus));
                // Nor may a second instance disturb it.
                static MdrChipBus second;
                EXPECT(mdr_chips_open(&second, bus, &o) && !mdr_chips_on(&second) && mdr_chips_off(&second));
                EXPECT(bus_works(b, bus));
                EXPECT(read(bus, facts[bus].chips - 1, bus ? 0x57 : 3, in) == ART_I2C_OK);
                EXPECT(in[0] == (bus ? 0x93 : 0x0a) && in[1] == (bus ? 0x81 : 0x66));
                EXPECT(read(bus, facts[bus].chips, 3, in) == ART_I2C_ARGUMENT);
                EXPECT(bus_stop(bus) && bus_off(b, bus) && !b.buses[bus].connected && at_floor());
                EXPECT(read(bus, 0, 3, in) == ART_I2C_CLOSED);
                const unsigned votes = b.votes;
                EXPECT(bus_stop(bus) && b.votes == votes && !b.broken);
            }
            // The USB repeater may need the supply until the release.
            EXPECT(b.l15b == (!bus || running == SUPPLY_RUNS));
            EXPECT(mdr_supply_release(&s.supply, 64, 64) && !b.l15b && !b.broken);
            EXPECT(mdr_chips_open(&p, bus, &o) && bus_on(bus));
            for (unsigned side = 0; side < SIDES; ++side) EXPECT(!b.chips[side].transfers && !b.chips[side].iovdd);
            EXPECT(!b.buses[!bus].transfers);
        }
    EXPECT(mdr_chips_transfer(nullptr, 0, nullptr, 0, nullptr, 0) == ART_I2C_ARGUMENT);
    return 0;
}

// All four users share MX and CX. In every order each one keeps working until
// it is stopped, and the level drops with the last one.
static bool start_user(unsigned user) { return user < SIDES ? on(s, user) : bus_on(user - SIDES); }
static bool stop_user(unsigned user) { return user < SIDES ? off(s, user) : bus_stop(user - SIDES); }
static bool user_works(unsigned user) { return user < SIDES ? touch_works(user) : bus_works(b, user - SIDES); }
static bool order_of(unsigned number, unsigned order[USERS]) {
    unsigned left = 0;
    for (unsigned i = 0; i < USERS; ++i) {
        order[i] = number >> 2*i & 3;
        left |= 1u << order[i];
    }
    return left == (1u << USERS) - 1;
}
static int together() {
    static const unsigned runs[] = {0, 1, 2, 3, AMPS_RUN, MOTOR_RUNS, AMPS_RUN | MOTOR_RUNS | 3};
    unsigned starts[USERS], stops[USERS], count = 0;
    for (unsigned first = 0; first < 256; ++first) {
        if (!order_of(first, starts)) continue;
        for (unsigned second = 0; second < 256; ++second) {
            if (!order_of(second, stops)) continue;
            const unsigned running = runs[count++ % 7];
            // The shared votes are released once every user of the firmware was
            // taken over. Clocks that it left on need their level even afterwards.
            const uint32_t floor = running ? 64 : 56;
            const unsigned released = running ? USERS : count % (USERS + 1);
            EXPECT(prepare(s, running));
            for (unsigned i = 0;; ++i) {
                if (i == released) EXPECT(mdr_supply_release(&s.supply, floor, floor));
                for (unsigned j = 0; j < i; ++j) EXPECT(user_works(starts[j]));
                if (i == USERS) break;
                EXPECT(start_user(starts[i]) && !b.broken);
                EXPECT(i < released ? at_floor() : b.mx == 3 && b.cx == 3);
            }
            for (unsigned i = 0; i < USERS; ++i) {
                EXPECT(stop_user(stops[i]) && !user_works(stops[i]) && !b.broken);
                EXPECT(b.mx == (i < USERS - 1 || running ? 3 : 2) && b.cx == b.mx);
                for (unsigned j = i + 1; j < USERS; ++j) EXPECT(user_works(stops[j]));
            }
            EXPECT(all_off(b) && bus_off(b, SPEAKERS) && bus_off(b, MOTOR));
        }
    }
    return count == 24*24 ? 0 : __LINE__;
}

static int floors() {
    // Index in the level table for a floor while on and while off
    const struct { uint32_t floor; unsigned on, off; } cases[] = {
        {56, 3, 2}, {64, 3, 3}, {65, 4, 4}, {448, 10, 10}};
    for (unsigned bus = 0; bus < BUSES; ++bus)
        for (const auto &mx : cases)
            for (const auto &cx : cases) {
                if (cx.floor > mx.floor) continue;
                EXPECT(prepare(s, 0, mx.floor, cx.floor));
                b.mx_needed = mx.off;
                b.cx_needed = cx.off;
                EXPECT(bus_on(bus) && b.mx == mx.on && b.cx == cx.on);
                EXPECT(bus_stop(bus) && b.mx == mx.off && b.cx == cx.off && !b.broken);
            }
    return 0;
}

static int refused_owners() {
    for (unsigned bus = 0; bus < BUSES; ++bus)
        for (unsigned i = 0; i < 6; ++i) {
            EXPECT(prepare(s, 0) && bus_on(bus) && bus_stop(bus));
            MdrChipBusOwner o = s.i2c_owner[bus];
            const unsigned votes = b.votes;
            static MdrSupply closed;
            if (i == 0) o.supply = nullptr;
            if (i == 1) o.supply = &closed;
            if (i == 2) o.engine.write32 = nullptr;
            if (i == 3) o.engine.polls = 0;
            EXPECT(!mdr_chips_open(&s.i2c[bus], i == 4 ? BUSES : bus, i == 5 ? nullptr : &o));
            // A refused owner also closes the previous one.
            uint8_t in[2];
            EXPECT(!bus_on(bus) && !bus_stop(bus) && read(bus, 0, 3, in) == ART_I2C_ARGUMENT && b.votes == votes);
        }
    // The same storage can serve the other bus later.
    EXPECT(prepare(s, 0) && bus_on(SPEAKERS) && bus_stop(SPEAKERS));
    EXPECT(mdr_chips_open(&s.i2c[SPEAKERS], MOTOR, &s.i2c_owner[MOTOR]));
    EXPECT(bus_on(SPEAKERS) && bus_works(b, MOTOR) && bus_off(b, SPEAKERS) && !b.broken);
    EXPECT(!mdr_chips_open(nullptr, 0, &s.i2c_owner[0]) && !mdr_chips_on(nullptr) && !mdr_chips_off(nullptr));
    return 0;
}

// The board was repaired. Nothing may stay on, touch must still work and a new
// start must succeed.
static int recovers(unsigned bus, bool touch) {
    EXPECT(!b.broken);
    if (touch) EXPECT(touch_works(MAIN));
    repair(b);
    if (b.lost_trigger) {
        // Indistinguishable from slow hardware. The resource stays blocked and
        // reported, and nothing that it feeds may lose its own supplies.
        EXPECT(!bus_on(bus) && bus_stop(bus) == !s.i2c[bus].held && !bus_on(bus) && !b.broken);
        if (touch) EXPECT(touch_works(MAIN) && off(s, MAIN) == !s.power.sides[MAIN].held && !b.broken);
        return 0;
    }
    EXPECT(bus_stop(bus) && !b.broken);
    b.hit = false;
    EXPECT(bus_on(bus) && bus_works(b, bus) && identified(bus) && bus_stop(bus) && bus_off(b, bus) && !b.broken);
    if (touch) EXPECT(touch_works(MAIN) && off(s, MAIN) && all_off(b));
    EXPECT(at_floor());
    return 0;
}

static int broken_parts() {
    static const uint8_t clocks[BUSES][5] = {{50, 51, 52, 53, 57}, {64, 65, 66, 67, 72}};
    static const enum ArtI2cStatus engines[] = {ART_I2C_PROTOCOL, ART_I2C_NO_FIFO, ART_I2C_BUSY};
    for (unsigned bus = 0; bus < BUSES; ++bus)
        for (unsigned i = 0; i < 20; ++i) {
            const bool touch = i >= 10;
            const unsigned part = i % 10;
            EXPECT(prepare(s, 0) && (!touch || on(s, MAIN)));
            if (part < 5) b.broken_clock = clocks[bus][part];
            if (part == 5) b.no_rate = true;
            if (part == 6) b.no_19_mhz = true;
            b.buses[bus].wrong_protocol = part == 7;
            b.buses[bus].no_fifo = part == 8;
            b.buses[bus].busy = part == 9;
            // Results of an earlier start must not remain.
            for (auto &chip : s.i2c[bus].chips) chip = {ART_I2C_OK, 0x5a, 0x5a5a};
            EXPECT(!bus_on(bus) && !s.i2c[bus].held && bus_off(b, bus) && !b.buses[bus].connected);
            EXPECT(s.i2c[bus].engine == (part < 7 ? ART_I2C_CLOSED : engines[part - 7]));
            // No chip was released.
            for (const Slave &slave : b.slaves) EXPECT(!slave.reset_since);
            for (const auto &chip : s.i2c[bus].chips)
                EXPECT(chip.status == ART_I2C_CLOSED && !chip.reg && !chip.value);
            if (const int line = recovers(bus, touch)) return line;
        }
    return 0;
}

// Every combination of missing, late and wrong chips
static int identities() {
    enum { FINE, LATE, MISSING, WRONG, KINDS = WRONG + 3 };
    static const uint8_t wrong_reg[] = {0x00, 0x57, 0x67};
    static const uint16_t wrong[BUSES][3] = {{0x0a65, 0x660a, 0}, {0x87, 0x9371, 0x7f}};
    for (unsigned bus = 0; bus < BUSES; ++bus)
        for (unsigned kinds = 0; kinds < (bus ? 8 : 512); ++kinds) {
            const unsigned kind[AMPS] = {kinds & 7, kinds >> 3 & 7, kinds >> 6};
            bool all = true, valid = true;
            unsigned retries = 0;
            for (unsigned i = 0; i < facts[bus].chips; ++i) valid = valid && kind[i] < (bus ? KINDS : KINDS - 1);
            if (!valid) continue;
            EXPECT(prepare(s, 0));
            for (unsigned i = 0; i < facts[bus].chips; ++i) {
                Slave &slave = b.slaves[bus ? AMPS + i : i];
                // The vendor driver tries 30 times.
                slave.absent = kind[i] == LATE ? 29 : kind[i] == MISSING ? 30 : 0;
                slave.foreign = kind[i] < WRONG ? 0 : kind[i] - WRONG + 1;
                retries += slave.absent ? 29 : 0;
                all = all && kind[i] < MISSING;
            }
            identity(b);
            const uint64_t before = b.us;
            EXPECT(bus_on(bus) == all && !b.broken && b.us - before >= 3000*retries);
            const MdrChipBus &p = s.i2c[bus];
            EXPECT(p.engine == ART_I2C_OK && (all ? identified(bus) : !p.held && bus_off(b, bus)));
            // The outcome names every chip that is missing or wrong.
            for (unsigned i = 0; i < facts[bus].chips; ++i) {
                const auto &chip = p.chips[i];
                EXPECT(chip.status == (kind[i] == MISSING ? ART_I2C_NACK : ART_I2C_OK));
                if (kind[i] == MISSING) EXPECT(chip.reg == (bus ? 0 : 3) && !chip.value);
                if (kind[i] >= WRONG)
                    EXPECT(chip.reg == (bus ? wrong_reg[kind[i] - WRONG] : 3) &&
                           chip.value == wrong[bus][kind[i] - WRONG]);
            }
            if (const int line = recovers(bus, false)) return line;
        }
    return 0;
}

// Each bit that the vendor drivers check must be right. The others may differ
// between revisions.
static int identity_bits() {
    static const struct { uint8_t at, bytes; uint16_t checked; } parts[BUSES][3] = {
        {{6, 2, 0x00ff}}, {{0x00, 1, 0x7c}, {0x57, 2, 0xffff}, {0x67, 1, 0x80}}};
    for (unsigned slave = 0; slave < SLAVES; ++slave)
        for (const auto &part : parts[slave == AMPS])
            for (unsigned bit = 0; bit < 8u*part.bytes; ++bit) {
                EXPECT(prepare(s, 0));
                b.slaves[slave].registers[part.at + part.bytes - 1 - bit/8] ^= uint8_t(1u << bit%8);
                EXPECT(bus_on(slave == AMPS) == !(part.checked >> bit & 1) && !b.broken);
            }
    return 0;
}

static int stuck_engine() {
    for (unsigned bus = 0; bus < BUSES; ++bus)
        for (unsigned deaf = 0; deaf < 2; ++deaf) {
            EXPECT(prepare(s, 0));
            b.buses[bus].hangs = true;
            b.buses[bus].deaf = deaf;
            EXPECT(!bus_on(bus) && !s.i2c[bus].held && !b.broken);
            for (unsigned i = 0; i < facts[bus].chips; ++i)
                EXPECT(s.i2c[bus].chips[i].status == (deaf ? ART_I2C_CLOSED : ART_I2C_TIMEOUT));
            // An engine that ignores the abort gets no second command.
            EXPECT(b.buses[bus].transfers == (deaf ? 1 : 30*facts[bus].chips));
            if (const int line = recovers(bus, false)) return line;
        }
    return 0;
}

// A lost reply to any vote of a start or a stop, before and after the release
static int unanswered_votes() {
    for (unsigned i = 0; i < 16; ++i) {
        const unsigned bus = i & 1;
        const bool touch = i & 2;
        const uint32_t floor = i & 8 ? 56 : 0;
        EXPECT(prepare(s, 0, floor, floor) && (!touch || on(s, MAIN)));
        const unsigned first = b.votes;
        EXPECT(bus_on(bus));
        const unsigned starts = b.votes - first;
        EXPECT(bus_stop(bus));
        const unsigned total = b.votes - first;
        EXPECT(starts && total > starts);
        for (unsigned vote = 1; vote <= total; ++vote) {
            EXPECT(prepare(s, 0, floor, floor) && (!touch || on(s, MAIN)));
            b.silent_vote = b.votes + vote;
            b.silent_applies = i & 4;
            EXPECT(bus_on(bus) == (vote > starts));
            if (vote > starts) EXPECT(!bus_stop(bus) && s.i2c[bus].held);
            EXPECT(!bus_on(bus) && bus_stop(bus) == !s.i2c[bus].held && !b.broken && (!touch || touch_works(MAIN)));
            repair(b);
            EXPECT(bus_stop(bus) && bus_off(b, bus) && bus_on(bus) && bus_works(b, bus) && identified(bus));
            EXPECT(bus_stop(bus) && bus_off(b, bus) && !b.broken && (!touch || (touch_works(MAIN) && off(s, MAIN))));
            EXPECT(all_off(b) && (floor ? b.mx == 2 && b.cx == 2 && !b.l15b : at_floor()));
        }
    }
    return 0;
}

static unsigned runs, failures;
static int damage(unsigned bus, Fault fault, unsigned running, bool touch, bool stopping) {
    for (unsigned at = 0;; ++at) {
        EXPECT(prepare(s, running));
        if (touch) EXPECT(on(s, MAIN));
        if (stopping) EXPECT(bus_on(bus));
        b.fault = fault;
        b.at = at;
        const bool ok = stopping ? bus_stop(bus) : bus_on(bus);
        if (!b.hit) {
            EXPECT(ok && at > 40);
            return 0;
        }
        ++runs;
        failures += !ok;
        EXPECT(!b.broken);
        // Success is only reported when it is true.
        if (ok) EXPECT(stopping ? bus_off(b, bus) && !s.i2c[bus].held : bus_works(b, bus) && identified(bus));
        if (!ok && stopping) EXPECT(s.i2c[bus].held && !bus_on(bus));
        if (const int line = recovers(bus, touch)) return line;
    }
}

// Zero or the line of the first failed check. The counts cover the sweeps.
extern "C" int mdr_power_test(unsigned counts[2]) {
    int (*const parts[])() = {sequences, together, floors, refused_owners, broken_parts, identities,
                            identity_bits, stuck_engine, unanswered_votes};
    for (auto part : parts) if (const int line = part()) return line;
    for (unsigned bus = 0; bus < BUSES; ++bus)
        for (unsigned i = 0; i < 24; ++i)
            if (const int line = damage(bus, i & 1 ? DEAD_BLOCK : BAD_ACCESS, left_on(bus, i / 8), i & 2, i & 4))
                return line;
    counts[0] = runs;
    counts[1] = failures;
    return 0;
}

#ifndef _WIN32
#include <stdio.h>
int main() {
    unsigned counts[2] = {};
    const int line = mdr_power_test(counts);
    printf("%d %d %u %u\n", line, b.broken, counts[0], counts[1]);
    return line != 0;
}
#endif
