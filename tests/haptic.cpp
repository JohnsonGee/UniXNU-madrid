// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Play pulses on a simulated haptic driver behind the I2C bus of the simulated
// board, with its own clock, and damage every single register access once.
#include "PowerBoard.h"
#include "links/Haptic.h"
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
#define RULE(ok) rule(b, (ok), __LINE__)

enum { EXPECTED_HZ = 170, LOG = 16, FORGET_US = 1000 };

// The chip after its public data sheet. It counts the half waves of a pulse at
// the resonance of the motor, brakes for eight more and then rests.
struct Motor {
    struct Pulse { uint64_t from, to; uint8_t level; };
    uint8_t registers[256];
    Pulse pulses[LOG];     // everything that moved the motor
    unsigned count, hertz;
    uint64_t still;        // when the brake ends
    bool endless, late;    // faults: a stop that never comes, or only after 100 ms
    uint8_t trouble;       // event of the next pulse

    bool driving() const { return count && b.us < pulses[count - 1].to; }
    bool moving() const { return count && b.us < still; }
    void defaults() {
        for (uint8_t &byte : registers) byte = 0;
        static const uint8_t values[][2] = {
            {0x02, 0x10}, {0x03, 0xff}, {0x06, 0x11}, {0x07, 0x80}, {0x08, 0x14}, {0x0a, 0x01}, {0x18, 0x1e},
            {0x19, 0x8d}, {0x1a, 0x6a}, {0x1c, 0x58}, {0x1d, 0xff}, {0x1e, 0x50}, {0x1f, 4}, {0x20, 6}, {0x21, 8},
            {0x22, 0x0c}, {0x4d, 0x24}, {0x4e, 0x04}};
        for (const auto &value : values) registers[value[0]] = value[1];
    }
    void brake() {
        still = pulses[count - 1].to + 8000000/(2*hertz);
        if (late) still += 100000;
        if (endless) still = UINT64_MAX;
    }
    void reset() {
        if (driving()) pulses[count - 1].to = b.us;
        still = 0;
        defaults();
    }
    uint8_t load(uint8_t reg) {
        switch (reg) {
        case 0x00: case 0x57: case 0x58: case 0x67: return b.slaves[AMPS].registers[reg];
        case 0x02: {
            uint8_t events = registers[reg];
            registers[reg] = 0;
            if (count && !moving()) { events |= 1 | trouble; trouble = 0; }
            return events;
        }
        case 0x27: return uint8_t((count ? 384000/hertz : 0) >> 8);
        case 0x28: return uint8_t(count ? 384000/hertz : 0);
        case 0x3f: return driving() || (moving() && endless) ? 6 : moving() ? 11 : 0;
        default: return registers[reg];
        }
    }
    void store(uint8_t reg, uint8_t value) {
        static const uint8_t known[] = {0x06, 0x08, 0x09, 0x18, 0x19, 0x1c, 0x1d, 0x1e, 0x1f, 0x20, 0x21, 0x4c, 0x4d};
        bool listed = false;
        for (uint8_t one : known) listed = listed || one == reg;
        RULE(listed || b.hit);   // the engine may have missed the length of the transfer
        registers[reg] = value;
        if (reg != 0x09) return RULE(!moving() || b.hit);
        RULE(value == 1 || value == 2);
        if (value == 2) {
            if (!driving()) return;
            pulses[count - 1].to = b.us;
            return brake();
        }
        // Neither a pulse on top of another nor one of a chip without its settings
        RULE(!moving() && registers[0x08] == 0x1e && registers[0x06] == 0x11 && registers[0x4c] == 0x40 &&
             registers[0x4d] == 4 && registers[0x19] == 24000/EXPECTED_HZ && registers[0x21] == 8);
        const unsigned first = registers[0x1f], second = registers[0x20];
        RULE(first && second && first < 255 && second < 255 && count < LOG);
        RULE(registers[0x1d] >> 7 && (registers[0x1d] & 127) == registers[0x1e] && registers[0x1e] &&
             registers[0x1e] < 128);
        pulses[count++] = {b.us, b.us + (first + second)*500000ull/hertz, registers[0x1e]};
        brake();
    }
};
static Motor motor;
static uint8_t deaf;   // a register that takes another value than the one written
static void motor_reset() { motor.reset(); }
static uint8_t motor_load(uint8_t reg) { return motor.load(reg); }
static void motor_store(uint8_t reg, uint8_t value) { motor.store(reg, deaf == reg ? uint8_t(~value) : value); }
static const Device device = {motor_reset, motor_load, motor_store};
static MdrHaptic h;

