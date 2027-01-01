// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Run both touch power sequences on the simulated board, up to HID reports, and
// damage every single register access once.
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
static unsigned reserved;   // sides whose engine has no FIFO
static bool prepare(unsigned running, uint32_t mx_floor = 0, uint32_t cx_floor = 0) {
    return prepare(s, running, mx_floor, cx_floor, reserved);
}

struct Sink { MdrTouchStream stream; uint8_t packet[MDR_TOUCH_REPORT_BYTES]; unsigned side, count; bool refuse; };
static Sink sinks[SIDES];
static bool receive(void *context, unsigned connector, uint64_t, const uint8_t *data, size_t n) {
    Sink &to = *static_cast<Sink *>(context);
    if (to.refuse || connector != MDR_MAIN_SCREEN + to.side || n != sizeof(to.packet)) return false;
    for (size_t i = 0; i < n; ++i) to.packet[i] = data[i];
    ++to.count;
    return true;
}
// Raw coordinates of the controller. The rear one is turned clockwise.
static bool contact(unsigned side, unsigned i, bool down, unsigned id, unsigned x, unsigned y) {
    const uint8_t *p = sinks[side].packet + 1 + 6*i;
    const unsigned h = p[2] + 256u*p[3], v = p[4] + 256u*p[5];
    return p[0] == down && p[1] == id && (side ? h == 595 - y && v == x : h == x && v == y);
}
static bool open_hid(unsigned side, uint64_t generation) {
    const MdrTouchProfile profile = session(side, generation);
    sinks[side] = {};
    sinks[side].side = side;
    return mdr_stream_open(&sinks[side].stream, &profile, &s.spi[side], receive, &sinks[side]);
}
static bool event_of(unsigned side, bool *event) {
    return mdr_touch_power_event(&s.power, MDR_MAIN_SCREEN + side, event);
}
// One polling pass of the owner
static bool service(unsigned side, uint64_t generation, uint64_t time, MdrTouchResult expected) {
    bool event = false;
    return event_of(side, &event) && event && mdr_stream_report(&sinks[side].stream, generation, time) == expected;
}
static bool idle(unsigned side) {
    bool event = true;
    return event_of(side, &event) && !event;
}
static bool frames(unsigned side, uint64_t generation) {
    const unsigned x = side ? 975 : 1207, y = side ? 595 : 2623;
    const Finger two[] = {{3, 0, 0}, {7, x, y}}, one[] = {{7, 600, 300}};
    const Sink &sink = sinks[side];
    if (!open_hid(side, generation) || !idle(side)) return false;
    report(b, side, two, 2);
    if (!service(side, generation, 1, MDR_TOUCH_HANDLED) || sink.count != 1 || sink.packet[61] != 2 ||
        !contact(side, 0, true, 3, 0, 0) || !contact(side, 1, true, 7, x, y) || b.chips[side].full ||
        !idle(side)) return false;
    report(b, side, one, 1);
    if (!service(side, generation, 2, MDR_TOUCH_HANDLED) || sink.count != 2 || sink.packet[61] != 2 ||
        !contact(side, 0, false, 3, 0, 0) || !contact(side, 1, true, 7, 600, 300) || !idle(side)) return false;
    report(b, side, nullptr, 0);
    return service(side, generation, 3, MDR_TOUCH_HANDLED) && sink.count == 3 && sink.packet[61] == 1 &&
           contact(side, 0, false, 7, 600, 300) && idle(side) && mdr_stream_close(&sinks[side].stream, generation, 4) &&
           !b.broken;
}

static bool untouched_rails() { return b.mx == HIGHEST_MX && b.cx == HIGHEST_CX; }
static unsigned held(unsigned side) { return s.power.sides[side].held; }
static bool works(unsigned side) {
    const Chip &c = b.chips[side];
    return c.iovdd && c.avdd && booted(b, side) && wired(b, side) && clocked(b, side);
}

