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

enum { EXPECTED_HZ = 130, LOG = 16 };

// The chip after docs/haptic-hardware.md. It counts the half waves of a pulse at
// the resonance of the motor, brakes for as many as it was told and then rests.
// Bits without an explanation may have any value and have to keep it.
struct Motor {
    struct Pulse { uint64_t from, to; uint8_t level; };
    struct Setting { uint8_t reg, mask, value, before; };
    static constexpr Setting settings[] = {
        {0x19, 0xff, 24000/EXPECTED_HZ, 0x8d}, {0x06, 0x3f, 0x0f, 0xd1}, {0x08, 0x0f, 0x0e, 0xb4},
        {0x18, 0x60, 0, 0xfe}, {0x1c, 0x0f, 8, 0x53}, {0x21, 0xff, 1, 8}, {0x22, 0x1f, 15, 0xac},
        {0x4a, 0xff, 0xb2, 0xbf}, {0x4b, 0xff, 0x3f, 0x32}, {0x4c, 0x77, 0x30, 0xc8}, {0x4d, 0xf0, 0xb0, 0x24},
        {0x4e, 0x07, 3, 0x84}, {0x5b, 0x70, 0x40, 0x9a}, {0x45, 0x20, 0, 0x83}};
    uint8_t registers[256];
    Pulse pulses[LOG];     // everything that moved the motor
    unsigned count, hertz;
    uint64_t still;        // when the brake ends
    bool endless, late;    // faults: a stop that never comes, or only after 100 ms
    bool stubborn;         // and that cannot be forced either
    bool unmeasured;       // no resonance was found
    uint8_t trouble;       // event of the next pulse

    bool driving() const { return count && b.us < pulses[count - 1].to; }
    bool moving() const { return count && b.us < still; }
    void defaults() {
        for (uint8_t &byte : registers) byte = 0;
        static const uint8_t values[][2] = {
            {0x02, 0x10}, {0x03, 0xff}, {0x07, 0x80}, {0x0a, 0x01}, {0x1a, 0x6a}, {0x1d, 0xff}, {0x1e, 0x50}, {0x1f, 4},
            {0x20, 6}};
        for (const auto &value : values) registers[value[0]] = value[1];
        for (const Setting &one : settings) registers[one.reg] = one.before;
    }
    void brake() {
        still = pulses[count - 1].to + registers[0x21]*500000ull/hertz;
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
        case 0x85: return count && !unmeasured;
        case 0x27: return uint8_t((count ? 384000/hertz : 0) >> 8);
        case 0x28: return uint8_t(count ? 384000/hertz : 0);
        case 0x3f: return driving() || (moving() && endless) ? 6 : moving() ? 11 : 0;
        default: return registers[reg];
        }
    }
    void store(uint8_t reg, uint8_t value) {
        bool listed = reg == 0x09 || (reg >= 0x1d && reg <= 0x20);
        for (const Setting &one : settings)
            listed = listed || (one.reg == reg && ((registers[reg] ^ value) & ~one.mask & 0xff) == 0);
        RULE(listed || b.hit);   // the engine may have missed the length of the transfer
        registers[reg] = value;
        if (reg == 0x45 && value & 0x20) {
            RULE(count && !driving());   // only once a stop had no effect
            if (!stubborn) endless = false, still = b.us;
            return;
        }
        if (reg != 0x09) return RULE(!moving() || b.hit || reg == 0x45);
        RULE(value == 1 || value == 2);
        if (value == 2) {
            if (!driving()) return;
            pulses[count - 1].to = b.us;
            return brake();
        }
        // Neither a pulse on top of another nor one of a chip without its settings
        RULE(!moving() && count < LOG);
        for (const Setting &one : settings) RULE((registers[one.reg] & one.mask) == one.value);
        const unsigned first = registers[0x1f], second = registers[0x20], kick = registers[0x1d] & 127;
        const unsigned level = registers[0x1e];
        RULE(first && second && first < 255 && second < 255 && registers[0x1d] >> 7 && level && level <= 81);
        RULE(first <= 2 ? kick == level*127/81 : kick == level);
        pulses[count++] = {b.us, b.us + (first + second)*500000ull/hertz, uint8_t(level)};
        brake();
    }
};
static Motor motor;
static const Motor::Setting *deaf;   // takes another value than the one written
static void motor_reset() { motor.reset(); }
static uint8_t motor_load(uint8_t reg) { return motor.load(reg); }
static void motor_store(uint8_t reg, uint8_t value) {
    motor.store(reg, deaf && deaf->reg == reg ? uint8_t(value ^ deaf->mask) : value);
}
static const Device device = {motor_reset, motor_load, motor_store};
static MdrHaptic h;

