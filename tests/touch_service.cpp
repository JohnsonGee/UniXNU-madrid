// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Run the touch service on the simulated board with the HID stream of the kernel as its
// consumer. Damage every register access of a start, a session and a stop once.
#include "touch/TouchService.h"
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

struct Sink {
    MdrTouchStream stream;
    uint8_t packet[MDR_TOUCH_REPORT_BYTES];
    uint64_t generation;
    unsigned count, opened, closed;
    bool refuse, missing, stays;   // takes no report, cannot open, cannot close
};
struct World {
    Board board;
    Database db;
    MdrPowerOwner power_owner;
    MdrPower power;
    geni_spi spi[SIDES];
    ArmSmmu4KIo smmu;
    MdrTouchCapture captures[SIDES];
    MdrTouchServiceOwner owner;
    MdrTouchService service;
    Sink sinks[SIDES];
    uint64_t ticks;
};
static World w, fresh;
static Board &b = w.board;
static unsigned runs, failures;

static bool receive(void *context, unsigned, uint64_t, const uint8_t *data, size_t n) {
    Sink &to = *static_cast<Sink *>(context);
    if (to.refuse || n != sizeof(to.packet)) return false;
    for (size_t i = 0; i < n; ++i) to.packet[i] = data[i];
    ++to.count;
    return true;
}
static bool hid_open(void *, const MdrTouchProfile *profile, geni_spi *spi) {
    Sink &to = w.sinks[profile->connector - MDR_MAIN_SCREEN];
    if (to.missing || to.generation || !mdr_stream_open(&to.stream, profile, spi, receive, &to)) return false;
    to.generation = profile->generation;
    ++to.opened;
    return true;
}
static MdrTouchResult hid_report(void *, unsigned connector, uint64_t generation, uint64_t ticks) {
    return mdr_stream_report(&w.sinks[connector - MDR_MAIN_SCREEN].stream, generation, ticks);
}
static MdrTouchResult hid_retry(void *, unsigned connector, uint64_t generation) {
    return mdr_stream_retry(&w.sinks[connector - MDR_MAIN_SCREEN].stream, generation);
}
static bool hid_close(void *, unsigned connector, uint64_t generation, uint64_t ticks) {
    Sink &to = w.sinks[connector - MDR_MAIN_SCREEN];
    if (to.stays || !mdr_stream_close(&to.stream, generation, ticks)) return false;
    to.generation = 0;
    ++to.closed;
    return true;
}
static uint64_t now(void *) { return ++w.ticks; }

// The firmware left the parts in running on and the engines in reserved without a FIFO.
static void setup(unsigned running, unsigned reserved, unsigned confirmed = 3) {
    w = {};
    b.reserved = reserved;
    reset(b, running);
    database(w.db);
    const ArtIo gcc = {&b, gcc_read, gcc_write, pause, 2000};
    w.power_owner = {{&b, rsc_read, rsc_write, pause, 3}, {&b, pmic_read, pmic_write, pause, 3}, {gcc},
                     {&b, tlmm_read, tlmm_write, pause, 3}, w.db.bytes, w.db.size, sleep, &b};
    for (unsigned side = 0; side < SIDES; ++side) {
        w.spi[side].se = {&b.ports[side], serial_read, serial_write, delay};
        w.spi[side].wrapper = {&b.ports[side], wrapper_read, nullptr, nullptr};
        w.spi[side].poll_limit = 200;
        if (confirmed >> side & 1) w.captures[side] = session(side, 1).capture;
    }
    w.smmu = {&b, 0x100000, smmu_read, smmu_read_wide, smmu_write, smmu_write_wide, smmu_barrier};
    w.owner = {&w.power, {&w.spi[0], &w.spi[1]}, w.captures, &w.smmu,
               {nullptr, b.cached, DMA_MEMORY, clean, clean_inval, inval, &b},
               {nullptr, hid_open, hid_report, hid_retry, hid_close}, now, nullptr};
}
static bool open_all() {
    return mdr_power_open(&w.power, &w.power_owner) && mdr_touch_service_open(&w.service, &w.owner);
}
static uint32_t pass() {
    const uint32_t wait = mdr_touch_service_run(&w.service);
    if (wait != MDR_TOUCH_IDLE) b.us += 1000 * uint64_t(wait);
    return wait;
}
static void passes(unsigned n) { while (n--) pass(); }
static bool running(unsigned side) { return mdr_touch_service_running(&w.service, MDR_MAIN_SCREEN + side); }
static bool works(unsigned side) {
    const Chip &c = b.chips[side];
    return running(side) && w.sinks[side].generation && c.avdd && booted(b, side) && wired(b, side) && clocked(b, side);
}
static bool stopped(unsigned side) { return !running(side) && !w.sinks[side].generation && side_off(b, side); }
// Press, move with the rest of a pass in between and lift a finger.
static bool touches(unsigned side) {
    Sink &sink = w.sinks[side];
    const unsigned before = sink.count;
    for (unsigned i = 0; i < 3; ++i) {
        const Finger one[] = {{4, 100 + i, 200 + i}};
        report(b, side, one, i < 2);
        pass();
        const unsigned x = sink.packet[3] + 256u*sink.packet[4], y = sink.packet[5] + 256u*sink.packet[6];
        const bool place = side ? x == 595 - 200 - (i < 2 ? i : 1) && y == 100 + (i < 2 ? i : 1)
                                : x == 100 + (i < 2 ? i : 1) && y == 200 + (i < 2 ? i : 1);
        if (sink.count != before + i + 1 || sink.packet[1] != (i < 2) || sink.packet[2] != 4 || !place ||
            b.chips[side].full) return false;
    }
    return pass() == 4 && sink.count == before + 3;
}
static bool closed() {
    for (unsigned i = 0; i < 5; ++i) {
        if (mdr_touch_service_close(&w.service)) return mdr_touch_service_close(&w.service);
        b.us += 1000000;
    }
    return false;
}

