// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Simulated apps SMMU. Its size and the route of storage follow a dump of an
// SM8975 device, ID0 is synthetic. What the firmware or the hypervisor owns must
// never change, and every other write is checked against the use of the register.
#pragma once
#include <stddef.h>
#include <stdint.h>

namespace smmu {

enum : uint16_t { UFS = 0x60, DISPLAY = 0x400, DISPLAY_2 = 0x402, TOUCH = 0x123, PCIE = 0x1000, PCIE_2 = 0x1001,
                CAMERA = 0x1800, USB = 0x40 };
enum : uint32_t { VALID = 1u << 31, TRANSLATE = 0, BYPASS = 1u << 16, FAULTING = 2u << 16 };
enum { SLOTS = 128, BANKS = 81 };

struct Bank {
    uint32_t type, width, source, registers[0x6c/4];
    uint64_t roots[2];
    bool own, stale, kept;   // programmed by the owner, with an old TLB, or refused by the hypervisor
};
struct Model {
    uint32_t id0, id1, id2, control, faults, syndrome, source;
    uint64_t address;
    uint32_t match[SLOTS], route[SLOTS];
    bool own[SLOTS], kept[SLOTS];
    Bank banks[BANKS];
    bool kept_control;   // the hypervisor ignores writes to the control register
    bool stuck;          // the TLB never synchronizes
    bool lost_flush;     // an invalidation got lost, which no register can show
    int broken;          // line of the first broken rule
    unsigned writes;
    void *memory;        // for table walks
    bool (*word)(void *memory, uint64_t physical, uint64_t *value);
};
#define RULE(ok) do { if (!(ok) && !m.broken) m.broken = __LINE__; } while (0)

inline uint32_t &control(Bank &bank) { return bank.registers[0]; }
inline uint32_t &status(Bank &bank) { return bank.registers[0x58/4]; }
inline unsigned asid(const Bank &bank) { return unsigned(bank.roots[0] >> 48); }
// The match register of a stream, or -1
inline int matching(Model &m, uint16_t stream) {
    int found = -1;
    for (int i = 0; i < SLOTS; ++i) {
        if (!(m.match[i] & VALID) || (m.match[i] ^ stream) & 0x7fff & ~(m.match[i] >> 16)) continue;
        RULE(found < 0);
        found = i;
    }
    return found;
}
inline bool routed(const Model &m, unsigned bank) {
    for (unsigned i = 0; i < SLOTS; ++i)
        if (m.match[i] & VALID && !(m.route[i] >> 16 & 3) && (m.route[i] & 255) == bank) return true;
    return false;
}

// Physical address of one access, or zero if the SMMU refuses it
inline uint64_t translate(Model &m, uint16_t stream, uint64_t address, bool write) {
    if (m.control & 1) return address;
    const int slot = matching(m, stream);
    const uint32_t route = slot < 0 ? m.control & 1u << 10 ? FAULTING : BYPASS : m.route[slot];
    if ((route >> 16 & 3) == 1) return address;
    if (route >> 16 & 3 || (route & 255) >= BANKS) {
        m.faults |= 2;
        m.syndrome = write ? 2 : 0;
        m.source = stream;
        m.address = address;
        return 0;
    }
    Bank &bank = m.banks[route & 255];
    if (!(control(bank) & 1)) return address;
    // Stage 1, 64-bit, 4 KiB pages, uncached walks, and 32 address bits or 36 for USB
    const unsigned bits = stream == USB ? 36 : 32;
    RULE(bank.type >> 16 == 1 && bank.width == 1 && (bank.registers[0x30/4] & 0xffff) == (0x2000 | (64 - bits)) &&
         (!bank.stale || m.lost_flush));
    uint64_t table = bank.roots[0] & 0xfffffffff000, entry;
    uint32_t fault = 2;
    for (unsigned shift = 30; !(address >> bits); shift -= 9) {
        if (!m.word(m.memory, table + 8 * (address >> shift & 511), &entry)) break;
        if (stream == USB && (entry & 3) == 1) {
            // A writable block of 1 GiB that is cached, inner shareable and never executed
            RULE((entry & ~UINT64_C(0xfc0000000)) == UINT64_C(0x60000000000f45) &&
                 (bank.registers[0x38/4] >> 8 & 255) == 0xff);
            return (entry & 0xfc0000000) | (address & 0x3fffffff);
        }
        if ((entry & 3) != 3) break;
        table = entry & 0xfffffffff000;
        if (shift > 12) continue;
        // Attribute 0 is uncached. A device of the kernel would need the user bit as well.
        RULE(!(entry >> 2 & 7) && (bank.registers[0x38/4] & 255) == 0x44 && entry >> 6 & 1);
        if (!write || !(entry >> 7 & 1)) return table | (address & 4095);
        fault = 8;
        break;
    }
    status(bank) |= fault;
    bank.source = stream;
    bank.registers[0x60/4] = uint32_t(address);
    bank.registers[0x64/4] = uint32_t(address >> 32);
    bank.registers[0x68/4] = write ? 1u << 4 : 0;
    return 0;
}

inline void write_global(Model &m, size_t at, uint32_t value) {
    if (!at) {
        // Streams without a route may only be cut off once these have one.
        RULE((value & ~UINT32_C(0x406)) == (m.control & ~UINT32_C(0x406)) && !(m.control & ~value));
        if (value & ~m.control & 1u << 10)
            RULE(matching(m, UFS) >= 0 && matching(m, DISPLAY) >= 0 && matching(m, DISPLAY_2) >= 0);
        if (!m.kept_control) m.control = value;
    } else if (at == 0x48) {
        m.faults &= ~value;
    } else if (at >= 0x800 && at < 0x800 + 4*SLOTS) {
        const unsigned slot = unsigned(at - 0x800) / 4;
        const uint16_t stream = value & 0xffff;
        RULE(m.own[slot] && value >> 16 == VALID >> 16 &&
             (stream == UFS || stream == DISPLAY || stream == DISPLAY_2 || stream == TOUCH || stream == PCIE ||
              stream == PCIE_2 || stream == CAMERA || stream == USB));
        for (unsigned i = 0; i < SLOTS; ++i)
            RULE(i == slot || !(m.match[i] & VALID) || (m.match[i] ^ value) & 0x7fff & ~(m.match[i] >> 16));
        m.match[slot] = value;
    } else {
        RULE(at >= 0xc00 && at < 0xc00 + 4*SLOTS);
        const unsigned slot = unsigned(at - 0xc00) / 4 % SLOTS;
        RULE(m.own[slot] || !(m.match[slot] & VALID));
        if (m.kept[slot]) return;
        m.own[slot] = true;
        // It either faults or leads to a finished bank.
        RULE(value == FAULTING || (value < BANKS && m.banks[value].own && control(m.banks[value]) & 1));
        m.route[slot] = value;
    }
}
inline void write_bank(Model &m, unsigned index, uint32_t &reg, size_t inner, uint32_t value) {
    Bank &bank = m.banks[index];
    RULE(bank.own || (!(control(bank) & 1) && !routed(m, index) && index >= (m.id1 >> 16 & 255)));
    bank.own = true;
    if (bank.kept) return;
    if (inner == 0x58) { reg &= ~value | 3u << 9; return; }   // the table format stays
    if (!inner && value & 1) {
        RULE(!bank.stale || m.lost_flush);
        for (unsigned i = 0; i < BANKS; ++i)
            RULE(i == index || !(control(m.banks[i]) & 1) || asid(m.banks[i]) != asid(bank));
    } else if (inner) {
        RULE(!(control(bank) & 1));   // no change while it translates
    }
    reg = value;
}

// One register access of 4 or 8 bytes. Reads fill *out.
inline void access(Model &m, size_t at, uint64_t *out, const uint64_t *in, unsigned bytes) {
    if (out) *out = 0;
    m.writes += in != nullptr;
    RULE(!(at % bytes) && at + bytes <= 0x100000);
    if (at < 0x1000) {
        if (in) { RULE(bytes == 4); write_global(m, at, uint32_t(*in)); return; }
        RULE(bytes == (at == 0x40 ? 8 : 4));
        switch (at) {
        case 0: *out = m.control; return;
        case 0x20: *out = m.id0; return;
        case 0x24: *out = m.id1; return;
        case 0x28: *out = m.id2; return;
        case 0x40: *out = m.address; return;
        case 0x48: *out = m.faults; return;
        case 0x50: *out = m.syndrome; return;
        case 0x54: *out = m.source; return;
        default:
            RULE(at >= 0x800 && at % 0x400 < 4*SLOTS);
            *out = (at < 0xc00 ? m.match : m.route)[at % 0x400 / 4 % SLOTS];
            return;
        }
    }
    const unsigned index = unsigned(at < 0x2000 ? at % 0x400 / 4 : (at - 0x80000) / 0x1000);
    RULE(index < BANKS && (at < 0x2000 ? at < 0x1c00 : at >= 0x80000));
    if (index >= BANKS) return;
    Bank &bank = m.banks[index];
    const size_t inner = at % 0x1000;
    if (at < 0x2000) {
        RULE(bytes == 4 && (inner < 0x400 || inner >= 0x800 || out));
        uint32_t &reg = inner < 0x400 ? bank.type : inner < 0x800 ? bank.source : bank.width;
        if (out) *out = reg;
        else write_bank(m, index, reg, inner + 0x1000, uint32_t(*in));
    } else if (inner == 0x20 || inner == 0x28) {
        RULE(bytes == 8);
        uint64_t &root = bank.roots[inner == 0x28];
        if (out) { *out = root; return; }
        uint32_t unused = 0;
        write_bank(m, index, unused, inner, 0);
        if (!bank.kept) { root = *in; bank.stale |= inner == 0x20; }
    } else if (inner == 0x60) {
        RULE(out && bytes == 8);
        if (out) *out = bank.registers[0x60/4] | uint64_t(bank.registers[0x64/4]) << 32;
    } else if (inner == 0x610) {
        RULE(in && bank.own && (!bank.stale || *in == asid(bank)));
        bank.stale = false;
    } else if (inner == 0x7f0) {
        RULE(in && bank.own);
    } else if (inner == 0x7f4) {
        RULE(out);
        if (out) *out = m.stuck;
    } else {
        RULE(bytes == 4 && inner < 0x6c);
        uint32_t &reg = bank.registers[inner % 0x6c / 4];
        if (out) *out = reg;
        else write_bank(m, index, reg, inner, uint32_t(*in));
    }
}

// Storage is left in bank 2 with its translation off. An unknown client owns bank
// 0, and the ASID of bank 1 is the number of bank 3. Unused match registers have
// any route.
inline void reset(Model &m, uint32_t display = BYPASS) {
    m = {};
    m.id0 = 1u << 30 | 1u << 27 | 15u << 9 | SLOTS;
    m.id1 = 0x60000000 | BANKS;
    m.id2 = 0x5211;
    m.control = 0x200406;
    for (unsigned i = 0; i < SLOTS; ++i) m.route[i] = (i + 1) % 3 << 16;
    m.match[0] = VALID | 2u << 16 | DISPLAY;
    m.route[0] = display;
    m.match[2] = VALID | UFS;
    m.route[2] = 2;
    m.banks[2].type = 0x1f030;
    m.banks[2].width = 1;
    control(m.banks[2]) = 0x0a9f00e0;
    m.match[3] = VALID | 0x7fu << 16 | 0x1c00;
    m.route[3] = 0;
    for (unsigned i = 0; i < 2; ++i) {
        m.banks[i].type = 0x10000;
        m.banks[i].width = 1;
        m.banks[i].roots[0] = UINT64_C(0xa0000000) + 0x10000*i | (i ? UINT64_C(3) << 48 : 0);
        control(m.banks[i]) = 0xe1;
    }
    for (Bank &bank : m.banks) status(bank) = 1u << 10;   // the table format
}
// Nothing that the firmware left has changed.
inline bool untouched(const Model &m, const Model &before) {
    for (unsigned i = 0; i < SLOTS; ++i)
        if (!m.own[i] && (m.match[i] != before.match[i] || m.route[i] != before.route[i])) return false;
    for (unsigned i = 0; i < BANKS; ++i) {
        const Bank &a = m.banks[i], &b = before.banks[i];
        if (!a.own && (a.type != b.type || a.width != b.width || a.roots[0] != b.roots[0] ||
                       a.registers[0] != b.registers[0])) return false;
    }
    return true;
}
#undef RULE

}  // namespace smmu
