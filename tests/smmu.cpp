// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// The owner of the apps SMMU with all its clients on a simulated SMMU
#include "power/SmmuOwner.h"
#include "SmmuModel.h"
#include "SmmuStreams.inc"   // written by test_smmu.py from the device tree

using namespace smmu;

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

enum : uint64_t { TABLES = 0x8a0000000, PANEL = 0x890000000, REAR = 0x891000000, TOUCHED = 0x880000000,
                  BLOCK = 0x888000000, RING = 0x889000000, FRAME = 0x88a000000 };
enum { POOL = 16 };   // pages for the tables of one client
enum Fault { NONE, BAD_ACCESS, DEAD };

struct Setup {
    Model model;
    Fault fault;
    unsigned at, accesses;
    bool reports, hit, dead;
    MdrSmmu owner;
    alignas(4096) uint64_t cached[MDR_SMMU_CLIENTS][POOL*512];   // as the CPU sees the tables
    uint64_t memory[MDR_SMMU_CLIENTS][POOL*512];                 // and the SMMU
};
// Too large for the stack of the freestanding Windows build
static Setup s, fresh;
static Model before;

static bool word(void *, uint64_t physical, uint64_t *value) {
    if (physical < TABLES || physical >= TABLES + sizeof(s.memory)) return false;
    *value = (&s.memory[0][0])[(physical - TABLES) / 8];
    return true;
}
static int access(size_t at, uint64_t *out, const uint64_t *in, unsigned bytes) {
    if (s.dead || (s.fault && s.accesses++ == s.at)) {
        s.hit = true;
        s.dead |= s.fault == DEAD;
        s.model.lost_flush |= in && at >= 0x80000 && at % 0x1000 == 0x610;
        if (out) *out = UINT64_MAX;
        return s.reports;
    }
    smmu::access(s.model, at, out, in, bytes);
    return 0;
}
static int read32(void *, size_t at, uint32_t *out) {
    uint64_t value = 0;
    const int error = access(at, &value, nullptr, 4);
    *out = uint32_t(value);
    return error;
}
static int read64(void *, size_t at, uint64_t *out) { return access(at, out, nullptr, 8); }
static int write32(void *, size_t at, uint32_t value) {
    const uint64_t wide = value;
    return access(at, nullptr, &wide, 4);
}
static int write64(void *, size_t at, uint64_t value) { return access(at, nullptr, &value, 8); }
static int barrier(void *) { return 0; }
static const ArmSmmu4KIo io = {nullptr, 0x100000, read32, read64, write32, write64, barrier};

static void clean(void *, void *data, size_t bytes) {
    const size_t at = size_t(static_cast<uint64_t *>(data) - &s.cached[0][0]);
    for (size_t i = at; i < at + bytes/8; ++i) (&s.memory[0][0])[i] = (&s.cached[0][0])[i];
}

// Both panels, the buffers of the touch engines, and the queue and data of storage
static const ArmSmmu4KRange panels[] = {{0x20000, PANEL, 0xc20000, ArmSmmu4KRead, 0, 2},
                                        {0x10000000, REAR, 0x240000, ArmSmmu4KRead, 0, 2}},
    buffers[] = {{0x40000000, TOUCHED, 4096, ArmSmmu4KRead, 0, 2},
                 {0x40001000, TOUCHED + 4096, 4096, ArmSmmu4KRead | ArmSmmu4KWrite, 0, 2}},
    blocks[] = {{0x1000, BLOCK, 32768, ArmSmmu4KRead | ArmSmmu4KWrite, 0, 2}},
    rings[] = {{0x88000000, RING, 0x200000, ArmSmmu4KRead | ArmSmmu4KWrite, 0, 2}},
    frames[] = {{0x100000, FRAME, 0x120000, ArmSmmu4KRead | ArmSmmu4KWrite, 0, 2}},
    // Two banks of DRAM, of which the second ends at the last address
    dram[] = {{0x80000000, 0x80000000, 0x80000000, ArmSmmu4KRead | ArmSmmu4KWrite, 1, 3},
              {0x880000000, 0x880000000, 0x780000000, ArmSmmu4KRead | ArmSmmu4KWrite, 1, 3}};
