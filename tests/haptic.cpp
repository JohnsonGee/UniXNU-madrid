// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Play pulses and taps on a simulated haptic driver behind the I2C bus of the
// simulated board, with its own clock, and damage every single register access once.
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

enum { EXPECTED_HZ = 130, LOG = 16, MEMORY = 0x800, MEMORY_END = 0x2000, WAVES = 7 };

// A file like the vendor's, with waves that share their samples. Theirs is not in the repository.
struct File {
    uint8_t bytes[512];
    unsigned size;
    void put(unsigned at, unsigned value) { bytes[at] = uint8_t(value >> 8); bytes[at + 1] = uint8_t(value); }
    void sum() {
        unsigned total = 0;
        for (unsigned i = 2; i < size; ++i) total += bytes[i];
        put(0, total);
    }
};
static constexpr unsigned samples(unsigned wave) { return 72 + 24*wave + wave/3; }
static File file;
static void make_file(unsigned size = sizeof(file.bytes)) {
    const unsigned first = MEMORY + 1 + 4*WAVES;
    file.size = size;
    file.put(2, MEMORY);
    file.bytes[4] = 1;
    for (unsigned i = 0; i < WAVES; ++i) {
        file.put(5 + 4*i, first + 3*i);
        file.put(7 + 4*i, first + 3*i + samples(i + 1) - 1);
    }
    for (unsigned i = 5 + 4*WAVES; i < size; ++i) file.bytes[i] = uint8_t(37*i + i/256);
    file.sum();
}

// The chip after docs/haptic-hardware.md. It counts the half waves of a pulse at
// the resonance of the motor, brakes for as many as it was told and then rests.
// Bits without an explanation may have any value and have to keep it.
struct Motor {
    struct Pulse { uint64_t from, to; uint8_t level, wave; };
    struct Setting { uint8_t reg, mask, value, before; };
    static constexpr Setting settings[] = {
        {0x19, 0xff, 24000/EXPECTED_HZ, 0x8d}, {0x18, 0x60, 0, 0xfe}, {0x1c, 0x0f, 8, 0x53}, {0x21, 0xff, 1, 8},
        {0x22, 0x1f, 15, 0xac}, {0x4a, 0xff, 0xb2, 0xbf}, {0x4b, 0xff, 0x3f, 0x32}, {0x4c, 0x77, 0x30, 0xc8},
        {0x4e, 0x07, 3, 0x84}, {0x54, 0x70, 0x50, 0xa3}, {0x55, 0xff, 0x7a, 0x11}, {0x56, 0xff, 0, 0x22},
        {0x5b, 0x70, 0x40, 0x9a}, {0x46, 0x61, 0x01, 0x6c}, {0x45, 0x24, 0, 0x83}};
    // Those of a pulse and of a tap. The mode of a tap has no brake while the phone is charged.
    static constexpr struct { Setting set; uint8_t tap; } drives[] = {
        {{0x06, 0x3f, 0x0f, 0xd1}, 0x2f}, {{0x4d, 0xf0, 0xb0, 0x24}, 0x30}, {{0x08, 0x1f, 0x0e, 0xb4}, 0x0c}};
    uint8_t registers[256], memory[MEMORY_END];
    unsigned address;      // in the memory
    unsigned stuck;        // a cell that does not take its value, or 0
    Pulse pulses[LOG];     // everything that moved the motor
    unsigned count, hertz;
    uint64_t still;        // when the brake ends
    bool endless, late;    // faults: a stop that never comes, or only after 100 ms
    bool stubborn;         // and that cannot be forced either
    bool unmeasured;       // no resonance was found
    bool charging;         // what the owner said
    unsigned rate;         // samples in a second
    static constexpr unsigned START_US = 800;   // of the converter, a guess
    uint8_t trouble;       // event of the next pulse