static uint64_t now() { return b.us/1000; }
static bool ready(unsigned running = 0) {
    motor = {};
    motor.hertz = 175;
    motor.defaults();
    h = {};
    if (!prepare(s, running)) return false;
    b.slaves[AMPS].device = &device;
    return mdr_haptic_open(&h, &s.i2c_owner[MOTOR], EXPECTED_HZ);
}
static bool started(unsigned running = 0) { return ready(running) && mdr_haptic_on(&h); }
static bool play(uint64_t at, unsigned ms, unsigned level = 100) {
    const MdrHapticPulse pulse = {at, uint16_t(ms), uint8_t(level)};
    return mdr_haptic_play(&h, &pulse);
}
// Call at the times that the driver asks for. Returns the number of calls, or 0
// if it never comes to rest.
static unsigned settle(unsigned late_ms = 0) {
    for (unsigned calls = 1; calls < 1000; ++calls) {
        const uint64_t next = mdr_haptic_run(&h, now());
        if (next == MDR_HAPTIC_IDLE) return calls;
        if (next <= now()) return 0;
        b.us = (next + late_ms)*1000;
    }
    return 0;
}
static bool near(uint64_t value, uint64_t want, uint64_t margin) {
    return value + margin >= want && value <= want + margin;
}
static uint64_t length(unsigned pulse) { return motor.pulses[pulse].to - motor.pulses[pulse].from; }

static int on_time() {
    for (unsigned hertz = 150; hertz <= 190; hertz += 20)
        for (unsigned running = 0; running <= MOTOR_RUNS; running += MOTOR_RUNS) {
            EXPECT(started(running) && h.state == MDR_HAPTIC_READY && !motor.count && !b.broken);
            motor.hertz = hertz;
            const uint64_t first = now() + 5;
            static const unsigned at[] = {0, 100, 400, 1200}, ms[] = {20, 200, 700, 1}, level[] = {127, 64, 1, 90};
            for (unsigned i = 0; i < 4; ++i) EXPECT(play(first + at[i], ms[i], level[i]));
            EXPECT(mdr_haptic_run(&h, now()) == first && !motor.count);
            EXPECT(settle() && motor.count == 4 && h.state == MDR_HAPTIC_READY && !h.dropped && !b.broken);
            for (unsigned i = 0; i < 4; ++i) {
                // A motor below the expected resonance is stopped on time, and one above it ends its waves
                // earlier. One wave is the shortest pulse.
                const uint64_t want = 1000ull*(ms[i] == 1 ? 6 : ms[i]), drift = hertz > EXPECTED_HZ ? want/8 : 0;
                EXPECT(near(motor.pulses[i].from, 1000*(first + at[i]), 1000) && motor.pulses[i].level == level[i]);
                EXPECT(length(i) + drift + 3500 >= want && length(i) <= want + 3500);
            }
            EXPECT(h.hertz == hertz && h.events == 0x01 && !motor.moving());
            EXPECT(mdr_haptic_run(&h, now() + 100000) == MDR_HAPTIC_IDLE && motor.count == 4);
            EXPECT(mdr_haptic_off(&h) && bus_off(b, MOTOR) && !b.broken);
        }
    return 0;
}

// Without any further call the chip ends the longest pulse itself.
static int nobody_calls() {
    EXPECT(started() && play(now(), 1490) && !play(now() + 3000, 1500) && !play(now() + 3000, 65535));
    EXPECT(mdr_haptic_run(&h, now()) > now() + 1480 && motor.count == 1);
    b.us += 1700000;
    EXPECT(!motor.moving() && length(0) < 1500000);
    EXPECT(play(now(), 20) && mdr_haptic_run(&h, now()) != MDR_HAPTIC_IDLE && motor.count == 2 && !b.broken);
    return 0;
}

// Cancel before the start, in every millisecond of a pulse and of its brake.
static int cancelled() {
    for (unsigned ms = 0; ms < 80; ++ms) {
        EXPECT(started());
        const uint64_t at = now() + 5;
        EXPECT(play(at, 30) && play(at + 100, 50) && play(at + 200, 50));
        for (uint64_t next; (next = mdr_haptic_run(&h, now())) != MDR_HAPTIC_IDLE && next < at - 5 + ms;)
            b.us = next*1000;
        b.us = (at - 5 + ms)*1000;
        const bool waiting = !motor.count, driving = motor.driving();
        const uint64_t before = b.us, next = mdr_haptic_cancel(&h, now());
        EXPECT(h.count == 0 && !motor.driving() && (waiting || motor.count == 1));
        if (driving) EXPECT(motor.pulses[0].to - before < 1000);
        // A new pulse waits until the chip confirms the stop.
        EXPECT(play(now(), 20, 50));
        if (next != MDR_HAPTIC_IDLE) EXPECT(mdr_haptic_run(&h, now()) > now() && motor.count == 1);
        EXPECT(settle() && !b.broken && h.state == MDR_HAPTIC_READY && !h.dropped);
        EXPECT(motor.count == (waiting ? 1 : 2) && motor.pulses[motor.count - 1].level == 50);
        b.us += 1000000;
        EXPECT(settle() && motor.count == (waiting ? 1 : 2));
    }
    return 0;
}