static MdrSmmuPages pages(unsigned client) {
    const ArmSmmu4KRange *const ranges[] = {blocks, panels, buffers, rings, frames, dram};
    static const size_t counts[] = {1, 2, 2, 1, 1, 2};
    return {ranges[client], counts[client], s.cached[client], TABLES + client * sizeof(s.memory[0]), POOL, clean,
            nullptr};
}
static bool map(unsigned client) {
    const MdrSmmuPages p = pages(client);
    return client == MDR_SMMU_USB ? mdr_smmu_map_memory(&s.owner, &p) : mdr_smmu_map(&s.owner, client, &p);
}
static bool keep(unsigned client, uint64_t wanted = 0) {
    uint64_t tables = 1;
    return mdr_smmu_keep(&s.owner, client, &tables) && tables == wanted;
}
static bool check(unsigned client) { return mdr_smmu_check(&s.owner, client); }
static unsigned state(unsigned client) { return s.owner.routes[client].state; }

static void start(uint32_t display = BYPASS) {
    s.fault = NONE;
    s.at = s.accesses = 0;
    s.reports = s.hit = s.dead = false;
    s.owner = {};
    reset(s.model, display);
    s.model.word = word;
    for (auto &pool : s.memory) for (uint64_t &entry : pool) entry = UINT64_MAX;
    before = s.model;
}
// Remove what the firmware left for one client
static void drop(uint16_t stream) { s.model.match[matching(s.model, stream)] = 0; before = s.model; }
static bool open() { return mdr_smmu_open(&s.owner, &io); }
static bool clean_model() { return !s.model.broken && untouched(s.model, before); }

// Every client reaches exactly its own pages. A probe does not count as a fault.
static uint64_t reach(uint16_t stream, uint64_t address, bool write) {
    static Model saved;
    saved = s.model;
    const uint64_t physical = translate(s.model, stream, address, write);
    const int broken = s.model.broken;
    s.model = saved;
    s.model.broken = broken;
    return physical;
}
static bool everything(bool routed) {
    // The ends of both banks and of the gap between them
    const uint64_t inside[] = {0x80000000, 0xb2345678, 0xffffffff, 0x880000000, 0xa98765432, 0xfffffffff},
                   outside[] = {0, 0x7fffffff, 0x100000000, 0x87fffffff, 0x1000000000, 0x1080000000};
    for (uint64_t at : inside)
        for (unsigned write = 0; write < 2; ++write) if (reach(USB, at, write) != (routed ? at : 0)) return false;
    for (uint64_t at : outside) if (reach(USB, at, false)) return false;
    return clean_model();
}
static bool isolated(unsigned client, bool routed) {
    if (client == MDR_SMMU_USB) return everything(routed);
    const MdrSmmuPages p = pages(client);
    const uint16_t streams[][2] = {{UFS, UFS}, {DISPLAY, DISPLAY_2}, {TOUCH, TOUCH}, {PCIE, PCIE_2}, {CAMERA, CAMERA}};
    for (uint16_t stream : streams[client]) {
        for (size_t i = 0; i < p.count; ++i) {
            const ArmSmmu4KRange &r = p.ranges[i];
            const uint64_t offsets[] = {0, r.bytes/2 + 8, r.bytes - 1};
            for (uint64_t at : offsets) {
                const uint64_t there = routed ? r.physical + at : 0;
                if (reach(stream, r.iova + at, false) != there) return false;
                if (reach(stream, r.iova + at, true) != (r.permissions & ArmSmmu4KWrite ? there : 0)) return false;
            }
            if (reach(stream, r.iova - 1, false) || reach(stream, r.iova + r.bytes, false) ||
                reach(stream, r.physical, false) || reach(stream, r.iova + (UINT64_C(1) << 32), false)) {
                // The two touch buffers touch each other.
                if (client != MDR_SMMU_TOUCH || !routed) return false;
            }
        }
        if (reach(stream, 0, false) || reach(stream, 0xffffffff, false) || reach(stream, TABLES, false)) return false;
    }
    return clean_model();
}
static bool passes(uint16_t stream) {
    return reach(stream, 0x8c0000000, true) == 0x8c0000000 && reach(stream, 4096, false) == 4096;
}