static int sessions() {
    for (unsigned i = 0; i < 64; ++i) {
        const unsigned reserved = i & 3, confirmed = (i >> 2 & 3) + 1, left = i >> 4;
        if (confirmed > 3) continue;
        setup(left, reserved, confirmed);
        EXPECT(mdr_power_open(&w.power, &w.power_owner) && !b.votes && !b.smmu.writes);
        const unsigned before = b.us == 1000000;
        EXPECT(before && mdr_touch_service_open(&w.service, &w.owner) && !b.votes);
        EXPECT(!mdr_power_open(&w.power, &w.power_owner) && !mdr_touch_service_open(&w.service, &w.owner));
        for (unsigned round = 0; round < 2; ++round) {
            passes(6);
            for (unsigned side = 0; side < SIDES; ++side) {
                const bool wanted = confirmed >> side & 1;
                EXPECT(wanted ? works(side) && touches(side) : !running(side) && !b.chips[side].transfers);
                // What the firmware left on without a confirmation stays as it is.
                if (!wanted && left >> side & 1) EXPECT(b.chips[side].avdd && b.chips[side].released);
            }
            // The SMMU is only needed by an engine that runs and has no FIFO.
            EXPECT(!!b.smmu.writes == !!(reserved & confirmed));
            EXPECT(closed() && !b.broken && mdr_touch_service_run(&w.service) == MDR_TOUCH_IDLE);
            for (unsigned side = 0; side < SIDES; ++side)
                if (confirmed >> side & 1) EXPECT(stopped(side) && w.sinks[side].opened == w.sinks[side].closed);
            EXPECT(w.power.supply.rsc && mdr_touch_service_open(&w.service, &w.owner));
        }
        EXPECT(closed());
    }
    return 0;
}

// Nothing is touched without a confirmation, and a wrong one turns the controller off.
static int confirmations() {
    setup(0, 0, 0);
    EXPECT(mdr_power_open(&w.power, &w.power_owner) && !mdr_touch_service_open(&w.service, &w.owner));
    EXPECT(mdr_touch_service_run(&w.service) == MDR_TOUCH_IDLE && !b.votes && closed() && b.us == 1000000);
    EXPECT(!mdr_touch_captures()[MAIN].mailbox && !mdr_touch_captures()[REAR].mailbox);
    for (unsigned i = 0; i < 6; ++i) {
        const unsigned side = i & 1;
        setup(0, 0);
        if (i < 2) w.captures[side].mailbox += 4;
        else if (i < 4) ++w.captures[side].sensor;
        else w.captures[side].rotation = 180;
        EXPECT(open_all());
        passes(20);
        EXPECT(stopped(side) && !w.sinks[side].opened && works(!side) && touches(!side));
        EXPECT((i < 4) == (b.chips[side].transfers != 0) && closed() && all_off(b) && !b.broken);
    }
    return 0;
}

