// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// links/VirtualUfs.c on simulated registers of a UFS host controller. The device behind it accepts everything, because
// tests/storage_queue.cpp checks the requests themselves.
#include "links/VirtualUfs.h"

extern "C" void *memset(void *to, int value, size_t n) {
    for (size_t i = 0; i < n; ++i) static_cast<volatile unsigned char *>(to)[i] = static_cast<unsigned char>(value);
    return to;
}
extern "C" void *memcpy(void *to, const void *from, size_t n) {
    for (size_t i = 0; i < n; ++i)
        static_cast<volatile unsigned char *>(to)[i] = static_cast<const unsigned char *>(from)[i];
    return to;
}
#define EXPECT(x) do { if (!(x)) return __LINE__; } while (0)
#define RULE(x) do { if (!(x) && !s.broken) s.broken = __LINE__; } while (0)

enum : uint64_t { LIST = 0x1234560000, DATA = 0x1234564000 };
enum { EVENTS = 0x20, INTERRUPTS = 0x24, STATUS = 0x30, ENABLE = 0x34, REQUESTS = 0x50, REQUESTS_HIGH = 0x54,
       BELL = 0x58, RUN = 0x60, COMMAND = 0x90, ATTRIBUTE = 0x94, RESULT = 0x98, POLLS = 5 };
// What goes wrong with one access
enum Damage { NONE, LOST, ALL_ONES, FATAL_ERROR, UNPLUGGED, DAMAGES };

struct Model {
    int broken;
    unsigned accesses, at, requests;
    Damage damage;
    bool gone, linked, stuck;
    uint32_t events, enable, run, bell, attribute, result, slow;
    uint64_t list;
};
static Model s;
static uint8_t list[MDR_STORAGE_PAGE], data[MDR_STORAGE_PAGE];
static MdrVirtualUfs ufs;

static void answer(unsigned tag) {
    uint8_t *slot = list + 32 * tag;
    const uint8_t *cmd = list + (slot[16] | slot[17] << 8);
    uint8_t *reply = list + (slot[16] | slot[17] << 8) + 4 * slot[26];
    RULE(s.list == LIST && (cmd - list) + LIST == (slot[16] | uint64_t(slot[17]) << 8 | uint64_t(slot[18]) << 16 |
                                                   uint64_t(slot[19]) << 24 | uint64_t(slot[20]) << 32));
    reply[0] = uint8_t(cmd[0] | 0x20);
    reply[2] = cmd[2];
    reply[3] = cmd[3];
    if (cmd[0] == 0x16) for (unsigned i = 12; i < 14; ++i) reply[i] = cmd[i];
    slot[8] = 0;
    ++s.requests;
}

// True if this access does not reach the controller.
static bool damaged(Damage kind) {
    return s.damage == kind && s.accesses == s.at;
}

static uint32_t read32(void *context, uint32_t at) {
    RULE(context == &s);
    ++s.accesses;
    if (damaged(UNPLUGGED)) s.gone = true;
    if (damaged(FATAL_ERROR)) s.events |= 0x10000;
    if (s.gone || damaged(ALL_ONES)) return UINT32_MAX;
    switch (at) {
    case EVENTS: return s.events;
    case STATUS: return s.enable ? 8u | (s.linked ? 3u : 0u) : 0u;
    case ENABLE: return s.enable || s.stuck;
    case REQUESTS: return uint32_t(s.list);
    case REQUESTS_HIGH: return uint32_t(s.list >> 32);
    case RUN: return s.run;
    case RESULT: return s.result;
    case BELL:
        if (s.slow) --s.slow;
        else if (s.bell) { answer(unsigned(__builtin_ctz(s.bell))); s.bell = 0; s.events |= 1; }
        return s.bell;
    default: RULE(!"a register that the driver need not read"); return 0;
    }
}

static void write32(void *context, uint32_t at, uint32_t value) {
    RULE(context == &s);
    ++s.accesses;
    if (damaged(UNPLUGGED)) s.gone = true;
    if (s.gone || damaged(LOST)) return;
    if (at != ENABLE) RULE(s.enable || (at == RUN && !value));
    switch (at) {
    case ENABLE:
        if (!value) { s.linked = false; s.run = s.bell = 0; }
        s.enable = value;
        return;
    case EVENTS: s.events &= ~value; return;
    case INTERRUPTS: RULE(!value); return;
    case ATTRIBUTE: s.attribute = value; return;
    case RESULT: s.result = value; return;
    case COMMAND:
        RULE(value == 0x16 && !s.linked && !s.attribute);
        s.linked = true;
        s.events |= 1 << 10;
        return;
    case REQUESTS: RULE(s.linked && !s.run); s.list = (s.list >> 32 << 32) | value; return;
    case REQUESTS_HIGH: RULE(s.linked && !s.run); s.list = uint64_t(value) << 32 | uint32_t(s.list); return;
    case RUN: s.run = value; return;
    case BELL: RULE(s.run && !s.bell && value && !(value & (value - 1))); s.bell = value; return;
    default: RULE(!"a register that the driver must not write");
    }
}