// The state of an SM8975 device: storage keeps its route, the others get theirs.
static int sharing() {
    static_assert(UFS == UFS_STREAM && !UFS_MASK && DISPLAY == DISPLAY_STREAM &&
                  (DISPLAY | DISPLAY_MASK) == DISPLAY_2 &&
                  PCIE == PCIE_STREAM && (PCIE | PCIE_MASK) == PCIE_2 && CAMERA == CAMERA_STREAM && !CAMERA_MASK &&
                  USB == USB_STREAM && !USB_MASK,
                  "device tree");
    start();
    EXPECT(open() && !s.model.writes && keep(MDR_SMMU_UFS) && !s.model.writes && passes(UFS));
    EXPECT(keep(MDR_SMMU_DISPLAY) && !s.model.writes && passes(DISPLAY) && passes(DISPLAY_2));
    EXPECT(!reach(TOUCH, 0x40000000, false) && map(MDR_SMMU_TOUCH) && isolated(MDR_SMMU_TOUCH, true));
    EXPECT(map(MDR_SMMU_PCIE) && map(MDR_SMMU_CAMERA) && !everything(true) && map(MDR_SMMU_USB));
    // Banks 0 and 2 are in use and the ASID of bank 1 is 3.
    EXPECT(s.owner.routes[MDR_SMMU_TOUCH].streams.bank == 4 && asid(s.model.banks[4]) == 4);
    EXPECT(s.model.match[1] == (VALID | TOUCH) && s.model.route[1] == 4 && passes(UFS) && passes(DISPLAY));
    for (unsigned i = 0; i < MDR_SMMU_CLIENTS; ++i) EXPECT(check(i) && !map(i) && !keep(i) && check(i));
    EXPECT(!reach(0x3a3, 4096, false) && !reach(0x401, 4096, false));
    EXPECT(s.model.control == 0x200406 && clean_model());

    // The firmware left nothing for storage and the display.
    start();
    drop(UFS);
    drop(DISPLAY);
    EXPECT(open() && !keep(MDR_SMMU_UFS) && !keep(MDR_SMMU_DISPLAY));
    for (unsigned i = 0; i < MDR_SMMU_CLIENTS; ++i) EXPECT(!check(i) && map(i));
    for (unsigned i = 0; i < MDR_SMMU_CLIENTS; ++i) EXPECT(isolated(i, true) && check(i));
    EXPECT(s.model.route[matching(s.model, DISPLAY)] == s.model.route[matching(s.model, DISPLAY_2)]);
    EXPECT(s.owner.routes[MDR_SMMU_UFS].streams.bank == 2 && s.owner.routes[MDR_SMMU_DISPLAY].streams.bank == 4 &&
           s.owner.routes[MDR_SMMU_TOUCH].streams.bank == 5 && s.owner.routes[MDR_SMMU_PCIE].streams.bank == 6 &&
           s.owner.routes[MDR_SMMU_CAMERA].streams.bank == 7 && s.owner.routes[MDR_SMMU_USB].streams.bank == 8);
    return 0;
}

// Streams without a route may pass until the owner changes that.
static int policy() {
    static const uint32_t controls[] = {0x200000, 0x200002, 0x200004, 0x200402, 0x200404, 0x200400, 6};
    for (uint32_t control : controls) {
        start();
        s.model.control = control;
        EXPECT(open() && s.model.control == (control | 0x406) && passes(UFS) && !reach(TOUCH, 4096, false));
        EXPECT(s.model.writes == 1 && map(MDR_SMMU_TOUCH) && isolated(MDR_SMMU_TOUCH, true));
        // It would cut off a client that depends on it.
        for (unsigned i = 0; i < 9; ++i) {
            start();
            s.model.control = control;
            const uint16_t stream = i & 1 ? DISPLAY : UFS;
            const int slot = matching(s.model, stream);
            if (i < 2) s.model.match[slot] = 0;
            else if (i < 4) s.model.route[slot] = FAULTING;
            else if (i < 6) s.model.match[9] = VALID | stream;
            else {   // one stream of the display, or both in two registers
                const int both = matching(s.model, DISPLAY);
                s.model.match[both] = VALID | (i == 6 ? DISPLAY : DISPLAY_2);
                if (i == 8) { s.model.match[9] = VALID | DISPLAY; s.model.route[9] = BYPASS; }
            }
            before = s.model;
            const bool harmless = control & 1u << 10 || i == 8;
            EXPECT(open() == harmless && s.model.control == (harmless ? control | 0x406 : control));
            EXPECT(!!s.model.writes == harmless && !s.model.broken);
            if (!harmless && i > 5) EXPECT(passes(DISPLAY) && passes(DISPLAY_2));
        }
        start();
        s.model.control = control;
        s.model.kept_control = true;
        EXPECT(!open() && s.model.control == control && !map(MDR_SMMU_TOUCH) && !keep(MDR_SMMU_UFS) &&
               !check(MDR_SMMU_UFS) && clean_model());
        s.model.kept_control = false;
        EXPECT(open() && keep(MDR_SMMU_UFS));
    }
    return 0;
}