static int sequence(unsigned side, unsigned running) {
    EXPECT(prepare(running) && !b.accesses && !b.votes);
    bool event;
    EXPECT(off(s, side) && !event_of(side, &event) && !b.votes);
    for (unsigned round = 0; round < 3; ++round) {
        const uint64_t before = b.us;
        EXPECT(on(s, side) && !b.broken && b.us - before >= 237000);
        EXPECT(works(side) && untouched_rails() && s.power.sides[side].mailbox == MAILBOX &&
               s.power.sides[side].sensor == SENSOR);
        EXPECT(!on(s, side) && !mdr_touch_power_open(&s.power, &s.owner));
        // A second instance cannot disturb it.
        static MdrTouchPower second;
        const MdrTouchProfile profile = session(side, 1);
        const unsigned connector = MDR_MAIN_SCREEN + side;
        EXPECT(mdr_touch_power_open(&second, &s.owner));
        EXPECT(!mdr_touch_power_on(&second, &profile) &&
               mdr_touch_power_off(&second, connector) && works(side));
        EXPECT(frames(side, round + 1) && !event_of(side, nullptr) && !event_of(!side, &event));
        EXPECT(off(s, side) && side_off(b, side) && !b.bus && drives(pin(b, side, RESET)) && untouched_rails());
        const unsigned votes = b.votes;
        EXPECT(!event_of(side, &event) && off(s, side) && b.votes == votes && !b.broken);
        // What the firmware left on the other side is not touched.
        EXPECT(!(running >> !side & 1) || (b.chips[!side].avdd && b.chips[!side].released));
        EXPECT(!b.chips[!side].transfers);
    }
    return 0;
}
static int sequences() {
    for (unsigned i = 0; i < 8; ++i) if (const int line = sequence(i & 1, i >> 1)) return line;
    return 0;
}

// Every order of switching two controllers. Each keeps working while the other
// one starts and stops, and only the last one gives up the shared votes.
static int together() {
    for (unsigned running = 0; running < 4; ++running)
        for (unsigned first = 0; first < 2; ++first) {
            const unsigned second = !first;
            EXPECT(prepare(running) && on(s, first) && frames(first, 1));
            EXPECT(on(s, second) && works(first) && works(second));
            EXPECT(frames(first, 2) && frames(second, 1));
            // Reports of both at once stay apart.
            const Finger left[] = {{1, 10, 20}}, right[] = {{2, 30, 40}};
            EXPECT(open_hid(first, 3) && open_hid(second, 3));
            report(b, first, left, 1);
            EXPECT(idle(second));
            report(b, second, right, 1);
            EXPECT(service(second, 3, 1, MDR_TOUCH_HANDLED) && service(first, 3, 1, MDR_TOUCH_HANDLED));
            EXPECT(contact(first, 0, true, 1, 10, 20) && contact(second, 0, true, 2, 30, 40));
            EXPECT(mdr_stream_close(&sinks[first].stream, 3, 2) && mdr_stream_close(&sinks[second].stream, 3, 2));
            for (unsigned round = 0; round < 2; ++round) {
                const unsigned leaving = round ? second : first, staying = !leaving;
                EXPECT(off(s, leaving) && side_off(b, leaving) && works(staying) && frames(staying, 4 + round));
                EXPECT(b.bus && untouched_rails());
                EXPECT(!mdr_touch_power_open(&s.power, &s.owner));
                EXPECT(on(s, leaving) && works(staying) && frames(staying, 6 + round) && frames(leaving, 8 + round));
            }
            EXPECT(off(s, first) && works(second) && off(s, second) && all_off(b) && untouched_rails() && !b.broken);
        }
    return 0;
}