static int refused_owners() {
    setup(0, 0);
    EXPECT(!mdr_power_open(nullptr, &w.power_owner) && !mdr_power_open(&w.power, nullptr));
    EXPECT(!mdr_touch_service_open(&w.service, &w.owner));   // the supply is closed
    EXPECT(!mdr_power_smmu(&w.power, &w.smmu) && !b.smmu.writes);
    EXPECT(mdr_power_open(&w.power, &w.power_owner));
    for (unsigned i = 0; i < 8; ++i) {
        MdrTouchServiceOwner o = w.owner;
        if (i == 0) o.power = nullptr;
        if (i == 1) o.captures = nullptr;
        if (i == 2) o.consumer.open = nullptr;
        if (i == 3) o.consumer.report = nullptr;
        if (i == 4) o.consumer.retry = nullptr;
        if (i == 5) o.consumer.close = nullptr;
        if (i == 6) o.now = nullptr;
        if (i == 7) o.spi[MAIN] = o.spi[REAR] = nullptr;
        EXPECT(!mdr_touch_service_open(&w.service, &o));
    }
    EXPECT(!mdr_touch_service_open(nullptr, &w.owner) && !mdr_touch_service_open(&w.service, nullptr));
    EXPECT(!mdr_touch_service_close(nullptr) && !mdr_touch_service_running(nullptr, MDR_MAIN_SCREEN));
    EXPECT(mdr_touch_service_run(nullptr) == MDR_TOUCH_IDLE && !b.votes);
    EXPECT(mdr_touch_service_open(&w.service, &w.owner));
    passes(3);
    EXPECT(!mdr_touch_service_running(&w.service, 0) && !mdr_touch_service_running(&w.service, 3));
    EXPECT(works(MAIN) && works(REAR) && closed() && all_off(b) && !b.broken);
    for (unsigned i = 0; i < MDR_WINDOWS; ++i) EXPECT(mdr_power_window(i)->bytes);
    EXPECT(mdr_power_window(MDR_RSC_WINDOW)->address == 0x18920000 && !mdr_power_window(MDR_WINDOWS));
    return 0;
}

// A block that does not answer while the board starts
static int missing_parts() {
    for (unsigned i = 0; i < 4; ++i) {
        setup(0, i == 3 ? 3 : 0);
        b.dead[i == 0 ? RSC : i == 1 ? PMIC : SMMU] = true;
        if (i == 2) b.dead[SMMU] = false, w.power_owner.cmd_db_bytes = 64;
        const bool ok = mdr_power_open(&w.power, &w.power_owner);
        EXPECT(ok == (i == 1 || i == 3) && !b.votes);
        if (!ok) {
            // The next attempt succeeds.
            b.dead[RSC] = false;
            w.power_owner.cmd_db_bytes = w.db.size;
            EXPECT(mdr_power_open(&w.power, &w.power_owner));
        }
        EXPECT(mdr_touch_service_open(&w.service, &w.owner));
        passes(30);
        // The rear supply needs the PMIC, and an engine without a FIFO needs the SMMU.
        EXPECT(running(MAIN) == (i != 3) && running(REAR) == (i == 0 || i == 2));
        EXPECT((i == 3) == (pass() == MDR_TOUCH_IDLE));
        EXPECT(closed() && all_off(b) && !b.broken);
    }
    // The route is refused without the memory or the registers of the SMMU.
    for (unsigned i = 0; i < 2; ++i) {
        setup(0, 2);
        if (i) w.owner.smmu = nullptr;
        else w.owner.memory.memory = nullptr;
        EXPECT(open_all());
        passes(30);
        EXPECT(works(MAIN) && touches(MAIN) && stopped(REAR) && closed() && all_off(b) && !b.broken);
    }
    return 0;
}

static int recorded_faults() {
    setup(0, 1);
    b.smmu.faults = 2;   // from a device that the firmware used
    EXPECT(open_all());
    passes(6);
    EXPECT(works(MAIN) && works(REAR) && touches(MAIN) && closed() && all_off(b) && !b.broken);
    return 0;
}

static int backpressure() {
    for (unsigned side = 0; side < SIDES; ++side) {
        setup(0, 0);
        EXPECT(open_all());
        passes(3);
        Sink &sink = w.sinks[side];
        const Finger down[] = {{1, 5, 6}};
        sink.refuse = true;
        report(b, side, down, 1);
        passes(50);
        EXPECT(works(side) && !sink.count && !b.chips[side].full && touches(!side));
        report(b, side, nullptr, 0);   // waits in the latch
        passes(3);
        EXPECT(b.chips[side].full);
        sink.refuse = false;
        pass();
        EXPECT(sink.count == 1 && sink.packet[1] == 1);
        pass();
        EXPECT(sink.count == 2 && !sink.packet[1] && sink.opened == 1 && touches(side));
        // A consumer that refuses the release keeps its controller on.
        report(b, side, down, 1);
        pass();
        sink.stays = true;
        EXPECT(!closed() && b.chips[side].released && side_off(b, !side));
        EXPECT(pass() == 1000 && b.chips[side].released);
        sink.stays = false;
        EXPECT(closed() && sink.closed == 1 && !sink.packet[1] && all_off(b) && !b.broken);
    }
    return 0;
}