static int refused_open() {
    for (unsigned i = 0; i < 17; ++i) {
        start();
        ArmSmmu4KIo changed = io;
        if (i == 0) s.model.id0 &= ~(1u << 27);
        if (i == 1) s.model.id0 |= 1u << 8;
        if (i == 2) s.model.id0 &= ~255u;
        if (i == 3) s.model.id0 = UINT32_MAX;
        if (i == 4) s.model.id1 |= 1u << 31;
        if (i == 5) s.model.id1 &= ~255u;
        if (i == 6) s.model.id1 |= 129;
        if (i == 7) s.model.id1 |= BANKS << 16;
        if (i == 8) s.model.control |= 1;
        if (i == 9) s.model.control |= 8;
        if (i == 10) changed.register_bytes = 0x80000;
        if (i == 11) changed.read32 = nullptr;
        if (i == 12) changed.read64 = nullptr;
        if (i == 13) changed.write32 = nullptr;
        if (i == 14) changed.write64 = nullptr;
        if (i == 15) changed.barrier = nullptr;
        EXPECT(mdr_smmu_open(&s.owner, &changed) == (i == 16) && !s.model.writes);
        uint64_t tables;
        MdrSmmuFault fault;
        if (i < 16) EXPECT(!mdr_smmu_keep(&s.owner, 0, &tables) && !map(MDR_SMMU_TOUCH) && !check(0) &&
                           !mdr_smmu_take_fault(&s.owner, &fault));
    }
    EXPECT(!open() && !mdr_smmu_open(nullptr, &io));
    start();
    EXPECT(!mdr_smmu_open(&s.owner, nullptr) && open());
    uint64_t tables;
    MdrSmmuFault fault;
    const MdrSmmuPages p = pages(MDR_SMMU_TOUCH);
    EXPECT(!mdr_smmu_keep(nullptr, 0, &tables) && !mdr_smmu_keep(&s.owner, 0, nullptr) &&
           !mdr_smmu_keep(&s.owner, MDR_SMMU_CLIENTS, &tables) && !mdr_smmu_map(nullptr, 2, &p) &&
           !mdr_smmu_map(&s.owner, MDR_SMMU_CLIENTS, &p) && !mdr_smmu_map(&s.owner, 2, nullptr) &&
           !mdr_smmu_check(nullptr, 0) && !check(MDR_SMMU_CLIENTS) && !check(0) &&
           !mdr_smmu_take_fault(nullptr, &fault) && !mdr_smmu_take_fault(&s.owner, nullptr));
    return !clean_model();
}

// The radio chip needs both streams of its port.
static int halves() {
    for (unsigned i = 0; i < 4; ++i) {
        start();
        if (i != 1) s.model.match[20] = VALID | PCIE;
        if (i == 1 || i == 2) s.model.match[21] = VALID | PCIE_2;
        if (i == 3) s.model.match[20] |= 1u << 16;
        s.model.route[20] = s.model.route[21] = BYPASS;
        before = s.model;
        EXPECT(open() && keep(MDR_SMMU_PCIE) == (i > 1) && check(MDR_SMMU_PCIE) == (i > 1));
        EXPECT(!map(MDR_SMMU_PCIE) && !s.model.broken && untouched(s.model, before));
        if (i < 2) continue;
        // It ends with either of them.
        s.model.match[20] = i == 2 ? 0 : VALID | PCIE;
        EXPECT(!check(MDR_SMMU_PCIE));
    }
    return 0;
}