static int rotations() {
    const unsigned wrong[][2] = {{0, 0}, {3, 0}, {MDR_MAIN_SCREEN, MDR_CW}, {MDR_MAIN_SCREEN, MDR_CCW},
                                 {MDR_REAR_SCREEN, MDR_NATIVE}, {MDR_REAR_SCREEN, 180}};
    EXPECT(prepare(0));
    MdrTouchProfile profile = session(MAIN, 1);
    for (const auto &w : wrong) {
        profile.connector = w[0];
        profile.capture.rotation = uint16_t(w[1]);
        EXPECT(!mdr_touch_power_on(&s.power, &profile));
    }
    EXPECT(!b.votes && !b.accesses && !held(MAIN) && !held(REAR) && b.us == 1000000);
    profile = session(REAR, 1);
    profile.capture.rotation = MDR_CCW;
    EXPECT(mdr_touch_power_on(&s.power, &profile) && works(REAR));
    EXPECT(mdr_stream_open(&sinks[REAR].stream, &profile, &s.spi[REAR], receive, &sinks[REAR]));
    const Finger corner[] = {{4, 0, 595}};
    sinks[REAR].side = REAR;
    report(b, REAR, corner, 1);
    EXPECT(service(REAR, 1, 1, MDR_TOUCH_HANDLED) && sinks[REAR].packet[2] == 4);
    EXPECT(sinks[REAR].packet[3] + 256*sinks[REAR].packet[4] == 595 &&
           sinks[REAR].packet[5] + 256*sinks[REAR].packet[6] == 975);
    EXPECT(mdr_stream_close(&sinks[REAR].stream, 1, 2) && off(s, REAR) && all_off(b) && !b.broken);
    // The address or the sensor is not the one that was confirmed.
    for (unsigned i = 0; i < 4; ++i) {
        profile = session(i & 1, 1);
        if (i < 2) profile.capture.mailbox += 4;
        else ++profile.capture.sensor;
        EXPECT(!mdr_touch_power_on(&s.power, &profile) && s.power.sides[i & 1].mailbox == MAILBOX);
        EXPECT(s.power.sides[i & 1].sensor == SENSOR && !held(i & 1) && all_off(b) && !b.broken);
    }
    return 0;
}

static unsigned early_side;
static int events(unsigned side) {
    // A report that arrives before the interrupt is armed must not be lost.
    EXPECT(prepare(0));
    const Finger finger[] = {{0, 5, 6}};
    early_side = side;
    s.supply.sleep_us = [](void *context, uint32_t us) {
        sleep(context, us);
        const Finger early[] = {{0, 5, 6}};
        if (us > 100000) report(*static_cast<Board *>(context), early_side, early, 1);
    };
    const Sink &sink = sinks[side];
    EXPECT(mdr_touch_power_open(&s.power, &s.owner) && on(s, side) && open_hid(side, 9));
    EXPECT(service(side, 9, 1, MDR_TOUCH_HANDLED) && contact(side, 0, true, 0, 5, 6) && idle(side));
    // The consumer refuses a packet. The next report waits in the latch.
    report(b, side, nullptr, 0);
    sinks[side].refuse = true;
    EXPECT(service(side, 9, 2, MDR_TOUCH_BACKPRESSURE) && sink.count == 1);
    report(b, side, finger, 1);
    sinks[side].refuse = false;
    EXPECT(mdr_stream_retry(&sinks[side].stream, 9) == MDR_TOUCH_HANDLED && contact(side, 0, false, 0, 5, 6));
    EXPECT(service(side, 9, 3, MDR_TOUCH_HANDLED) && contact(side, 0, true, 0, 5, 6) && sink.count == 3 &&
           idle(side));
    // An unreadable latch is an error and keeps the event.
    report(b, side, nullptr, 0);
    bool event = false;
    for (unsigned at = 0; at < 2; ++at) {
        b.fault = BAD_ACCESS;
        b.accesses = 0;
        b.at = at;
        EXPECT(!event_of(side, &event) && !event);
    }
    b.fault = NONE;
    EXPECT(service(side, 9, 4, MDR_TOUCH_HANDLED) && sink.count == 4 && idle(side));
    EXPECT(mdr_stream_close(&sinks[side].stream, 9, 5) && off(s, side) && all_off(b) && !b.broken);
    return 0;
}
static int both_events() {
    const int line = events(MAIN);
    return line ? line : events(REAR);
}