static void pause(void *context) { RULE(context == &s); }
static void sleep_ms(void *context, uint32_t ms) { RULE(context == &ufs && ms); }
static const ArtIo io{&s, read32, write32, pause, POLLS};
static const MdrVirtualUfsPages pages{list, data, LIST, DATA};

static void prepare() {
    s = {};
    ufs = {};
}
static bool on() { return mdr_virtual_ufs_on(&ufs, &io, &pages, sleep_ms, &ufs); }
static bool off() { return mdr_virtual_ufs_off(&ufs); }
static bool idle() { return !s.enable && !s.run && !s.bell; }

static int healthy() {
    prepare();
    EXPECT(on() && s.linked && s.run && s.requests > 2 && ufs.queue.generation == 1);
    // It is on already, and a second start must not disturb it.
    EXPECT(!on() && ufs.queue.generation == 1 && s.run);
    MdrStorageUnit unit = {};
    const unsigned before = s.requests;
    mdr_queue_unit(&ufs.queue, 0, &unit);
    EXPECT(s.requests > before && off() && idle());
    EXPECT(!mdr_queue_unit(&ufs.queue, 0, &unit) && off() && !s.broken);
    // Each start has a number of its own, so an older unit cannot be read.
    EXPECT(on() && ufs.queue.generation == 2 && off() && idle() && !s.broken);
    return 0;
}

static int closed() {
    for (unsigned i = 0; i < 7; ++i) {
        prepare();
        ArtIo registers = io;
        MdrVirtualUfsPages memory = pages;
        if (i == 1) memory.descriptors = nullptr;
        if (i == 2) memory.data = nullptr;
        if (i == 3) memory.descriptors_physical += 4096;
        if (i == 4) memory.data_physical += 1;
        if (i == 5) registers.polls = 0;
        EXPECT(!mdr_virtual_ufs_on(&ufs, &registers, i ? &memory : nullptr, i == 6 ? nullptr : sleep_ms, &ufs));
        EXPECT(!s.accesses && off() && !s.accesses);
    }
    return mdr_virtual_ufs_on(nullptr, &io, &pages, sleep_ms, &ufs) || off() == false || mdr_virtual_ufs_off(nullptr)
               ? __LINE__ : 0;
}

// A request that takes too long ends all further ones, because its answer may still come.
static int hanging() {
    prepare();
    EXPECT(on());
    s.slow = ~0u;
    MdrStorageUnit unit = {};
    EXPECT(!mdr_queue_unit(&ufs.queue, 0, &unit) && !ufs.queue.generation && s.bell);
    const unsigned accesses = s.accesses;
    EXPECT(!mdr_queue_unit(&ufs.queue, 0, &unit) && s.accesses == accesses);
    s.stuck = true;
    EXPECT(!off());
    s.stuck = false;
    EXPECT(off() && idle());
    s.slow = 0;
    EXPECT(on() && off() && !s.broken);
    return 0;
}

static unsigned runs, failures;
// Damage every access of a start once. Afterwards the controller runs or is off, and another start works.
static int sweep() {
    for (unsigned damage = LOST; damage < DAMAGES; ++damage)
        for (unsigned at = 1;; ++at) {
            prepare();
            s.damage = Damage(damage);
            s.at = at;
            const bool started = on();
            if (s.accesses < at) break;
            ++runs;
            failures += !started;
            EXPECT(!s.broken && started == (ufs.queue.generation != 0) && (started ? s.run && s.linked : true));
            s.damage = NONE;
            s.gone = false;
            s.events = 0;
            EXPECT(off() && idle() && on() && off() && idle() && !s.broken);
        }
    return 0;
}

// Zero or the line of the first failed check. The counts cover the sweep.
extern "C" int mdr_power_test(unsigned counts[2]) {
    int (*const parts[])() = {healthy, closed, hanging, sweep};
    for (auto part : parts)
        if (const int line = part()) return line;
    counts[0] = runs;
    counts[1] = failures;
    return 0;
}

#ifndef _WIN32
#include <stdio.h>
int main() {
    unsigned counts[2] = {};
    const int line = mdr_power_test(counts);
    printf("%d %d %u %u\n", line, s.broken, counts[0], counts[1]);
    return line != 0;
}
#endif