// What the firmware may have left, and what of it can be used
static int kept() {
    for (unsigned i = 0; i < 23; ++i) {
        start();
        Model &m = s.model;
        Bank &bank = m.banks[2];
        uint64_t tables = 0;
        unsigned client = MDR_SMMU_UFS;
        if (i >= 15) client = MDR_SMMU_DISPLAY;
        // Usable
        if (i == 0) m.route[2] = BYPASS;
        if (i == 1) { control(bank) |= 1; bank.roots[0] = 7ull << 48 | 0xa1234000; tables = 0xa1234000; }
        if (i == 2) m.route[2] |= 3u << 8 | 1u << 24;
        if (i == 3) m.match[2] = VALID | 7u << 16 | 0x65;
        // Not usable
        if (i == 4) m.route[2] = FAULTING;
        if (i == 5) m.route[2] = 3u << 16;
        if (i == 6) m.route[2] = BANKS;
        if (i == 7) bank.type = 0;
        if (i == 8) bank.type = 3u << 16;
        if (i == 9) { control(bank) |= 1; bank.width = 0; bank.roots[0] = 0xa1234000; }
        if (i == 10) { control(bank) |= 1; bank.roots[0] = 7ull << 48; }
        if (i == 11) m.match[9] = VALID | UFS;
        if (i == 12) { m.match[9] = VALID | 1u << 16 | UFS; m.route[9] = 2; }
        if (i == 13) m.match[2] = 0;
        if (i == 14) m.match[2] = UFS;
        // Two registers for the display, of which case 16 lacks one and case 17 has two routes
        if (i >= 16) m.match[0] = VALID | DISPLAY;
        if (i >= 17) { m.match[9] = VALID | DISPLAY_2; m.route[9] = i == 17 ? 2 : BYPASS; }
        if (i == 18) m.match[9] |= 2u << 16;
        if (i == 19) { m.match[11] = VALID | DISPLAY_2; m.route[11] = BYPASS; }
        if (i == 22) m.match[0] |= 2u << 16;
        if (i == 20) { m.match[9] |= 1u << 16; m.match[11] = VALID | 0x401; }
        const bool usable = i < 4 || i == 15 || i == 20 || i == 21;
        before = m;
        EXPECT(open() && keep(client, tables) == usable && check(client) == usable && !m.writes);
        // Something still claims the stream, so a second route would be ambiguous.
        if (i != 13 && i != 14) EXPECT(!map(client));
        else EXPECT(map(client) && isolated(client, true));
        EXPECT(clean_model());
    }
    return 0;
}

// Changes that a check must notice, and that end when the cause is gone
static int checks() {
    for (unsigned i = 0; i < 17; ++i) {
        start();
        s.model.match[0] = VALID | DISPLAY;
        s.model.match[9] = VALID | DISPLAY_2;
        s.model.route[9] = BYPASS;
        before = s.model;
        EXPECT(open() && keep(MDR_SMMU_UFS) && keep(MDR_SMMU_DISPLAY) && map(MDR_SMMU_TOUCH) &&
               map(MDR_SMMU_PCIE) && map(MDR_SMMU_CAMERA) && map(MDR_SMMU_USB));
        fresh = s;
        Model &m = s.model;
        Bank &left = m.banks[2], &own = m.banks[4];
        unsigned client = i < 11 ? i < 7 ? MDR_SMMU_UFS : MDR_SMMU_DISPLAY : MDR_SMMU_TOUCH;
        if (i == 0) m.match[2] = 0;
        if (i == 1) m.route[2] |= 1u << 24;
        if (i == 2) left.type ^= 1;
        if (i == 3) left.width = 0;
        if (i == 4) control(left) |= 1;
        if (i == 5) left.roots[0] = 4096;
        if (i == 6) { m.match[20] = m.match[2]; m.route[20] = m.route[2]; m.match[2] = 0; }
        if (i == 7) m.match[9] = 0;
        if (i == 8) m.match[9] |= 1u << 16;
        if (i == 9) m.match[0] |= 1u << 16;
        if (i == 10) { m.match[20] = m.match[9]; m.route[20] = m.route[9]; m.match[9] = 0; }
        if (i == 11) m.route[1] = FAULTING;
        if (i == 12) m.match[1] = 0;
        if (i == 13) own.roots[0] += 4096;
        if (i == 14) m.control &= ~(1u << 10);
        if (i == 15) m.faults = 2;
        if (i == 16) status(own) |= 2;
        // A global change concerns every mapped client.
        const bool all = i == 14 || i == 15;
        for (unsigned k = 0; k < MDR_SMMU_CLIENTS; ++k)
            EXPECT(check(k) == (k != client && !(all && k > MDR_SMMU_TOUCH)) && !m.broken);
        EXPECT(m.writes == fresh.model.writes);
        s = fresh;
        EXPECT(check(client));
    }
    return 0;
}