static int shared_levels() {
    // Index in the level table for a floor and the level needed by others.
    const struct { uint32_t floor; unsigned on, off; } cases[] = {
        {56, 3, 2}, {64, 3, 3}, {65, 4, 4}, {128, 4, 4}, {448, 10, 10}};
    for (const auto &mx : cases)
        for (const auto &cx : cases)
            for (unsigned side = 0; side < SIDES && cx.floor <= mx.floor; ++side) {
                EXPECT(prepare(0, mx.floor, cx.floor) && b.mx == mx.off && b.cx == cx.off);
                b.mx_needed = mx.off;
                b.cx_needed = cx.off;
                EXPECT(on(s, side) && b.mx == mx.on && b.cx == cx.on && frames(side, 1));
                EXPECT(on(s, !side) && off(s, side) && b.mx == mx.on && b.cx == cx.on && frames(!side, 1));
                EXPECT(off(s, !side) && all_off(b) && b.mx == mx.off && b.cx == cx.off && !b.broken);
            }
    EXPECT(!prepare(0, 449, 64) && !prepare(0, 64, 65) && !prepare(0, 64, 0) && !prepare(0, 0, 64) && !b.votes);
    return 0;
}

static int refused_owners() {
    for (unsigned i = 0; i < 10; ++i) {
        EXPECT(prepare(0) && on(s, MAIN) && off(s, MAIN) && on(s, REAR) && off(s, REAR));
        MdrTouchOwner o = s.owner;
        const unsigned side = i & 1, votes = b.votes;
        geni_spi spi = s.spi[side];
        static MdrSupply closed;
        if (i == 0) o.supply = nullptr;
        if (i == 1) o.supply = &closed;
        if (i == 2) o.spi[MAIN] = o.spi[REAR] = nullptr;
        if (i == 3) s.supply.spmi = nullptr;
        if (i == 4 || i == 5) { spi.se.rd = nullptr; o.spi[side] = &spi; }
        if (i == 6 || i == 7) { spi.se.wr = nullptr; o.spi[side] = &spi; }
        if (i == 8 || i == 9) { spi.wrapper.rd = nullptr; o.spi[side] = &spi; }
        // A refused owner also closes the previous one.
        EXPECT(!mdr_touch_power_open(&s.power, &o) && b.votes == votes);
        for (unsigned j = 0; j < SIDES; ++j) EXPECT(!on(s, j) && !off(s, j) && b.votes == votes);
    }
    // One controller can be left out, and the main one needs no PMIC.
    for (unsigned side = 0; side < SIDES; ++side) {
        EXPECT(prepare(0));
        s.owner.spi[!side] = nullptr;
        if (side == MAIN) s.supply.spmi = nullptr;
        bool event;
        EXPECT(mdr_touch_power_open(&s.power, &s.owner) && !on(s, !side) && !off(s, !side) && !b.votes);
        EXPECT(on(s, side) && frames(side, 1) && !event_of(!side, &event) && off(s, side) && all_off(b) && !b.broken);
    }
    const MdrTouchProfile profile = session(MAIN, 1);
    EXPECT(prepare(0) && !mdr_touch_power_open(&s.power, nullptr) && !on(s, MAIN) && !on(s, REAR));
    EXPECT(!mdr_touch_power_open(nullptr, &s.owner) && !mdr_touch_power_off(nullptr, MDR_MAIN_SCREEN) &&
           !mdr_touch_power_on(nullptr, &profile));
    EXPECT(prepare(0) && !mdr_touch_power_on(&s.power, nullptr) && !b.votes);
    return 0;
}