// The chip confirms the stop late or never.
static int unconfirmed() {
    for (unsigned i = 0; i < 6; ++i) {
        EXPECT(started());
        motor.late = i < 2;
        motor.endless = i >= 2;
        const uint64_t at = now();
        EXPECT(play(at, 30) && play(at + 60, 20, 50) && mdr_haptic_run(&h, now()) == at + 30);
        if (i & 1) mdr_haptic_cancel(&h, now());
        if (i >= 4) b.silent_vote = b.votes + 1;   // and the supply does not confirm its end
        b.us = (at + 30)*1000;
        while (h.state == MDR_HAPTIC_PLAYING || h.state == MDR_HAPTIC_STOPPING) {
            EXPECT(motor.count == 1 && now() < at + 300 && !b.broken);
            const uint64_t next = mdr_haptic_run(&h, now());
            if (next != MDR_HAPTIC_IDLE) b.us = next*1000;
        }
        if (i < 2) {
            // The second pulse came too late for its time.
            EXPECT(h.state == MDR_HAPTIC_READY && motor.count == 1 && h.dropped == !(i & 1));
            EXPECT(play(now(), 20) && settle() && motor.count == 2 && !b.broken);
            continue;
        }
        EXPECT(h.state == MDR_HAPTIC_FAILED && !h.count && !motor.moving() && b.slaves[AMPS].low);
        EXPECT(!play(now() + 10, 20) && mdr_haptic_run(&h, now() + 20) == MDR_HAPTIC_IDLE && !mdr_haptic_on(&h));
        EXPECT(mdr_haptic_cancel(&h, now()) == MDR_HAPTIC_IDLE);
        if (i >= 4) {
            EXPECT(!mdr_haptic_off(&h) && !mdr_haptic_on(&h) && h.state == MDR_HAPTIC_FAILED);
            repair(b);
        }
        motor.endless = false;
        EXPECT(mdr_haptic_off(&h) && bus_off(b, MOTOR) && mdr_haptic_on(&h) && settle() && motor.count == 1);
        EXPECT(play(now(), 20) && settle() && motor.count == 2 && !b.broken);
    }
    return 0;
}

static int refused() {
    EXPECT(ready() && !play(now(), 20) && mdr_haptic_run(&h, now()) == MDR_HAPTIC_IDLE && mdr_haptic_on(&h));
    EXPECT(!mdr_haptic_on(&h) && !mdr_haptic_open(&h, &s.i2c_owner[MOTOR], EXPECTED_HZ));
    const uint64_t at = now() + 10;
    EXPECT(!play(at, 0) && !play(at, 20, 0) && !play(at, 20, 128) && !play(UINT64_MAX, 20));
    EXPECT(!mdr_haptic_play(&h, nullptr) && !h.count && play(at, 20) && !play(at + 19, 20) && !play(at - 5, 20));
    for (unsigned i = 1; i < MDR_HAPTIC_PULSES; ++i) EXPECT(play(at + 50*i, 20));
    EXPECT(!play(at + 2000, 20));
    // Nobody called for too long. Only what is nearly on time plays.
    b.us = (at + 50*6 + 10)*1000;
    EXPECT(settle() && motor.count == 2 && h.dropped == 6 && !b.broken);
    EXPECT(play(now() - MDR_HAPTIC_LATE_MS - 1, 20) && settle() && motor.count == 2 && h.dropped == 7);
    EXPECT(mdr_haptic_off(&h) && mdr_haptic_off(&h));
    // A stop forgets what waited.
    EXPECT(mdr_haptic_on(&h) && play(now() + 20, 20) && mdr_haptic_off(&h) && mdr_haptic_on(&h));
    EXPECT(settle() == 1 && motor.count == 2 && !b.broken);
    static const unsigned wrong[] = {0, 99, 301, 65536 + 170};
    for (unsigned hertz : wrong) {
        h = {};
        EXPECT(!mdr_haptic_open(&h, &s.i2c_owner[MOTOR], hertz) && !mdr_haptic_on(&h));
    }
    EXPECT(!mdr_haptic_open(nullptr, &s.i2c_owner[MOTOR], 170) && !mdr_haptic_on(nullptr) && !mdr_haptic_off(nullptr));
    EXPECT(mdr_haptic_run(nullptr, 0) == MDR_HAPTIC_IDLE && mdr_haptic_cancel(nullptr, 0) == MDR_HAPTIC_IDLE);
    return 0;
}