    unsigned word(unsigned at) const { return unsigned(memory[at]) << 8 | memory[at + 1]; }
    bool driving() const { return count && b.us < pulses[count - 1].to; }
    bool moving() const { return count && b.us < still; }
    void defaults() {
        for (uint8_t &byte : registers) byte = 0;
        static const uint8_t values[][2] = {
            {0x02, 0x10}, {0x03, 0xff}, {0x07, 0x80}, {0x0a, 0x01}, {0x1a, 0x6a}, {0x1d, 0xff}, {0x1e, 0x50}, {0x1f, 4},
            {0x20, 6}};
        for (const auto &value : values) registers[value[0]] = value[1];
        for (const Setting &one : settings) registers[one.reg] = one.before;
        for (const auto &one : drives) registers[one.set.reg] = one.set.before;
        for (unsigned i = 0; i < MEMORY_END; ++i) memory[i] = uint8_t(73*i + 5);
    }
    void brake() {
        still = pulses[count - 1].to + (registers[0x08] & 4 ? registers[0x21]*500000ull/hertz : 0);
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
        case 0x3f: return driving() || (moving() && endless) ? pulses[count - 1].wave ? 7 : 6 : moving() ? 11 : 0;
        case 0x42: {
            RULE((registers[0x45] & 4 && address < MEMORY_END) || b.hit);
            return memory[address++ % MEMORY_END];
        }
        default: return registers[reg];
        }
    }
    void store(uint8_t reg, uint8_t value) {
        const auto keeps = [&](const Setting &one) {
            return one.reg == reg && ((registers[reg] ^ value) & ~one.mask & 0xff) == 0;
        };
        bool listed = reg == 0x09 || (reg >= 0x1d && reg <= 0x20) || reg == 0x07 || reg == 0x0a || reg == 0x0b ||
                      reg == 0x12 || reg == 0x2e || (reg >= 0x40 && reg <= 0x42) || keeps({0x2d, 0x1f, 0, 0});
        for (const Setting &one : settings) listed = listed || keeps(one);
        for (const auto &one : drives) listed = listed || keeps(one.set);
        RULE(listed || b.hit);   // the engine may have missed the length of the transfer
        registers[reg] = value;
        if (reg == 0x45 && value & 0x20) {
            RULE((count && !driving()) || b.hit);   // only once a stop had no effect
            if (!stubborn) endless = false, still = b.us;
            return;
        }
        if (reg == 0x40 || reg == 0x41) address = unsigned(registers[0x40]) << 8 | registers[0x41];
        if (reg == 0x42) {
            RULE((registers[0x45] & 4 && address >= MEMORY && address < MEMORY_END) || b.hit);
            memory[address % MEMORY_END] = stuck && address == stuck ? uint8_t(~value) : value;
            ++address;
        }
        if (reg != 0x09) return RULE(!moving() || b.hit || reg == 0x45);
        if (b.hit && registers[0x45] & 4) {
            // A write to the memory that has lost its start can go to any register. Only a reset ends this pulse.
            if (value & 1 && !moving() && count < LOG) pulses[count++] = {b.us, UINT64_MAX, 0, 0}, still = UINT64_MAX;
            return;
        }
        RULE(value == 1 || value == 2);
        if (value == 2) {
            if (!driving()) return;
            pulses[count - 1].to = b.us;
            return brake();
        }
        // Neither a pulse on top of another nor one of a chip without its settings
        RULE(!moving() && count < LOG);
        for (const Setting &one : settings) RULE((registers[one.reg] & one.mask) == one.value);
        const bool tap = !(registers[0x08] & 3);
        for (const auto &one : drives) {
            const uint8_t want = !tap ? one.set.value : one.set.reg == 0x08 && charging ? 0x08 : one.tap;
            RULE((registers[one.set.reg] & one.set.mask) == want);
        }
        const unsigned gain = registers[0x07];
        if (tap) {
            const unsigned wave = registers[0x0a], base = unsigned(registers[0x2d] & 31) << 8 | registers[0x2e];
            RULE(gain && gain <= 128 && wave && wave <= WAVES && base == MEMORY);
            RULE(!registers[0x0b] && !registers[0x12]);   // once, and nothing after it
            for (unsigned i = 4; i < file.size; ++i) RULE(memory[MEMORY + i - 4] == file.bytes[i]);
            const unsigned at = base + 1 + 4*(wave - 1);
            pulses[count++] = {b.us, b.us + START_US + (word(at + 2) - word(at) + 1)*1000000ull/rate, uint8_t(gain),
                               uint8_t(wave)};
            return brake();
        }
        RULE(gain == 128);
        const unsigned first = registers[0x1f], second = registers[0x20], kick = registers[0x1d] & 127;
        const unsigned level = registers[0x1e];
        RULE(first && second && first < 255 && second < 255 && registers[0x1d] >> 7 && level && level <= 81);
        RULE(first <= 2 ? kick == level*127/81 : kick == level);
        pulses[count++] = {b.us, b.us + (first + second)*500000ull/hertz, uint8_t(level), 0};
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
static const Device device = {motor_reset, motor_load, motor_store, 0x42};
static MdrHaptic h;

static uint64_t now() { return b.us/1000; }
static bool ready(unsigned running = 0) {
    motor = {};
    motor.hertz = 134;
    motor.rate = 24000;
    motor.defaults();
    h = {};
    if (!prepare(s, running)) return false;
    b.slaves[AMPS].device = &device;
    return mdr_haptic_open(&h, &s.i2c_owner[MOTOR], EXPECTED_HZ);
}
static bool started(unsigned running = 0) { return ready(running) && mdr_haptic_on(&h); }
static bool play(uint64_t at, unsigned ms, unsigned level = 60) {
    const MdrHapticPulse pulse = {at, uint16_t(ms), uint8_t(level), 0};
    return mdr_haptic_play(&h, &pulse);
}
static bool tap(uint64_t at, unsigned wave, unsigned level = MDR_HAPTIC_TAP_FULL) {
    const MdrHapticPulse pulse = {at, 0, uint8_t(level), uint8_t(wave)};
    return mdr_haptic_play(&h, &pulse);
}
static bool tappable() { return ready() && mdr_haptic_waves(&h, file.bytes, file.size) && mdr_haptic_on(&h); }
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

// A tap plays the samples that the file has for it. Taps and pulses follow each
// other with their own settings, whether the phone is charged or not.
static int taps() {
    for (unsigned i = 0; i < 6; ++i) {
        EXPECT(tappable() && h.state == MDR_HAPTIC_READY && !motor.count && !b.broken);
        h.charging = motor.charging = i & 1;
        motor.rate = 23000 + i/2*1000;
        const uint64_t first = now() + 5;
        static const unsigned waves[] = {MDR_HAPTIC_LIGHT, MDR_HAPTIC_MEDIUM, 0, MDR_HAPTIC_HEAVY, 1, 0, WAVES};
        static const unsigned gain[] = {128, 79, 81, 31, 1, 40, 128};
        for (unsigned k = 0; k < 7; ++k)
            EXPECT(waves[k] ? tap(first + 50*k, waves[k], gain[k]) : play(first + 50*k, 20, gain[k]));
        EXPECT(settle() && motor.count == 7 && h.state == MDR_HAPTIC_READY && !h.dropped && !h.forced && !b.broken);
        for (unsigned k = 0; k < 7; ++k) {
            const Motor::Pulse &p = motor.pulses[k];
            EXPECT(near(p.from, 1000*(first + 50*k) + 1500, 1500) && p.wave == waves[k] && p.level == gain[k]);
            // None was cut short.
            if (p.wave) EXPECT(length(k) == Motor::START_US + samples(p.wave)*1000000ull/motor.rate);
        }
        // Charging starts or ends between two taps.
        h.charging = motor.charging = !motor.charging;
        EXPECT(tap(now(), 3) && settle() && motor.count == 8 && !b.broken);
        // The next start writes the memory again.
        EXPECT(mdr_haptic_off(&h) && mdr_haptic_on(&h) && tap(now(), 4) && settle() && motor.count == 9 && !b.broken);
    }
    // No tap overlaps with what follows it, and it can be cancelled in every millisecond.
    EXPECT(tappable() && tap(now(), WAVES) && !play(now() + 10, 20) && play(now() + 11, 20) && mdr_haptic_off(&h));
    for (unsigned ms = 0; ms < 25; ++ms) {
        EXPECT(tappable() && tap(now(), WAVES) && tap(now() + 50, 3));
        mdr_haptic_run(&h, now());
        b.us += 1000*ms;
        mdr_haptic_cancel(&h, now());
        EXPECT(!motor.driving() && play(now(), 20) && settle() && motor.count == 2 && !motor.pulses[1].wave);
        EXPECT(!b.broken);
    }
    return 0;
}

// Only a whole and sensible file is taken, and without one there are only pulses.
static int files() {
    const auto refused = [] { return !mdr_haptic_waves(&h, file.bytes, file.size) && !h.waves && !h.memory; };
    EXPECT(ready());
    for (unsigned size = 0; size < file.size; ++size) EXPECT(!mdr_haptic_waves(&h, file.bytes, size));
    for (unsigned i = 0; i < file.size; ++i) {
        file.bytes[i] ^= 1;
        EXPECT(refused());
        file.bytes[i] ^= 1;
    }
    const unsigned first = MEMORY + 1 + 4*WAVES, end = MEMORY + file.size - 4;
    const struct { unsigned at, value; } wrong[] = {
        {2, 0}, {2, MEMORY + 1}, {2, 0x2000}, {4, 0}, {4, 2u << 8 | file.bytes[5]},   // address and version
        {5, 0}, {5, MEMORY}, {5, MEMORY + 1}, {5, first - 1}, {5, first + 1}, {5, end + 1}, {5, 0xffff},
        {7, 0}, {7, first - 1}, {7, end}, {7, 0xffff}, {9, first - 1}, {9, 0}, {5 + 4*WAVES - 2, end}};
    for (const auto &one : wrong) {
        file.put(one.at, one.value);
        file.sum();
        EXPECT(refused());
        make_file();
    }
    file.put(5 + 4*WAVES - 2, end - 1);   // the last byte
    file.sum();
    EXPECT(mdr_haptic_waves(&h, file.bytes, file.size) && h.waves == WAVES);
    make_file();
    EXPECT(!mdr_haptic_waves(&h, nullptr, 100) && !mdr_haptic_waves(nullptr, file.bytes, file.size));
    EXPECT(mdr_haptic_on(&h) && !tap(now(), 3) && play(now(), 20) && settle() && motor.count == 1);
    EXPECT(!mdr_haptic_waves(&h, file.bytes, file.size) && mdr_haptic_off(&h));
    EXPECT(mdr_haptic_waves(&h, file.bytes, file.size) && mdr_haptic_on(&h));
    EXPECT(!tap(now(), WAVES + 1) && !tap(now(), 3, 0) && !tap(now(), 3, 129) && !tap(UINT64_MAX, 3));
    const MdrHapticPulse both = {now(), 20, 50, 3};
    EXPECT(!mdr_haptic_play(&h, &both) && !h.count && !b.broken);
    // A memory that does not keep the file is not played.
    for (unsigned at = 0; at < file.size - 4; at += 61) {
        EXPECT(ready() && mdr_haptic_waves(&h, file.bytes, file.size));
        motor.stuck = MEMORY + at;
        EXPECT(!mdr_haptic_on(&h) && h.state == MDR_HAPTIC_OFF && bus_off(b, MOTOR) && !motor.count && !b.broken);
        motor.stuck = 0;
        EXPECT(mdr_haptic_on(&h));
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
    for (unsigned i = 0; i < sizeof(Motor::settings)/sizeof(Motor::settings[0]) + 3; ++i) {
        const unsigned common = sizeof(Motor::settings)/sizeof(Motor::settings[0]);
        const Motor::Setting &setting = i < common ? Motor::settings[i] : Motor::drives[i - common].set;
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
        EXPECT(ready() && (!(part == 0 || part == 4) || mdr_haptic_waves(&h, file.bytes, file.size)));
        EXPECT(!part || mdr_haptic_on(&h));
        b.fault = fault;
        b.at = at;
        const uint64_t begin = now();
        bool ok = part || mdr_haptic_on(&h);
        if (part) {
            if (part == 4) EXPECT(tap(begin, 3) && tap(begin + 100, 6));
            else EXPECT(play(begin, 30) && play(begin + 100, 30, 50));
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
    make_file();
    int (*const parts[])() = {on_time, nobody_calls, cancelled, unconfirmed, taps, files, refused, trouble};
    for (auto part : parts) if (const int line = part()) return line;
    make_file(300);   // so that each start has fewer accesses
    for (unsigned part = 0; part < 5; ++part)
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