// The board was repaired. Nothing may stay on, the other controller must still
// work and a new start must succeed. What the firmware left on is only known
// after one complete cycle.
static int recovers(unsigned side, bool both, unsigned running = 0) {
    const unsigned other = !side;
    EXPECT(!b.broken);
    if (!held(side) && !(running >> side & 1)) EXPECT(side_off(b, side));
    if (both) EXPECT(works(other));
    repair(b);
    EXPECT(take_faults(s));
    if (both) EXPECT(frames(other, 2));
    if (b.lost_trigger || b.lost_command) {
        // Indistinguishable from slow hardware. The resource stays blocked and
        // reported, and nothing that it feeds may lose its own supplies.
        EXPECT(!on(s, side) && off(s, side) == !held(side) && !on(s, side) && (!both || works(other)));
        if (both) EXPECT(off(s, other) == !held(other));
        // The pin of the PMIC belongs to the rear controller alone.
        if (!b.lost_trigger) EXPECT(side == REAR && !held(other) && (!both || b.bus == !!held(side)));
        EXPECT(!b.broken);
        return 0;
    }
    EXPECT(off(s, side) && (side_off(b, side) || running) && untouched_rails() && !b.broken);
    b.hit = false;
    EXPECT(on(s, side) && frames(side, 2) && off(s, side) && side_off(b, side) && !b.broken);
    if (!both) EXPECT(on(s, other));
    EXPECT(works(other) && frames(other, 3) && off(s, other) && all_off(b) && untouched_rails() && !b.broken);
    EXPECT(drives(pin(b, MAIN, RESET)) && drives(pin(b, REAR, RESET)));
    return 0;
}

static int broken_parts() {
    for (unsigned i = 0; i < 40; ++i) {
        const unsigned side = i / 10 % 2, part = i % 10;
        const bool both = i >= 20;
        // The controllers share the first four clocks. The DMA tests cover an
        // engine without a FIFO once it may use the memory.
        if ((both && part < 4) || (part == 9 && reserved)) continue;
        EXPECT(prepare(0) && (!both || on(s, !side)));
        Chip &c = b.chips[side];
        if (part < 5) b.broken_clock = int(22 + part + (part == 4 ? side : 0));
        if (part == 5) c.absent = true;
        if (part == 6) c.foreign = true;
        if (part == 7) c.wrong_protocol = true;
        if (part == 8) b.no_rate = true;
        if (part == 9) c.no_fifo = true;
        identity(b);
        EXPECT(!on(s, side) && !held(side) && side_off(b, side) && (both || all_off(b)));
        // Only the controller itself is a reason to have released reset.
        EXPECT((part == 5 || part == 6) == !!c.reset_since);
        if (const int line = recovers(side, both)) return line;
    }
    return 0;
}

// The pin that supplies the rear controller is of an unknown or smaller kind.
static int broken_pmic() {
    const uint8_t wrong[][2] = {{0x04, 0x11}, {0x05, 0x10}, {0x05, 0x11}, {0x05, 0x01}};
    for (const auto &w : wrong)
        for (unsigned both = 0; both < 2; ++both) {
            EXPECT(prepare(0) && (!both || on(s, MAIN)));
            const uint8_t good = b.pmic[w[0]];
            const unsigned votes = b.votes;
            b.pmic[w[0]] = w[1];
            EXPECT(!on(s, REAR) && !held(REAR) && side_off(b, REAR) && b.votes == votes);
            b.pmic[w[0]] = good;
            if (const int line = recovers(REAR, both)) return line;
        }
    return 0;
}