// Banks and match registers that are not available
static int allocation() {
    start();
    for (unsigned i = 4; i < 9; ++i) s.model.banks[i].kept = true;   // by the hypervisor
    s.model.kept[1] = s.model.kept[4] = true;
    s.model.route[1] = s.model.route[4] = BYPASS;
    s.model.id1 |= 4 << 16;
    before = s.model;
    EXPECT(open() && map(MDR_SMMU_TOUCH) && isolated(MDR_SMMU_TOUCH, true));
    EXPECT(s.owner.routes[MDR_SMMU_TOUCH].streams.bank == 9 && s.model.match[5] == (VALID | TOUCH));
    for (unsigned i = 4; i < 9; ++i) EXPECT(!control(s.model.banks[i]) && !s.model.banks[i].roots[0]);

    // The lower banks can only translate the second stage.
    start();
    s.model.id1 |= 30 << 16;
    EXPECT(open() && map(MDR_SMMU_TOUCH) && s.owner.routes[MDR_SMMU_TOUCH].streams.bank == 30);

    // The ASID of the upper tables and one that is no bank number
    start();
    s.model.banks[1].roots[0] = 300ull << 48 | 0xa0010000;
    s.model.banks[1].roots[1] = 4ull << 48;
    EXPECT(open() && map(MDR_SMMU_TOUCH) && s.owner.routes[MDR_SMMU_TOUCH].streams.bank == 3);
    drop(DISPLAY);
    EXPECT(map(MDR_SMMU_DISPLAY) && s.owner.routes[MDR_SMMU_DISPLAY].streams.bank == 5 && clean_model());

    // Everything is in use, routed without translation, or kept.
    for (unsigned i = 0; i < 4; ++i) {
        start();
        Model &m = s.model;
        if (i < 2) for (unsigned k = 3; k < BANKS; ++k) {
            if (i) { m.match[k+1] = VALID | (0x1000 + k); m.route[k+1] = k; }
            else { control(m.banks[k]) = 1; m.banks[k].roots[0] = uint64_t(k) << 48; }
        }
        if (i == 2) for (unsigned k = 0; k < BANKS; ++k) m.banks[k].kept = true;
        if (i == 3) for (unsigned k = 0; k < SLOTS; ++k) if (!(m.match[k] & VALID)) m.match[k] = VALID | (0x1000 + k);
        before = m;
        // Bank 3 is free in the first two cases but its number is an ASID.
        if (!i) { control(m.banks[3]) = 0; before = m; }
        EXPECT(open() && !map(MDR_SMMU_TOUCH) && state(MDR_SMMU_TOUCH) == 0 && untouched(m, before) && !m.broken);
        EXPECT(!reach(TOUCH, 0x40000000, false) && passes(UFS));
    }

    // One match register is not enough for both panels.
    start();
    drop(DISPLAY);
    for (unsigned k = 4; k < SLOTS; ++k) s.model.match[k] = VALID | (0x1000 + k);
    s.model.match[1] = VALID | 0x1001;
    before = s.model;
    EXPECT(open() && !map(MDR_SMMU_DISPLAY) && !reach(DISPLAY, 0x20000, false) && map(MDR_SMMU_TOUCH) &&
           isolated(MDR_SMMU_TOUCH, true));
    return 0;
}