// The chip reports trouble, or was reset behind our back.
static int trouble() {
    for (unsigned bit = 0; bit < 8; ++bit) {
        EXPECT(started());
        const bool fatal = bit == 1 || bit == 2 || bit == 5;
        motor.trouble = uint8_t(1u << bit);
        EXPECT(play(now(), 20) && settle() && !b.broken && h.events >> bit & 1 && motor.count == 1);
        EXPECT(h.state == (fatal ? MDR_HAPTIC_FAILED : MDR_HAPTIC_READY) && play(now(), 20) == !fatal);
        EXPECT(mdr_haptic_off(&h) && mdr_haptic_on(&h) && settle() == 1 && motor.count == 1);
        EXPECT(play(now(), 20) && settle() && motor.count == 2);
    }
    for (unsigned ms = 0; ms < 60; ms += 10) {
        EXPECT(started() && play(now(), 30) && play(now() + 100, 20));
        mdr_haptic_run(&h, now());
        b.us += 1000*ms;
        if (ms > 30) mdr_haptic_run(&h, now());
        motor.reset();
        EXPECT(settle() && motor.count == 1 && h.state == MDR_HAPTIC_FAILED && !b.broken);
        EXPECT(mdr_haptic_off(&h) && mdr_haptic_on(&h) && settle() == 1 && motor.count == 1);
    }
    // A revision that does not take a setting is not driven.
    static const uint8_t registers[] = {0x06, 0x08, 0x18, 0x19, 0x1c, 0x21, 0x4c, 0x4d};
    for (uint8_t reg : registers) {
        EXPECT(ready());
        deaf = reg;
        EXPECT(!mdr_haptic_on(&h) && h.state == MDR_HAPTIC_OFF && bus_off(b, MOTOR) && !motor.count && !b.broken);
        deaf = 0;
        EXPECT(mdr_haptic_on(&h));
    }
    return 0;
}

// One access is damaged, or its block is dead from then on. The motor never runs
// longer than planned, and nothing old plays after the repair.
static unsigned runs, failures;
static int damage(Fault fault, unsigned part) {
    for (unsigned at = 0;; ++at) {
        EXPECT(part ? started() : ready());
        b.fault = fault;
        b.at = at;
        const uint64_t begin = now();
        bool ok = part || mdr_haptic_on(&h);
        if (part) {
            EXPECT(play(begin, 30) && play(begin + 100, 30, 50));
            if (part == 2) {
                mdr_haptic_run(&h, now());
                b.us += 10000;
                mdr_haptic_cancel(&h, now());
            }
            EXPECT(settle());
            ok = h.state == MDR_HAPTIC_READY;
            if (part == 3) ok = mdr_haptic_off(&h);
        }
        EXPECT(!b.broken && !motor.driving());
        for (unsigned i = 0; i < motor.count; ++i) EXPECT(length(i) < 34000);
        if (!b.hit) {
            EXPECT(ok && at > 20 && motor.count == (part == 2 ? 1 : part ? 2 : 0));
            return 0;
        }
        ++runs;
        failures += !ok;
        if (!ok) EXPECT(h.state == MDR_HAPTIC_FAILED || (!part && h.state == MDR_HAPTIC_OFF));
        if (!ok) EXPECT(!h.count && !play(now(), 20));
        const unsigned before = motor.count;
        repair(b);
        if (b.lost_trigger) continue;   // the supply stays blocked, as in chip_bus.cpp
        b.hit = false;
        EXPECT(mdr_haptic_off(&h) && mdr_haptic_on(&h) && settle() == 1);
        EXPECT(motor.count == before && play(now(), 20) && settle() && motor.count == before + 1);
        EXPECT(mdr_haptic_off(&h) && bus_off(b, MOTOR) && !b.broken);
    }
}

// Zero or the line of the first failed check. The counts cover the damage.
extern "C" int mdr_power_test(unsigned counts[2]) {
    int (*const parts[])() = {on_time, nobody_calls, cancelled, unconfirmed, refused, trouble};
    for (auto part : parts) if (const int line = part()) return line;
    for (unsigned part = 0; part < 4; ++part)
        for (unsigned i = 0; i < 2; ++i) if (const int line = damage(i ? DEAD_BLOCK : BAD_ACCESS, part)) return line;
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