static uint64_t now() { return b.us/1000; }
static bool ready(unsigned running = 0) {
    motor = {};
    motor.hertz = 134;
    motor.defaults();
    h = {};
    if (!prepare(s, running)) return false;
    b.slaves[AMPS].device = &device;
    return mdr_haptic_open(&h, &s.i2c_owner[MOTOR], EXPECTED_HZ);
}
static bool started(unsigned running = 0) { return ready(running) && mdr_haptic_on(&h); }
static bool play(uint64_t at, unsigned ms, unsigned level = 60) {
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
    for (unsigned hertz = 117; hertz <= 143; hertz += 13)
        for (unsigned running = 0; running <= MOTOR_RUNS; running += MOTOR_RUNS) {
            EXPECT(started(running) && h.state == MDR_HAPTIC_READY && !motor.count && !b.broken);
            motor.hertz = hertz;
            const uint64_t first = now() + 5;
            static const unsigned at[] = {0, 100, 400, 2000}, ms[] = {20, 200, 1500, 1}, level[] = {81, 40, 1, 60};
            for (unsigned i = 0; i < 4; ++i) EXPECT(play(first + at[i], ms[i], level[i]));
            EXPECT(mdr_haptic_run(&h, now()) == first && !motor.count);
            EXPECT(settle() && motor.count == 4 && h.state == MDR_HAPTIC_READY && !h.dropped && !b.broken);
            for (unsigned i = 0; i < 4; ++i) {
                // A motor below the expected resonance is stopped on time, and one above it ends its waves
                // earlier. One wave is the shortest pulse.
                const uint64_t want = ms[i] == 1 ? 7700 : 1000ull*ms[i], drift = hertz > EXPECTED_HZ ? want/8 : 0;
                EXPECT(near(motor.pulses[i].from, 1000*(first + at[i]), 1000) && motor.pulses[i].level == level[i]);
                EXPECT(length(i) + drift + 4500 >= want && length(i) <= want + 4500);
            }
            EXPECT(near(h.hertz, hertz, 1) && h.events == 0x01 && !h.forced && !motor.moving());
            EXPECT(mdr_haptic_run(&h, now() + 100000) == MDR_HAPTIC_IDLE && motor.count == 4);
            EXPECT(mdr_haptic_off(&h) && bus_off(b, MOTOR) && !b.broken);
        }
    return 0;
}

// Without any further call the chip ends the longest pulse itself.
static int nobody_calls() {
    EXPECT(started() && play(now(), 1950) && !play(now() + 3000, 1960) && !play(now() + 3000, 65535));
    EXPECT(mdr_haptic_run(&h, now()) > now() + 1940 && motor.count == 1);
    b.us += 2100000;
    EXPECT(!motor.moving() && length(0) < 1960000);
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

// The chip confirms the stop late, only when it is forced, or never.
static int unconfirmed() {
    for (unsigned i = 0; i < 8; ++i) {
        EXPECT(started());
        motor.late = i < 2;
        motor.endless = i >= 2;
        motor.stubborn = i >= 4;
        const uint64_t at = now(), end = at + 31;   // eight half waves
        EXPECT(play(at, 30) && play(at + 60, 20, 50) && mdr_haptic_run(&h, now()) == end);
        if (i & 1) mdr_haptic_cancel(&h, now());
        if (i >= 6) b.silent_vote = b.votes + 1;   // and the supply does not confirm its end
        b.us = end*1000;
        while (h.state == MDR_HAPTIC_PLAYING || h.state == MDR_HAPTIC_STOPPING) {
            EXPECT(motor.count == 1 && now() < at + 300 && !b.broken);
            const uint64_t next = mdr_haptic_run(&h, now());
            if (next != MDR_HAPTIC_IDLE) b.us = next*1000;
        }
        EXPECT(h.forced == (i >= 2));
        if (i < 4) {
            // The second pulse came too late for its time.
            EXPECT(h.state == MDR_HAPTIC_READY && motor.count == 1 && h.dropped == !(i & 1));
            EXPECT(play(now(), 20) && settle() && motor.count == 2 && !h.forced && !b.broken);
            continue;
        }
        EXPECT(h.state == MDR_HAPTIC_FAILED && !h.count && !motor.moving() && b.slaves[AMPS].low);
        EXPECT(!play(now() + 10, 20) && mdr_haptic_run(&h, now() + 20) == MDR_HAPTIC_IDLE && !mdr_haptic_on(&h));
        EXPECT(mdr_haptic_cancel(&h, now()) == MDR_HAPTIC_IDLE);
        if (i >= 6) {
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
    EXPECT(!play(at, 0) && !play(at, 20, 0) && !play(at, 20, 82) && !play(UINT64_MAX, 20));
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
    static const unsigned wrong[] = {0, 116, 144, 170, 65536 + 130};
    for (unsigned hertz : wrong) {
        h = {};
        EXPECT(!mdr_haptic_open(&h, &s.i2c_owner[MOTOR], hertz) && !mdr_haptic_on(&h));
    }
    EXPECT(!mdr_haptic_open(nullptr, &s.i2c_owner[MOTOR], EXPECTED_HZ) && !mdr_haptic_on(nullptr));
    EXPECT(!mdr_haptic_off(nullptr));
    EXPECT(mdr_haptic_run(nullptr, 0) == MDR_HAPTIC_IDLE && mdr_haptic_cancel(nullptr, 0) == MDR_HAPTIC_IDLE);
    return 0;
}

// The chip reports trouble, or was reset behind our back.
static int trouble() {
    for (unsigned bit = 0; bit < 8; ++bit) {
        EXPECT(started());
        const bool fatal = bit == 1 || bit == 2 || bit >= 5;
        motor.trouble = uint8_t(1u << bit);
        motor.unmeasured = bit == 0;
        EXPECT(play(now(), 20) && settle() && !b.broken && h.events >> bit & 1 && motor.count == 1);
        EXPECT(near(h.hertz, bit ? motor.hertz : 0, bit ? 1 : 0));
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
    for (const Motor::Setting &setting : Motor::settings) {
        if (setting.reg == 0x45) continue;
        EXPECT(ready());
        deaf = &setting;
        EXPECT(!mdr_haptic_on(&h) && h.state == MDR_HAPTIC_OFF && bus_off(b, MOTOR) && !motor.count && !b.broken);
        deaf = nullptr;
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