// Without a 75 MHz source the faster one must stay unused at these levels.
static int slower_source() {
    for (unsigned sides = 1; sides < 4; ++sides) {
        EXPECT(prepare(0, 64, 64));
        b.no_75_mhz = sides;
        EXPECT(on(s, MAIN) && on(s, REAR) && b.mx == 3 && b.cx == 3 && frames(MAIN, 1) && frames(REAR, 1));
        EXPECT(off(s, MAIN) && off(s, REAR) && all_off(b) && !b.broken);
    }
    return 0;
}

// A lost reply to any vote of a start or a stop, before and after the release
static int unanswered_votes() {
    for (unsigned i = 0; i < 16; ++i) {
        const unsigned side = i & 1;
        const bool both = i & 2, applies = i & 4;
        const uint32_t floor = i & 8 ? 56 : 0;
        EXPECT(prepare(0, floor, floor) && (!both || on(s, !side)));
        const unsigned first = b.votes;
        EXPECT(on(s, side));
        const unsigned starts = b.votes - first;
        EXPECT(off(s, side));
        const unsigned total = b.votes - first;
        // The rear controller has no rail of its own.
        EXPECT((starts || both) && (total > starts) == (side == MAIN || !both));
        for (unsigned vote = 1; vote <= total; ++vote) {
            EXPECT(prepare(0, floor, floor) && (!both || on(s, !side)));
            b.silent_vote = b.votes + vote;
            b.silent_applies = applies;
            EXPECT(on(s, side) == (vote > starts));
            if (vote > starts) EXPECT(!off(s, side) && held(side));
            EXPECT(!on(s, side) && off(s, side) == !held(side) && !b.broken);
            if (both) EXPECT(frames(!side, 1));
            repair(b);
            // A controller that stopped halfway still counts for the votes that it
            // has left when the other one runs in between.
            if (!both) EXPECT(on(s, !side) && frames(!side, 1));
            EXPECT(off(s, !side) && !b.broken && off(s, side) && all_off(b) && !b.broken);
            if (floor) EXPECT(b.mx == 2 && b.cx == 2);
            EXPECT(on(s, side) && frames(side, 2) && off(s, side) && all_off(b) && !b.broken);
        }
    }
    return 0;
}

// Too large for the stack of the freestanding Windows build
static smmu::Model saved, good;

// Wrapper 4 reaches nothing but the four pages and can only read the ones that
// it sends from. Without a route it reaches nothing at all.
static bool isolated(bool routed) {
    static const uint64_t outside[] = {0, 0x3ffff000, 0x40004000, 0x40006fff, 0x50000000, 0xffffffff, 0x140000000,
                                       DMA_MEMORY, 0x80000000};
    saved = b.smmu;
    // Storage and the display keep what the firmware gave them.
    bool result = translate(b, 0x8c0000000, true, smmu::UFS) == 0x8c0000000 &&
                  translate(b, 0xe1000000, false, smmu::DISPLAY) == 0xe1000000;
    for (uint64_t address : outside) result &= !translate(b, address, false) && !translate(b, address, true);
    for (unsigned page = 0; page < 4; ++page)
        for (unsigned at = 0; at < 4096; at += 4095) {
            const uint64_t address = 0x40000000 + 4096*page + at, there = routed ? DMA_MEMORY + 4096*page + at : 0;
            result &= translate(b, address, false) == there && translate(b, address, true) == (page & 1 ? there : 0);
        }
    result &= !b.broken;
    b.smmu = saved;
    return result;
}
// A side without a FIFO stays off, the other one works, and a later success needs
// no new start of the board.
static int refused(bool again) {
    for (unsigned side = 0; side < SIDES; ++side) {
        const bool needs = reserved >> side & 1;
        EXPECT(on(s, side) == !needs && !!held(side) == !needs && (needs || frames(side, 1)));
        EXPECT(off(s, side) && side_off(b, side) && !b.broken);
    }
    EXPECT(all_off(b) && isolated(false));
    repair(b);
    EXPECT(take_faults(s) && mdr_touch_dma_open(&s.dma, &s.dma_owner) == again);
    if (again) EXPECT(isolated(true) && on(s, MAIN) && on(s, REAR) && frames(MAIN, 2) && frames(REAR, 2));
    return b.broken;
}