static int refused_map() {
    start();
    EXPECT(open());
    for (unsigned i = 0; i < 17; ++i) {
        MdrSmmuPages p = pages(MDR_SMMU_TOUCH);
        ArmSmmu4KRange ranges[2] = {buffers[0], buffers[1]};
        p.ranges = ranges;
        if (i == 0) p.ranges = nullptr;
        if (i == 1) p.count = 0;
        if (i == 2) p.tables = nullptr;
        if (i == 3) p.tables += 1;
        if (i == 4) p.tables_physical += 8;
        if (i == 5) p.table_pages = 2;
        if (i == 6) p.clean = nullptr;
        if (i == 7) ranges[1].iova = ranges[0].iova;
        if (i == 8) ranges[1].iova = 1ull << 32;
        if (i == 9) ranges[1].physical = 1ull << 36;
        if (i == 10) ranges[1].bytes = 100;
        if (i == 11) ranges[0].physical = p.tables_physical;
        if (i == 12) ranges[0].permissions = ArmSmmu4KWrite;
        const unsigned writes = s.model.writes;
        // From here on the arguments are right.
        if (i == 13) s.model.faults = 2;
        if (i == 14) s.model.match[40] = VALID | TOUCH;
        if (i == 15) s.model.match[40] = VALID | 0x1ff << 16 | 0x1ff;
        EXPECT(mdr_smmu_map(&s.owner, MDR_SMMU_TOUCH, &p) == (i == 16));
        if (i < 13) EXPECT(s.model.writes == writes);
        s.model.faults = s.model.match[40] = 0;
        EXPECT(isolated(MDR_SMMU_TOUCH, i == 16));
    }
    start();
    EXPECT(open());
    for (unsigned i = 0; i < 23; ++i) {
        MdrSmmuPages p = pages(MDR_SMMU_USB);
        ArmSmmu4KRange ranges[2] = {dram[0], dram[1]};
        p.ranges = ranges;
        if (i == 0) p.ranges = nullptr;
        if (i == 1) p.count = 0;
        if (i == 2) p.tables = nullptr;
        if (i == 3) p.tables += 1;
        if (i == 4) p.tables_physical += 8;
        if (i == 5) p.tables_physical = UINT64_C(1) << 36;
        if (i == 6) p.table_pages = 0;
        if (i == 7) p.clean = nullptr;
        if (i == 8) ranges[0].bytes = 0;
        if (i == 9) ranges[0].bytes -= 4096;
        if (i == 10) ranges[0].iova = ranges[0].physical = 0x80001000;
        if (i == 11) ranges[1].physical += 0x40000000;
        if (i == 12) ranges[1] = ranges[0];
        if (i == 13) ranges[1].bytes += 0x40000000;
        if (i == 14) ranges[1].iova = ranges[1].physical = UINT64_C(1) << 36;
        if (i == 15) ranges[1].bytes = UINT64_MAX - 0x3fffffff;
        if (i == 16) ranges[0].permissions = ArmSmmu4KRead;
        if (i == 17) ranges[0].permissions |= ArmSmmu4KExecute;
        if (i == 18) ranges[0].writeback = 0;
        if (i == 19) ranges[1].shareability = 2;
        if (i == 20) s.model.match[40] = VALID | USB;   // the firmware still uses it
        const unsigned writes = s.model.writes;
        // Pages would not reach all of DRAM.
        if (i == 21) EXPECT(!mdr_smmu_map(&s.owner, MDR_SMMU_USB, &p) && !mdr_smmu_map_memory(nullptr, &p));
        EXPECT(mdr_smmu_map_memory(&s.owner, i == 21 ? nullptr : &p) == (i == 22));
        if (i < 20 || i == 21) EXPECT(s.model.writes == writes);
        s.model.match[40] = 0;
        EXPECT(everything(i == 22));
    }
    // The SMMU may still use the tables of a failed attempt.
    start();
    s.model.stuck = true;
    EXPECT(open() && !map(MDR_SMMU_TOUCH) && isolated(MDR_SMMU_TOUCH, false));
    s.model.stuck = false;
    EXPECT(!map(MDR_SMMU_TOUCH) && !check(MDR_SMMU_TOUCH) && keep(MDR_SMMU_UFS));
    drop(DISPLAY);
    EXPECT(map(MDR_SMMU_DISPLAY) && isolated(MDR_SMMU_DISPLAY, true) &&
           s.owner.routes[MDR_SMMU_DISPLAY].streams.bank == 5);
    return 0;
}