// The controller disappears. It is started again and its contact is released before.
static int restarts() {
    for (unsigned i = 0; i < 8; ++i) {
        const unsigned side = i & 1, reserved = i & 2 ? 3 : 0;
        const bool forever = i & 4;
        setup(0, reserved);
        EXPECT(open_all());
        passes(6);
        Sink &sink = w.sinks[side];
        const Finger down[] = {{1, 5, 6}};
        report(b, side, down, 1);
        pass();
        EXPECT(sink.count == 1 && sink.packet[1] == 1);
        b.chips[side].absent = true;
        report(b, side, down, 1);
        pass();
        EXPECT(sink.closed == 1 && !sink.packet[1] && sink.count == 2 && works(!side));
        if (!forever) b.chips[side].absent = false;
        passes(20);
        EXPECT(touches(!side) && w.sinks[!side].opened == w.sinks[!side].closed + 1);
        if (!forever) EXPECT(works(side) && touches(side) && sink.opened == w.sinks[!side].opened + 1);
        else {
            // It stays off, also once it would answer.
            b.chips[side].absent = false;
            const unsigned transfers = b.chips[side].transfers;
            passes(20);
            EXPECT(stopped(side) && b.chips[side].transfers == transfers && w.service.sides[side].failures == 5);
        }
        EXPECT(closed() && all_off(b) && !b.broken);
    }
    return 0;
}

// Sessions that end early give up as well, unless many reports arrived in between.
static int flapping() {
    for (unsigned stable = 0; stable < 2; ++stable) {
        setup(0, 0, 1);
        EXPECT(open_all());
        unsigned session = 0;
        for (; session < 12; ++session) {
            passes(3);
            if (!running(MAIN)) break;
            for (unsigned i = 0; i < (stable ? 1000u : 999u); ++i) {
                const Finger down[] = {{1, i, 6}};
                report(b, MAIN, down, 1);
                pass();
            }
            b.chips[MAIN].absent = true;
            report(b, MAIN, nullptr, 0);
            pass();
            b.chips[MAIN].absent = false;
        }
        EXPECT(session == (stable ? 12 : 5) && closed() && all_off(b) && !b.broken);
    }
    return 0;
}

static int missing_consumer() {
    setup(0, 0);
    w.sinks[REAR].missing = true;
    EXPECT(open_all());
    passes(20);
    EXPECT(stopped(REAR) && !w.sinks[REAR].opened && works(MAIN) && touches(MAIN));
    EXPECT(pass() == 4 && closed() && all_off(b) && !b.broken);
    return 0;
}

// After a repair the service works, or it has turned the controller off. What a lost
// trigger leaves behind can only be reported, which the tests of the sequences cover.
static int settles() {
    EXPECT(!b.broken);
    repair(b);
    passes(40);
    EXPECT(!b.broken);
    const bool lost = b.lost_trigger || b.lost_command;
    for (unsigned side = 0; side < SIDES; ++side) {
        report(b, side, nullptr, 0);   // lifts what was pressed before
        pass();
        EXPECT(running(side) ? works(side) && touches(side) : lost || stopped(side));
        EXPECT(w.sinks[side].opened == w.sinks[side].closed + running(side));
    }
    EXPECT((closed() || lost) && (lost || all_off(b)) && !b.broken);
    return 0;
}
static int damage(Fault fault, unsigned reserved, unsigned phase) {
    setup(0, reserved);
    EXPECT(open_all());
    if (phase) passes(6);
    if (phase == 1)
        for (unsigned side = 0; side < SIDES; ++side) {
            const Finger down[] = {{1, 5, 6}};
            report(b, side, down, 1);
        }
    fresh = w;
    for (unsigned at = 0;; ++at) {
        w = fresh;
        b.fault = fault;
        b.at = at;
        if (phase == 2) closed();
        else passes(phase ? 1 : 6);
        if (!b.hit) {
            EXPECT(at > 20);
            return phase == 2 ? 0 : settles();
        }
        ++runs;
        if (phase == 2) {
            EXPECT(!b.broken);
            repair(b);
            EXPECT((closed() && all_off(b)) || b.lost_trigger || b.lost_command);
            EXPECT(!b.broken);
            continue;
        }
        failures += w.service.sides[MAIN].failures || w.service.sides[REAR].failures;
        if (const int line = settles()) return line;
    }
}

extern "C" int mdr_power_test(unsigned counts[2]) {
    int (*const parts[])() = {sessions, confirmations, refused_owners, missing_parts, recorded_faults, backpressure,
                              restarts, flapping, missing_consumer};
    for (auto part : parts) if (const int line = part()) return line;
    for (unsigned i = 0; i < 24; ++i)
        if (const int line = damage(i & 1 ? DEAD_BLOCK : BAD_ACCESS, i >> 1 & 3, i >> 3)) return line;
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