// States of the SMMU and mistakes of its owner. Nothing may be routed then.
static int refused_smmu() {
    if (!reserved) return 0;
    for (unsigned i = 0; i < 13; ++i) {
        EXPECT(prepare(s, 0, 0, 0, reserved, false));
        good = b.smmu;
        const MdrTouchDmaOwner owner = s.dma_owner;
        MdrTouchDmaOwner &o = s.dma_owner;
        if (i == 0) { b.smmu.match[9] = smmu::VALID | smmu::TOUCH; b.smmu.route[9] = smmu::FAULTING; }
        if (i == 1) b.smmu.faults = 2;
        if (i == 2) s.smmu.slots = 0;
        if (i == 3) o.smmu = nullptr;
        if (i == 4) o.memory = nullptr;
        if (i == 5) o.memory += 8;
        if (i == 6) o.physical += 0x800;
        if (i == 7) o.physical = (1ull << 36) - 0x6000;
        if (i == 8) o.physical = 1ull << 36;
        if (i == 9) o.clean = nullptr;
        if (i == 10) o.clean_inval = nullptr;
        if (i == 11) o.inval = nullptr;
        // Here the SMMU may have seen the memory, so there is no second attempt.
        if (i == 12) b.smmu.stuck = true;
        const unsigned writes = b.smmu.writes;
        EXPECT(!mdr_touch_dma_open(&s.dma, &s.dma_owner));
        EXPECT((i < 2 || i == 12) == (b.smmu.writes != writes));
        b.smmu.match[9] = good.match[9];
        b.smmu.route[9] = good.route[9];
        b.smmu.faults = 0;
        b.smmu.stuck = false;
        s.smmu.slots = smmu::SLOTS;
        o = owner;
        if (const int line = refused(i < 12)) return line;
    }
    EXPECT(prepare(0) && !mdr_touch_dma_open(&s.dma, &s.dma_owner) && isolated(true));
    EXPECT(!mdr_touch_dma_open(nullptr, &s.dma_owner));
    s.dma = {};
    EXPECT(!mdr_touch_dma_open(&s.dma, nullptr) && !mdr_touch_dma_use(&s.dma, 0, &s.spi[0]) &&
           !mdr_touch_dma_use(nullptr, 0, &s.spi[0]));
    EXPECT(prepare(0) && !mdr_touch_dma_use(&s.dma, 2, &s.spi[0]) && !mdr_touch_dma_use(&s.dma, 0, nullptr));
    return 0;
}

// The route disappears or the transfer never ends, before a start and while
// reports arrive.
static int broken_dma() {
    for (unsigned i = 0; i < 24; ++i) {
        const unsigned side = i & 1, part = i / 2 % 6;
        const bool late = i >= 12;
        if (!(reserved >> side & 1)) continue;
        EXPECT(prepare(0) && on(s, !side) && (!late || (on(s, side) && open_hid(side, 1))));
        good = b.smmu;
        auto &bank = b.smmu.banks[TOUCH_BANK];
        EXPECT(b.smmu.match[TOUCH_SLOT] == (smmu::VALID | smmu::TOUCH) && b.smmu.route[TOUCH_SLOT] == TOUCH_BANK);
        if (part == 0) b.smmu.route[TOUCH_SLOT] = smmu::FAULTING;
        if (part == 1) b.smmu.match[TOUCH_SLOT] = 0;
        if (part == 2) bank.roots[0] += 4096;
        if (part == 3) b.chips[side].hangs = true;
        // A recorded fault blocks the next start but not a running controller.
        if (part == 4) smmu::status(bank) |= 2;
        if (part == 5) b.smmu.faults = 2;
        if (!late) {
            EXPECT(!on(s, side) && !held(side) && side_off(b, side) && works(!side));
            EXPECT((part == 3) == !!b.chips[side].transfers);
        } else {
            report(b, side, nullptr, 0);
            EXPECT(service(side, 1, 1, part >= 4 ? MDR_TOUCH_HANDLED : MDR_TOUCH_REPROBE));
            EXPECT(mdr_stream_close(&sinks[side].stream, 1, 2) && off(s, side) && side_off(b, side) && works(!side));
        }
        if (part >= 4) EXPECT(take_faults(s));
        else b.smmu = good;
        if (const int line = recovers(side, true)) return line;
        EXPECT(isolated(true));
    }
    return 0;
}