static int faults() {
    start();
    s.model.faults = 0x80000002;   // left by the firmware
    s.model.source = 0x1c40;
    drop(DISPLAY);
    EXPECT(open() && !map(MDR_SMMU_TOUCH));
    MdrSmmuFault fault;
    EXPECT(mdr_smmu_take_fault(&s.owner, &fault) && fault.status == 0x80000002 && fault.stream == 0x1c40 &&
           fault.client == MDR_SMMU_CLIENTS);
    EXPECT(mdr_smmu_take_fault(&s.owner, &fault) && !fault.status && fault.client == MDR_SMMU_CLIENTS);
    EXPECT(map(MDR_SMMU_TOUCH) && map(MDR_SMMU_DISPLAY) && keep(MDR_SMMU_UFS));
    EXPECT(mdr_smmu_take_fault(&s.owner, &fault) && !fault.status);   // the table format is no fault
    // A write to a page for reading, an address that is not mapped and an unknown stream
    EXPECT(!translate(s.model, TOUCH, 0x40000010, true) && !translate(s.model, DISPLAY_2, 0x1f00c, false) &&
           !translate(s.model, 0x3a3, 0x8c0000040, true));
    EXPECT(!check(MDR_SMMU_TOUCH) && !check(MDR_SMMU_DISPLAY) && check(MDR_SMMU_UFS));
    EXPECT(mdr_smmu_take_fault(&s.owner, &fault) && fault.client == MDR_SMMU_CLIENTS && fault.status == 2 &&
           fault.syndrome == 2 && fault.stream == 0x3a3 && fault.address == 0x8c0000040);
    EXPECT(!check(MDR_SMMU_TOUCH) && !check(MDR_SMMU_DISPLAY));
    EXPECT(mdr_smmu_take_fault(&s.owner, &fault) && fault.client == MDR_SMMU_DISPLAY && fault.status == 2 &&
           !fault.syndrome && fault.stream == DISPLAY_2 && fault.address == 0x1f00c);
    EXPECT(!check(MDR_SMMU_TOUCH) && check(MDR_SMMU_DISPLAY));
    EXPECT(mdr_smmu_take_fault(&s.owner, &fault) && fault.client == MDR_SMMU_TOUCH && fault.status == 8 &&
           fault.syndrome == 16 && fault.stream == TOUCH && fault.address == 0x40000010);
    EXPECT(mdr_smmu_take_fault(&s.owner, &fault) && !fault.status && check(MDR_SMMU_TOUCH) && clean_model());
    // A fault of a context of the firmware is not ours to clear.
    status(s.model.banks[2]) |= 2;
    status(s.model.banks[0]) |= 2;
    const unsigned writes = s.model.writes;
    EXPECT(mdr_smmu_take_fault(&s.owner, &fault) && !fault.status && status(s.model.banks[2]) & 2);
    EXPECT(s.model.writes == writes);
    return 0;
}

static unsigned runs, failures;
// Damage every access of a start. What is reported as working must work, and what
// the firmware left must stay.
static int damaged() {
    for (unsigned mode = 0; mode < 8; ++mode)
        for (unsigned at = 0;; ++at) {
            start();
            if (mode & 4) s.model.control = 0x200000;
            s.fault = mode & 1 ? DEAD : BAD_ACCESS;
            s.reports = mode & 2;
            s.at = at;
            const bool opened = open(), storage = keep(MDR_SMMU_UFS), display = keep(MDR_SMMU_DISPLAY),
                       touch = map(MDR_SMMU_TOUCH), checked = check(MDR_SMMU_TOUCH);
            MdrSmmuFault fault;
            const bool taken = mdr_smmu_take_fault(&s.owner, &fault);
            if (!s.hit) {
                EXPECT(opened && storage && display && touch && checked && taken && at > 1000);
                break;
            }
            ++runs;
            failures += !(opened && storage && display && touch && checked && taken);
            s.fault = NONE;
            s.dead = false;
            EXPECT(clean_model() && passes(UFS) && passes(DISPLAY) && passes(DISPLAY_2));
            // A lost write can leave the route half done. It must still end in the listed pages.
            const bool strict = s.model.control & 1u << 10;
            EXPECT(strict == (!(mode & 4) || opened) || !opened);
            if (touch) EXPECT(isolated(MDR_SMMU_TOUCH, true) && check(MDR_SMMU_TOUCH));
            else if (strict) EXPECT(isolated(MDR_SMMU_TOUCH, false) || isolated(MDR_SMMU_TOUCH, true));
            // A later attempt either works or is refused.
            if (!opened) { EXPECT(open()); before.control = s.model.control; }
            if (!storage) EXPECT(keep(MDR_SMMU_UFS));
            if (!display) EXPECT(keep(MDR_SMMU_DISPLAY));
            const bool now = touch || map(MDR_SMMU_TOUCH);
            EXPECT(now == check(MDR_SMMU_TOUCH) && now == (state(MDR_SMMU_TOUCH) == 2));
            EXPECT(check(MDR_SMMU_UFS) && check(MDR_SMMU_DISPLAY) && clean_model());
        }
    return 0;
}

// Zero or the line of the first failed check. The counts cover the sweep.
extern "C" int mdr_power_test(unsigned counts[2]) {
    int (*const parts[])() = {sharing, policy, refused_open, halves, kept,
                                   checks, allocation, refused_map, faults, damaged};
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
    printf("%d %d %u %u\n", line, s.model.broken, counts[0], counts[1]);
    return line != 0;
}
#endif