static unsigned runs, failures;
static Setup fresh;   // state before the damaged call
// Damage every access that routes the stream. A success must be real, and after a
// failure the engines must not reach anything else.
static int damaged_smmu() {
    if (!reserved) return 0;
    EXPECT(prepare(s, 0, 0, 0, reserved, false));
    fresh = s;
    for (unsigned mode = 0; mode < 4; ++mode)
        for (unsigned at = 0;; ++at) {
            s = fresh;
            b.fault = mode & 1 ? DEAD_BLOCK : BAD_ACCESS;
            b.reports = mode & 2;
            b.at = at;
            const bool ok = mdr_touch_dma_open(&s.dma, &s.dma_owner);
            if (!b.hit) {
                EXPECT(ok && at > 700);
                break;
            }
            ++runs;
            failures += !ok;
            EXPECT(!b.broken);
            repair(b);
            EXPECT(take_faults(s));
            // A lost write can leave the route half done. It must still end in the four pages.
            EXPECT(isolated(ok) || (!ok && isolated(true)));
            for (unsigned side = 0; side < SIDES; ++side) {
                const bool works_now = ok || !(reserved >> side & 1);
                EXPECT(on(s, side) == works_now && (!works_now || frames(side, 1)) && off(s, side));
            }
            EXPECT(all_off(b) && !b.broken);
        }
    return 0;
}

static int damage(Fault fault, unsigned side, unsigned running, bool both, bool stopping) {
    EXPECT(prepare(running));
    if (both) EXPECT(on(s, !side));
    if (stopping) EXPECT(on(s, side));
    fresh = s;
    for (unsigned at = 0;; ++at) {
        s = fresh;
        b.fault = fault;
        b.at = at;
        const bool ok = stopping ? off(s, side) : on(s, side);
        if (!b.hit) {
            EXPECT(ok && at > 40);
            return 0;
        }
        ++runs;
        failures += !ok;
        EXPECT(!b.broken);
        // Success is only reported when it is true.
        if (ok && stopping) EXPECT(side_off(b, side) && !held(side) && b.bus == both);
        if (ok && !stopping) {
            EXPECT(works(side));
            repair(b);
            // Reports arrive. One lost acknowledgement may leave a false event before them.
            bool event;
            EXPECT(event_of(side, &event) && frames(side, 1));
        }
        if (!ok && stopping) EXPECT(held(side) && !on(s, side));
        if (const int line = recovers(side, both, stopping ? running & ~(1u << side) : running)) return line;
    }
}

// Zero or the line of the first failed check. The counts cover the sweeps.
extern "C" int mdr_power_test(unsigned counts[2]) {
    int (*const parts[])() = {sequences, together, rotations, both_events, shared_levels, refused_owners,
                            broken_parts, broken_pmic, slower_source, unanswered_votes, refused_smmu,
                            broken_dma, damaged_smmu};
    for (reserved = 0; reserved < 4; ++reserved) {
        for (auto part : parts) if (const int line = part()) return line;
        for (unsigned i = 0; i < 32; ++i)
            if (const int line = damage(i & 1 ? DEAD_BLOCK : BAD_ACCESS, i >> 1 & 1, i & 4 ? 3 : 0, i & 8, i & 16))
                return line;
    }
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
