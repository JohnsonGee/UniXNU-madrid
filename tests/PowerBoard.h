// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Simulated touch, amplifier and haptic paths of the board: RPMh votes, clocks,
// pins, the PMIC switch, the serial engines and the chips behind them. Every rule
// that protects the hardware is checked on each access. The level tables, pin
// settings and waits were read from OS4.0.37.0.XEOCNXM. All replies are synthetic.
#pragma once
#include "touch/TouchStream.h"
#include "links/ChipBus.h"
#include "touch/TouchPower.h"
#include "board/BoardData.inc"
#include "SmmuModel.h"

namespace powerboard {

enum Block { RSC, GCC, TLMM, PMIC, SERIAL, SMMU, BLOCKS };
// Applied to the access with number `at`.
enum Fault { NONE, BAD_ACCESS, DEAD_BLOCK };
enum : uint32_t { ONES = UINT32_MAX, MAILBOX = 0x01234567, CX = 0x30000, MX = 0x30010, QUP1 = 0x5004c,
                QUP2 = 0x50050, QUP4 = 0x50058, L10B = 0x40a00, L15B = 0x40f00,
                SHARED = 0x50000 };   // the other bandwidth votes
enum { SHARED_VOTES = 13 };
static const uint16_t rail_levels[] = {0, 16, 56, 64, 128, 192, 256, 320, 384, 416, 448, 480};
enum { HIGHEST_MX = 10, HIGHEST_CX = 11 };   // MX has no level 480
enum { MAIN, REAR, SIDES };
enum { SENSOR = 7 };   // of both touch controllers
enum { SPEAKERS, MOTOR, BUSES };
enum { AMPS = 3, SLAVES };   // the last one is the haptic driver
// Per side the four SPI lines, reset and interrupt. Then the single pins and
// those of the I2C buses.
enum { RESET = 4, IRQ, SIDE_PINS, SYNC = 12, AVDD, IOVDD, TOUCH_PINS, SDA = TOUCH_PINS, SCL, COMPANION, AMP_RESET,
       SWITCH = AMP_RESET + AMPS, MOTOR_SDA = SWITCH + 2, MOTOR_SCL, MOTOR_RESET, PINS };
// Pins that must be high before an amplifier starts
static const uint8_t speaker_pins[] = {COMPANION, SWITCH, SWITCH + 1};
// Each I2C bus with the clock votes of its engine and wrapper, the branches in the
// order of their bits, its pins and what the vendor drivers do with its chips.
static const struct {
    uint32_t vote, votes, shared, own, engine, branches[4];
    uint8_t first_bit, own_bit, sda, first, count;
    unsigned milliamps, boot_us;
} i2c_facts[BUSES] = {
    {QUP1, 0x52008, 0xfu << 18, 1u << 25, 0x18290, {0x2315c, 0x23148, 0x23140, 0x23144}, 18, 25, SDA, 0, AMPS, 16,
     1000},
    {QUP2, 0x52010, 0xfu, 1u << 8, 0x1e504, {0x232a0, 0x2329c, 0x23298, 0x232b4}, 0, 8, MOTOR_SDA, AMPS, 1, 2, 8000}};

struct Pin { uint32_t control, level, interrupt, status; bool driven_by_chip; };

// One controller with its supplies and its serial engine
struct Chip {
    bool absent, foreign, wrong_protocol, no_fifo;   // faults
    bool hangs;                                      // the DMA of its engine never ends
    bool dma, started, denied;                       // mode of the current transfer, whether it began and failed
    uint64_t ends;
    bool taken;   // the lines left by the firmware were released once
    bool iovdd, avdd, released;
    uint64_t iovdd_since, avdd_since, reset_since;   // last time on
    uint64_t iovdd_until, avdd_until, reset_until;
    uint32_t se[0x1000/4];
    uint32_t length, address;
    unsigned sent, read, transfers, acknowledged;
    bool active, write_only, cancelled, full;
    uint8_t version[28], info[256], frame[MDR_GOODIX_REPLY];
};

// What a chip does behind its identity. Without a device its registers are only read.
struct Device {
    void (*reset)();   // the pin went low
    uint8_t (*load)(uint8_t reg);
    void (*store)(uint8_t reg, uint8_t value);
    uint8_t port;      // the register behind which more than one byte is, or 0
};

// An amplifier or the haptic driver
struct Slave {
    const Device *device;
    unsigned absent;    // transfers that it does not acknowledge
    unsigned foreign;   // kind of a wrong identity, or 0
    bool low, released;
    uint64_t low_since, reset_since;
    uint8_t pointer, registers[256];
};

// An I2C engine with its votes
struct Bus {
    struct Board *board;
    unsigned index;
    bool wrong_protocol, no_fifo, busy, hangs, deaf;   // faults. A deaf engine ignores an abort.
    bool voted, connected;
    uint32_t clocks, inherited;                        // the latter were left by the firmware
    uint32_t se[0x1000/4], events, address;
    bool active, reading;
    uint8_t fifo[64];
    unsigned filled, taken, waiting, sent, transfers;
};

struct Board {
    // Faults
    Fault fault;
    unsigned at, accesses;
    bool dead[BLOCKS], hit; // hit until the damaged start or stop was undone
    bool lost_trigger;      // a vote was started but never reached the controller
    uint32_t lost_address;  // and its first resource
    bool lost_command;      // the same for the first command of a PMIC channel
    unsigned silent_vote;   // this vote (from 1) is not acknowledged until repaired
    bool silent_applies;    // it still takes effect at once
    int broken_clock;       // vote bit of a clock that never starts, or -1. Wrappers 1 and 2 start at 32 and 64.
    bool no_rate, no_19_mhz;
    unsigned no_75_mhz;     // sides whose table offers 48 MHz in place of the usual source
    // Time and the first broken rule
    uint64_t us;
    int broken;
    // RPMh
    struct { uint32_t control, wait, enable, words[16][4]; bool late, applied; } sets[3];
    uint32_t rsc_enable, rsc_status;
    unsigned votes, mx, cx, mx_needed, cx_needed;
    uint32_t bus, volts, mode;
    bool l10b;
    // GCC, TLMM and the PMIC pin of the rear AVDD switch
    uint32_t clocks, inherited;   // clock votes, and those left by the firmware
    Pin pins[PINS];
    uint8_t pmic[256];
    uint32_t pmic_status[2], pmic_data, pmic_result;
    Chip chips[SIDES];
    // I2C buses and the supply of the amplifiers
    bool l15b;
    uint32_t amp_volts, amp_mode;
    uint64_t l15b_since;
    Bus buses[BUSES];
    Slave slaves[SLAVES];
    struct Port { Board *board; unsigned side; } ports[SIDES];
    // DMA of the touch controllers. The firmware disables the FIFO of these sides.
    unsigned reserved;
    smmu::Model smmu;
    bool reports;   // a damaged access of the SMMU is returned to the caller
    alignas(4096) uint8_t cached[MDR_TOUCH_DMA_BYTES];   // as the CPU sees it
    uint8_t memory[MDR_TOUCH_DMA_BYTES];                 // and the devices
};

inline void rule(Board &b, bool ok, int line) { if (!ok && !b.broken) b.broken = line; }
#define RULE(ok) rule(b, (ok), __LINE__)

inline Pin *pin_at(Board &b, unsigned number) {
    static const uint8_t numbers[PINS] = {48, 49, 50, 51, 66, 158, 28, 29, 30, 31, 221, 174, 223, 159, 172,
                                          44, 45, 106, 142, 107, 171, 151, 184, 208, 209, 222};
    for (unsigned i = 0; i < PINS; ++i) if (numbers[i] == number) return &b.pins[i];
    return nullptr;
}
inline Pin &pin(Board &b, unsigned side, unsigned index) { return b.pins[SIDE_PINS*side + index]; }
inline unsigned function(const Pin &p) { return p.control >> 2 & 15; }
inline bool owned(const Pin &p) { return !(p.control & 1u << 11) || p.control & 1u << 12; }
inline bool drives(const Pin &p) { return owned(p) && !function(p) && p.control & 1u << 9; }
inline bool drives_high(const Pin &p) { return drives(p) && p.level & 2; }
inline unsigned pull(const Pin &p) { return p.control & 3; }
inline unsigned milliamps(const Pin &p) { return 2 * (p.control >> 6 & 7) + 2; }
inline bool wired(Board &b, unsigned side) {
    for (unsigned i = 0; i < 4; ++i)
        if (function(pin(b, side, i)) != 1 || !owned(pin(b, side, i))) return false;
    return true;
}
inline bool clocked(const Board &b, unsigned side) {
    const uint32_t needed = 0xfu << 22 | 1u << (26 + side);
    return (b.clocks & needed) == needed && b.bus &&
           (b.broken_clock < 0 || b.broken_clock > 31 || !(needed >> b.broken_clock & 1));
}
inline bool clocked(const Bus &bus) {
    const auto &facts = i2c_facts[bus.index];
    const uint32_t needed = facts.shared | facts.own;
    const int broken = bus.board->broken_clock - 32 - 32*int(bus.index);
    return (bus.clocks & needed) == needed && bus.voted && (broken < 0 || broken > 31 || !(needed >> broken & 1));
}
inline bool booted(const Board &b, unsigned side) {
    return b.chips[side].released && b.us - b.chips[side].reset_since >= 204000;
}
inline bool pmic_high(const Board &b) {
    return b.pmic[0x46] >> 7 && (b.pmic[0x40] == 1 || b.pmic[0x40] == 2) && b.pmic[0x44] >> 7;
}

// Everything that this side switched on is off again.
inline bool side_off(Board &b, unsigned side) {
    const Chip &c = b.chips[side];
    if (c.iovdd || c.avdd || c.released || b.clocks & ~b.inherited & 1u << (26 + side) ||
        pin(b, side, IRQ).interrupt & 1) return false;
    for (unsigned i = 0; i < TOUCH_PINS; ++i) {
        const Pin &p = b.pins[i];
        if ((i < SYNC ? i / SIDE_PINS : i == IOVDD) != side) continue;
        // Inputs of an unpowered controller rest at ground.
        const bool input = i <= SYNC && i % SIDE_PINS != RESET;
        if (function(p) || drives_high(p) || pull(p) != input || (input && drives(p))) return false;
    }
    return true;
}
inline bool all_off(Board &b) {
    return side_off(b, MAIN) && side_off(b, REAR) && !b.bus && b.clocks == b.inherited;
}
inline bool booted(const Board &b, unsigned bus, unsigned chip) {
    const Slave &slave = b.slaves[i2c_facts[bus].first + chip];
    return slave.released && b.us - slave.reset_since >= i2c_facts[bus].boot_us;
}
// The chips are in reset and only the clocks left by the firmware run.
inline bool bus_off(const Board &b, unsigned bus) {
    for (unsigned i = 0; i < i2c_facts[bus].count; ++i) if (!b.slaves[i2c_facts[bus].first + i].low) return false;
    return !b.buses[bus].voted && b.buses[bus].clocks == b.buses[bus].inherited && !b.buses[bus].active;
}
inline bool bus_works(const Board &b, unsigned bus) {
    for (unsigned i = 0; i < i2c_facts[bus].count; ++i) if (!booted(b, bus, i)) return false;
    return (bus || b.l15b) && b.buses[bus].connected && clocked(b.buses[bus]);
}

inline bool damaged(Board &b, Block block) {
    if (b.dead[block]) return true;
    if (b.fault == NONE || b.accesses++ != b.at) return false;
    b.hit = true;
    if (b.fault == DEAD_BLOCK) b.dead[block] = true;
    return true;
}

inline void edge(Board &b, unsigned side, bool low) {
    Pin &p = pin(b, side, IRQ);
    if (p.driven_by_chip == low) return;
    p.driven_by_chip = low;
    if (low && p.interrupt & 1u << 4 && (p.interrupt >> 2 & 3) == 2) p.status = 1;
}

inline void settle(Board &b, unsigned side) {
    // Waits of the vendor drivers after reset and AVDD go down
    static const unsigned reset_off[] = {1000, 2000}, avdd_off[] = {3000, 1000};
    Chip &c = b.chips[side];
    const Pin &reset = pin(b, side, RESET), &irq = pin(b, side, IRQ);
    const bool iovdd = side == MAIN ? b.l10b : drives_high(b.pins[IOVDD]);
    const bool avdd = side == MAIN ? drives_high(b.pins[AVDD]) : pmic_high(b), released = drives_high(reset);
    if (iovdd && !c.iovdd) {
        RULE(b.us - c.iovdd_until >= 10000);
        c.iovdd_since = b.us;
    }
    if (!iovdd && c.iovdd) {
        RULE(!avdd && !released && !wired(b, side) && b.us - c.avdd_until >= avdd_off[side]);
        c.iovdd_until = b.us;
    }
    c.iovdd = iovdd;
    if (avdd && !c.avdd) {
        RULE(iovdd && b.us - c.iovdd_since >= 3000);
        RULE(drives(reset) && !released && b.us - c.avdd_until >= 13000);
        c.avdd_since = b.us;
    }
    if (!avdd && c.avdd) {
        RULE(!released && iovdd && b.us - c.reset_until >= reset_off[side]);
        c.avdd_until = b.us;
    }
    c.avdd = avdd;
    if (released && !c.released) {
        RULE(avdd && b.us - c.avdd_since >= 15000 && wired(b, side) && clocked(b, side));
        if (side == MAIN) RULE(drives_high(b.pins[SYNC]) && pull(b.pins[SYNC]) == 3);
        RULE(pull(irq) == (side == MAIN ? 3 : 0) && !drives(irq));
        c.reset_since = b.us;
        c.full = false;
    }
    if (!released && c.released) {
        edge(b, side, false);
        c.reset_until = b.us;
    }
    c.released = released;
    if (avdd) RULE(drives(reset));
    if (drives(reset)) RULE(milliamps(reset) == 6 && !pull(reset));
    bool selected = false;
    for (unsigned i = 0; i < 4; ++i) selected |= function(pin(b, side, i)) != 0;
    c.taken |= !selected;
    for (unsigned i = 0; i < 4 && c.taken; ++i) {
        const Pin &p = pin(b, side, i);
        if (function(p)) RULE(clocked(b, side) && pull(p) == 1 && milliamps(p) == (i || side == REAR ? 6 : 4));
    }
    for (unsigned i = 0; i < TOUCH_PINS; ++i) {
        const Pin &p = b.pins[i];
        if ((i < SYNC ? i / SIDE_PINS : i == IOVDD) != side) continue;
        if (i <= SYNC && (function(p) || pull(p) == 3 || drives_high(p))) RULE(iovdd);
        if (i >= SYNC && drives(p)) RULE(milliamps(p) == 2 && (i == SYNC || !pull(p)));
    }
    if (irq.interrupt & 1) RULE(booted(b, side));
}
inline void settle(Board &b, Bus &bus) {
    const auto &facts = i2c_facts[bus.index];
    // The bus carries its own pull-ups, so it must not reach unpowered chips. It
    // stays connected while one of them runs.
    const bool powered = bus.index || b.l15b;
    for (unsigned i = facts.sda; i <= facts.sda + 1u; ++i) {
        const Pin &p = b.pins[i];
        if (function(p)) RULE(powered && function(p) == 1 && pull(p) == 3 && p.control >> 13 & 1 && milliamps(p) == 2);
        RULE(!drives(p));
        for (unsigned k = 0; k < facts.count && bus.connected && !function(p); ++k)
            RULE(b.slaves[facts.first + k].low);
    }
    bus.connected = function(b.pins[facts.sda]) && function(b.pins[facts.sda + 1]);
    for (unsigned i = 0; i < facts.count; ++i) {
        const Pin &reset = b.pins[(bus.index ? MOTOR_RESET : AMP_RESET) + i];
        Slave &slave = b.slaves[facts.first + i];
        const bool released = drives_high(reset), low = drives(reset) && !released;
        if (drives(reset)) RULE(milliamps(reset) == facts.milliamps && !pull(reset));
        if (released && !slave.released) {
            RULE(powered && slave.low && b.us - slave.low_since >= 1000 && bus.connected && clocked(bus));
            if (bus.index == SPEAKERS) {
                RULE(b.us - b.l15b_since >= 3000);
                for (unsigned k : speaker_pins) RULE(drives_high(b.pins[k]));
            }
            slave.reset_since = b.us;
        }
        if (low && !slave.low) {
            slave.low_since = b.us;
            if (slave.device) slave.device->reset();
        }
        slave.low = low;
        slave.released = released;
    }
}
inline void settle(Board &b) {
    settle(b, MAIN);
    settle(b, REAR);
    for (unsigned i : speaker_pins) {
        const Pin &p = b.pins[i];
        if (drives(p)) RULE(b.l15b && drives_high(p) && milliamps(p) == 2 && pull(p) == (i == COMPANION ? 0 : 3));
    }
    for (Bus &bus : b.buses) settle(b, bus);
}

// RPMh rails
inline void apply(Board &b, uint32_t address, uint32_t value) {
    if (address == CX || address == MX) {
        RULE(value <= (address == CX ? HIGHEST_CX : HIGHEST_MX) &&
             value >= (address == CX ? b.cx_needed : b.mx_needed));
        if (b.clocks >> 26 & 3) RULE(rail_levels[value % 12] >= 64);
        for (const Bus &bus : b.buses) if (bus.clocks & i2c_facts[bus.index].own) RULE(rail_levels[value % 12] >= 56);
        (address == CX ? b.cx : b.mx) = value;
    } else if (address == QUP4) {
        RULE(value >> 30 == 1);
        b.bus = value >> 29 & 1;
        if (!b.bus) RULE(b.clocks == b.inherited);
    } else if (address == QUP1 || address == QUP2) {
        Bus &bus = b.buses[address == QUP2];
        RULE(value >> 30 == 1);
        bus.voted = value >> 29 & 1;
        if (!bus.voted) RULE(bus.clocks == bus.inherited);
    } else if (address >= SHARED && address < SHARED + 4*SHARED_VOTES) {
        RULE(value >> 30 == 1);
    } else if (address == L15B) {
        RULE(value == 1800);
        b.amp_volts = value;
    } else if (address == L15B + 8) {
        b.amp_mode = value;
    } else if (address == L15B + 4) {
        RULE(value <= 1);
        if (value) RULE(b.amp_volts == 1800 && b.amp_mode == 5);
        if (value && !b.l15b) b.l15b_since = b.us;
        b.l15b = value;
        settle(b);
    } else if (address == L10B) {
        RULE(value == 1800 && (!b.l10b || b.volts == value));
        b.volts = value;
    } else if (address == L10B + 8) {
        b.mode = value;
    } else if (address == L10B + 4) {
        RULE(value <= 1);
        if (value) RULE(b.volts == 1800 && b.mode == 5);
        b.l10b = value;
        settle(b, MAIN);
    } else {
        RULE(false);
    }
}
inline void complete(Board &b, unsigned index) {
    auto &s = b.sets[index];
    for (unsigned i = 0; i < 16; ++i) {
        if (!(s.enable & 1u << i)) continue;
        if (!s.applied) apply(b, s.words[i][1], s.words[i][2]);
        s.words[i][3] = 1u << 16 | 1u << 8;
    }
    s.late = false;
    b.rsc_status |= 1u << index;
}
inline uint32_t rsc_read(void *c, uint32_t at) {
    Board &b = *static_cast<Board *>(c);
    if (damaged(b, RSC)) return ONES;
    if (!at) return 4u << 16;
    if (at == 0xc) return 16u << 27 | 8u << 12;
    if (at == 0xd00) return b.rsc_enable;
    if (at == 0xd04) return b.rsc_status;
    const unsigned index = (at - 0xd00) / 0x2a0, inner = (at - 0xd00) % 0x2a0;
    RULE(at >= 0xd20 && index < 3);
    if (index > 2) return 0;
    auto &s = b.sets[index];
    if (inner == 0x20) return s.wait;
    if (inner == 0x24) return s.control;
    if (inner == 0x28) return !s.late;
    if (inner == 0x2c) return s.enable;
    return s.words[(inner - 0x34) / 24 % 16][(inner - 0x34) % 24 / 4 % 4];
}
inline void rsc_write(void *c, uint32_t at, uint32_t value) {
    Board &b = *static_cast<Board *>(c);
    if (damaged(b, RSC)) {
        if (at >= 0xd20 && (at - 0xd00) % 0x2a0 == 0x24 && value >> 24 & 1 && !b.lost_trigger) {
            b.lost_trigger = true;
            b.lost_address = b.sets[(at - 0xd00) / 0x2a0 % 3].words[0][1];
        }
        return;
    }
    if (at == 0xd00) { b.rsc_enable = value; return; }
    if (at == 0xd08) { b.rsc_status &= ~value; return; }
    const unsigned index = (at - 0xd00) / 0x2a0, inner = (at - 0xd00) % 0x2a0;
    RULE(at >= 0xd20 && index < 3);
    if (index > 2) return;
    auto &s = b.sets[index];
    RULE(!s.late);
    if (inner == 0x20) s.wait = value;
    else if (inner == 0x2c) s.enable = value;
    else if (inner == 0x24) {
        const bool triggered = value & ~s.control & 1u << 24;
        s.control = value;
        if (!triggered) return;
        for (auto &word : s.words) word[3] = 0;
        s.applied = false;
        if (++b.votes == b.silent_vote) {
            s.late = true;
            if (b.silent_applies)
                for (unsigned i = 0; i < 16; ++i) if (s.enable & 1u << i) apply(b, s.words[i][1], s.words[i][2]);
            s.applied = b.silent_applies;
        } else complete(b, index);
    } else s.words[(inner - 0x34) / 24 % 16][(inner - 0x34) % 24 / 4 % 4] = value;
}

// GCC
static const uint32_t levels[8][3] = {
    {0x102601, 384, 0xffff & ~(15625u-384)}, {0x102601, 768, 0xffff & ~(15625u-768)}, {0x100001, 0, 0},
    {0x102601, 1536, 0xffff & ~(15625u-1536)}, {0x102601, 8, 0xffff & ~67u}, {0x102601, 4, 0xffff & ~21u},
    {0x100607, 0, 0}, {0x100109, 0, 0}};
static const uint32_t level_hz[8] = {7372800, 14745600, 19200000, 29491200, 32000000, 48000000, 75000000, 120000000};
inline uint32_t gcc_read(void *c, uint32_t at) {
    Board &b = *static_cast<Board *>(c);
    if (damaged(b, GCC)) return ONES;
    static const uint32_t branches[] = {0x23548, 0x2354c, 0x23550, 0x23564, 0xa9004, 0xa9140};
    if (at == 0x52018) return b.clocks;
    for (const Bus &bus : b.buses) {
        const auto &facts = i2c_facts[bus.index];
        if (at == facts.votes) return bus.clocks;
        for (unsigned i = 0; i < 5; ++i) {
            const unsigned bit = i < 4 ? facts.first_bit + i : facts.own_bit;
            if (at == (i < 4 ? facts.branches[i] : facts.engine))
                return bus.clocks >> bit & 1 && bus.voted && b.broken_clock != int(32 + 32*bus.index + bit) ? 1
                                                                                                            : 1u << 31;
        }
    }
    for (unsigned i = 0; i < 6; ++i)
        if (at == branches[i])
            return b.clocks >> (22+i) & 1 && b.bus && b.broken_clock != int(22+i) ? 1 : 1u << 31;
    const bool i2c = at < 0xa9004;
    const uint32_t inner = i2c ? at - i2c_facts[at >= i2c_facts[MOTOR].engine].engine : (at - 0xa9004) % 0x13c;
    RULE(at < 0xa9004 + 2*0x13c);
    if (inner == 0x10 + 0x14) return !b.no_rate;
    for (unsigned i = 0; i < 3; ++i) {
        const uint32_t first = 0x10 + (i == 0 ? 0x1c : i == 1 ? 0x5c : 0x9c);
        if (inner >= first && inner < first + 32) {
            const unsigned level = (inner - first) / 4;
            if (i2c) return levels[level == 2 && b.no_19_mhz ? 1 : level][i];
            return levels[level == 6 && b.no_75_mhz >> (at - 0xa9004) / 0x13c & 1 ? 5 : level][i];
        }
    }
    RULE(false);
    return 0;
}
inline void gcc_write(void *c, uint32_t at, uint32_t value) {
    Board &b = *static_cast<Board *>(c);
    if (damaged(b, GCC)) return;
    for (Bus &bus : b.buses) {
        const auto &facts = i2c_facts[bus.index];
        if (at != facts.votes) continue;
        RULE(!((value ^ bus.clocks) & ~(facts.shared | facts.own)));
        if (~value & bus.clocks)
            for (unsigned i = facts.first; i < unsigned(facts.first + facts.count); ++i)
                RULE(!b.slaves[i].released && b.us - b.slaves[i].low_since >= 1000);
        bus.clocks = value;
        return;
    }
    RULE(at == 0x52018 && !((value ^ b.clocks) & ~(0x3fu << 22)));
    for (unsigned side = 0; side < SIDES; ++side)
        if (~value & b.clocks & (0xfu << 22 | 1u << (26 + side))) RULE(!wired(b, side) && !b.chips[side].released);
    b.clocks = value;
}

// TLMM
inline uint32_t tlmm_read(void *c, uint32_t at) {
    Board &b = *static_cast<Board *>(c);
    if (damaged(b, TLMM)) return ONES;
    Pin *p = pin_at(b, (at - 0x100000) / 0x1000);
    RULE(at >= 0x100000 && p && at % 0x1000 <= 12);
    if (!p) return 0;
    // The main controller only pulls its interrupt low. The rear pin has no
    // pull, so that controller must drive both levels.
    const bool raised = p == &pin(b, MAIN, IRQ) ? b.chips[MAIN].iovdd && pull(*p) == 3
                                                : p == &pin(b, REAR, IRQ) && b.chips[REAR].released;
    const bool high = drives(*p) ? drives_high(*p) : raised && !p->driven_by_chip;
    switch (at % 0x1000) {
    case 0: return p->control;
    case 4: return (p->level & 2) | high;
    case 8: return p->interrupt;
    default: return p->status;
    }
}
inline void tlmm_write(void *c, uint32_t at, uint32_t value) {
    Board &b = *static_cast<Board *>(c);
    if (damaged(b, TLMM)) return;
    Pin *p = pin_at(b, (at - 0x100000) / 0x1000);
    RULE(at >= 0x100000 && p && at % 0x1000 <= 12);
    if (!p) return;
    switch (at % 0x1000) {
    case 0: p->control = value; break;
    case 4: p->level = value; break;
    case 8:
        // Any change of the detector may latch a false edge.
        if ((value ^ p->interrupt) & 0x1e) p->status = 1;
        p->interrupt = value;
        break;
    default: p->status = 0;
    }
    settle(b);
}

// SPMI arbiter with the channels of PMIC 3. The first one belongs to the secure
// world and the last one serves the pin that supplies the rear display.
inline uint32_t pmic_read(void *c, uint32_t at) {
    static const uint32_t maps[] = {0x390, 0x390, 0x391}, owners[] = {2, 0, 0};
    Board &b = *static_cast<Board *>(c);
    if (damaged(b, PMIC)) return ONES;
    if (!at) return 0x80050000;
    if (at == 4) return 3;
    if (at == 8) return 0;
    if (at >= 0x3000 && at < 0x300c) return maps[(at - 0x3000) / 4];
    if (at >= 0x2a000 && at < 0x2a00c) return owners[(at - 0x2a000) / 4];
    if (at == 0xc0028) return b.pmic_status[0];
    if (at == 0xc0038) return b.pmic_result;
    RULE(at == 0x500208);
    return b.pmic_status[1];
}
inline void pmic_write(void *c, uint32_t at, uint32_t value) {
    Board &b = *static_cast<Board *>(c);
    const bool write = at >= 0x500000;
    if (damaged(b, PMIC)) {
        b.lost_command |= (at == 0xc0020 || at == 0x500200) && !b.pmic_status[write];
        return;
    }
    if (at == 0x500210) {
        b.pmic_data = value;
        return;
    }
    const unsigned reg = value >> 4 & 0xff;
    RULE((at == 0xc0020 && value == (1u << 27 | reg << 4)) || (at == 0x500200 && value == reg << 4));
    if (!write) b.pmic_result = b.pmic[reg];
    else {
        RULE(reg == 0x40 || reg == 0x41 || reg == 0x42 || (reg >= 0x44 && reg <= 0x46));
        b.pmic[reg] = uint8_t(b.pmic_data);
        // A new high level must come from the 1.2 V supply at low strength.
        if (pmic_high(b) && !b.chips[REAR].avdd) RULE(b.pmic[0x41] == 2 && b.pmic[0x45] == 1);
        settle(b, REAR);
    }
    b.pmic_status[write] = 1;
}

// The SMMU and the memory of the engines
enum : uint64_t { DMA_MEMORY = 0x8a0004000 };
// The first unused registers
enum { TOUCH_BANK = 4, TOUCH_SLOT = 1 };
inline bool word_at(void *c, uint64_t physical, uint64_t *value) {
    const Board &b = *static_cast<Board *>(c);
    if (physical < DMA_MEMORY || physical > DMA_MEMORY + sizeof(b.memory) - 8) return false;
    *value = 0;
    for (unsigned i = 0; i < 8; ++i) *value |= uint64_t(b.memory[physical - DMA_MEMORY + i]) << 8*i;
    return true;
}
inline void take(Board &b) { if (b.smmu.broken && !b.broken) b.broken = 10000 + b.smmu.broken; }
inline uint64_t translate(Board &b, uint64_t address, bool write, uint16_t stream = smmu::TOUCH) {
    const uint64_t physical = smmu::translate(b.smmu, stream, address, write);
    take(b);
    return physical;
}
inline int smmu_access(void *c, size_t at, uint64_t *out, const uint64_t *in, unsigned bytes) {
    Board &b = *static_cast<Board *>(c);
    if (damaged(b, SMMU)) {
        b.smmu.lost_flush |= in && at >= 0x80000 && at % 0x1000 == 0x610;
        if (out) *out = UINT64_MAX;
        return b.reports;
    }
    smmu::access(b.smmu, at, out, in, bytes);
    take(b);
    return 0;
}
inline int smmu_read(void *c, size_t at, uint32_t *out) {
    uint64_t value = 0;
    const int error = smmu_access(c, at, &value, nullptr, 4);
    *out = uint32_t(value);
    return error;
}
inline int smmu_read_wide(void *c, size_t at, uint64_t *out) { return smmu_access(c, at, out, nullptr, 8); }
inline int smmu_write(void *c, size_t at, uint32_t value) {
    const uint64_t wide = value;
    return smmu_access(c, at, nullptr, &wide, 4);
}
inline int smmu_write_wide(void *c, size_t at, uint64_t value) { return smmu_access(c, at, nullptr, &value, 8); }
inline int smmu_barrier(void *) { return 0; }

// Cache maintenance. A line that was written back and dropped reads as garbage
// until the CPU fetches it again.
inline size_t cached_at(Board &b, void *data, size_t bytes) {
    const size_t at = size_t(static_cast<uint8_t *>(data) - b.cached);
    RULE(at < sizeof(b.cached) && bytes && bytes <= sizeof(b.cached) - at);
    return at;
}
inline void clean(void *c, void *data, size_t bytes) {
    Board &b = *static_cast<Board *>(c);
    const size_t at = cached_at(b, data, bytes);
    for (size_t i = at; i < at + bytes; ++i) b.memory[i] = b.cached[i];
}
inline void clean_inval(void *c, void *data, size_t bytes) {
    Board &b = *static_cast<Board *>(c);
    const size_t at = cached_at(b, data, bytes);
    for (size_t i = at; i < at + bytes; ++i) { b.memory[i] = b.cached[i]; b.cached[i] = 0xa5; }
}
inline void inval(void *c, void *data, size_t bytes) {
    Board &b = *static_cast<Board *>(c);
    const size_t at = cached_at(b, data, bytes);
    for (size_t i = at; i < at + bytes; ++i) b.cached[i] = b.memory[i];
}
// The byte of memory behind a device address, or null. Any access outside the
// two buffers of this side is an error even if the SMMU lets it through.
inline uint8_t *reach(Board &b, unsigned side, uint64_t address, bool write) {
    const uint64_t physical = translate(b, address, write);
    if (!physical) return nullptr;
    const uint64_t first = DMA_MEMORY + 4096 * (2*side + write);
    if (physical < first || physical >= first + 4096) {
        RULE(false);
        return nullptr;
    }
    return &b.memory[physical - DMA_MEMORY];
}

// Serial engines
inline uint32_t wrapper_read(void *c, uint32_t at) {
    const Board::Port &port = *static_cast<Board::Port *>(c);
    Board &b = *port.board;
    if (damaged(b, SERIAL)) return ONES;
    RULE(clocked(b, port.side) && at == QUPV3_HW_VER_REG);
    return 4u << 28;
}
// Byte i that the controller sends in the current transfer
inline uint8_t sent_back(Board &b, unsigned side, unsigned i) {
    const Chip &chip = b.chips[side];
    const uint8_t *reply = nullptr;
    if (chip.address == 0x10014 && chip.length == 8 + sizeof(chip.version)) reply = chip.version;
    // The length comes first and is then read again with the rest.
    if (chip.address == 0x10070 && (chip.length == 8 + 2 || chip.length == 8u + chip.info[0] + 256u*chip.info[1]))
        reply = chip.info;
    if (chip.address == MAILBOX && chip.length == 8 + sizeof(chip.frame)) reply = chip.frame;
    if (b.fault == NONE) RULE(reply);
    return chip.absent || !wired(b, side) || !reply ? 0xff : i < 8 ? 0 : reply[i-8];
}
inline void receives(Board &b, unsigned side, uint8_t byte) {
    Chip &chip = b.chips[side];
    if (!b.hit && !chip.sent) RULE(byte == (chip.write_only ? 0xf0 : 0xf1));
    if (!b.hit && !chip.write_only && chip.sent >= 5 && chip.sent < 8) RULE(byte == 0xff);
    if (chip.sent && chip.sent < 5) chip.address = chip.address << 8 | byte;
    // The only write is the one-byte acknowledgement of a report.
    if (chip.write_only && chip.sent == 5) {
        RULE((b.hit || chip.length == 6) && chip.address == MAILBOX && !byte);
        chip.full = false;
        ++chip.acknowledged;
        edge(b, side, false);
    }
    ++chip.sent;
}
// A DMA transfer runs once every direction has its address and length.
inline void run(Board &b, unsigned side) {
    Chip &chip = b.chips[side];
    const auto address = [&](unsigned low) { return chip.se[low/4] | uint64_t(chip.se[low/4 + 1]) << 32; };
    chip.started = true;
    chip.ends = b.us + (chip.length * 8 + 14) / 15;
    if (!b.hit) RULE(chip.se[SE_DMA_TX_LEN/4] == chip.length && chip.se[SE_DMA_TX_ATTR/4] == 1 &&
                     (chip.write_only || chip.se[SE_DMA_RX_LEN/4] == chip.length));
    if (chip.hangs) return;
    // One translation per page, as its result cannot change in between
    const uint64_t out = address(SE_DMA_TX_PTR_L), in = address(SE_DMA_RX_PTR_L);
    uint8_t *at = nullptr;
    for (unsigned i = 0; i < chip.length && !chip.denied; ++i) {
        at = i && (out + i) % 4096 ? at + 1 : reach(b, side, out + i, false);
        chip.denied = !at;
        if (at) receives(b, side, *at);
    }
    for (unsigned i = 0; i < chip.length && !chip.write_only && !chip.denied; ++i) {
        at = i && (in + i) % 4096 ? at + 1 : reach(b, side, in + i, true);
        chip.denied = !at;
        if (at) *at = sent_back(b, side, i);
    }
    chip.read = chip.write_only ? 0 : chip.sent;
}
inline uint32_t serial_read(void *c, uint32_t at) {
    const Board::Port &port = *static_cast<Board::Port *>(c);
    Board &b = *port.board;
    Chip &chip = b.chips[port.side];
    if (damaged(b, SERIAL)) return ONES;
    RULE(clocked(b, port.side) && at < 0x1000);   // an unclocked access hangs the bus
    const unsigned available = chip.write_only ? 0 : chip.sent - chip.read;
    // The DMA status stays clear while the engine keeps its interrupts off.
    const bool ended = chip.dma && chip.active && chip.started && !chip.hangs && b.us >= chip.ends &&
                       (chip.se[SE_IRQ_EN/4] & 3) == 3;
    const uint32_t result = !ended ? 0 : chip.denied ? GENI_DMA_AHB_ERR : GENI_DMA_DONE | GENI_DMA_EOT;
    switch (at) {
    case GENI_FW_REVISION_RO: return (chip.wrong_protocol ? 2u : 1u) << 8;
    case GENI_IF_DISABLE_RO: return chip.no_fifo;
    case SE_DMA_TX_IRQ_STAT: return result;
    case SE_DMA_RX_IRQ_STAT: return chip.write_only ? 0 : result;
    case SE_DMA_TX_LEN_IN: return chip.sent;
    case SE_DMA_RX_LEN_IN: return chip.read;
    case SE_HW_PARAM_0: return 32u << 24 | 16u << 16;
    case SE_GENI_M_IRQ_STATUS:
        if (chip.cancelled) return GENI_M_CMD_CANCEL_DONE;
        if (!chip.active || !(chip.se[GENI_SER_M_CLK_CFG/4] >> 4) || chip.no_fifo || chip.dma) return 0;
        return (chip.sent < chip.length ? GENI_M_TX_FIFO_WATERMARK : 0) | (available ? GENI_M_RX_FIFO_WATERMARK : 0) |
               (chip.sent == chip.length ? GENI_M_CMD_DONE : 0);
    case SE_GENI_RX_FIFO_STATUS:
        return (available + 3) / 4 | (chip.sent == chip.length ? GENI_RX_LAST | (available % 4) << 28 : 0);
    case SE_GENI_RX_FIFOn: {
        uint32_t word = 0;
        for (unsigned i = 0; i < 4 && chip.read < chip.sent; ++i, ++chip.read)
            word |= uint32_t(sent_back(b, port.side, chip.read)) << 8*i;
        return word;
    }
    default: return chip.se[at % 0x1000 / 4];
    }
}
inline void serial_write(void *c, uint32_t at, uint32_t value) {
    const Board::Port &port = *static_cast<Board::Port *>(c);
    Board &b = *port.board;
    Chip &chip = b.chips[port.side];
    if (damaged(b, SERIAL)) return;
    RULE(clocked(b, port.side) && at < 0x1000);
    chip.se[at % 0x1000 / 4] = value;
    if (at == SE_GENI_M_CMD_CTRL_REG) { chip.cancelled = true; chip.active = false; }
    if (at == SE_GENI_M_IRQ_CLEAR) {
        chip.cancelled = false;
        if (value != ONES && value & GENI_M_CMD_DONE) chip.active = false;
    }
    // Before a transfer the driver clears what the last one left.
    if (at == SE_DMA_TX_IRQ_CLR && value == ONES && chip.dma) chip.active = false;
    if (at == SE_GENI_M_CMD0) {
        const uint32_t divider = chip.se[GENI_SER_M_CLK_CFG/4] >> 4, level = chip.se[SE_GENI_CLK_SEL/4] % 8;
        const bool slower = b.no_75_mhz >> port.side & 1;
        const uint32_t source = level_hz[level == 6 && slower ? 5 : level];
        const unsigned rail = rail_levels[b.mx < b.cx ? b.mx : b.cx];
        // Never talk to a controller that has not booted. The lower rail limits the source.
        RULE(booted(b, port.side) && wired(b, port.side));
        RULE(source <= (rail >= 128 ? 120000000 : rail >= 64 ? 75000000 : 60000000));
        if (divider) RULE(source / divider <= 15000000);
        // A start with a damaged access may settle for a slower rate.
        if (!b.hit)
            RULE(source / divider == (slower ? 14745600 : 15000000) && !chip.se[SE_SPI_CPHA/4] &&
                 !chip.se[SE_SPI_CPOL/4] && (chip.se[SE_GENI_DMA_MODE_EN/4] & 1) == chip.no_fifo &&
                 (chip.se[SE_IRQ_EN/4] & 15) == (chip.no_fifo ? 15 : 0));
        chip.write_only = value >> 27 == GENI_M_CMD_TX_ONLY;
        chip.length = chip.se[SE_SPI_TX_TRANS_LEN/4];
        chip.active = true;
        chip.dma = chip.se[SE_GENI_DMA_MODE_EN/4] & 1;
        chip.started = chip.denied = false;
        chip.se[SE_DMA_TX_LEN/4] = chip.se[SE_DMA_RX_LEN/4] = 0;
        chip.sent = chip.read = chip.address = 0;
        ++chip.transfers;
    }
    if (chip.active && chip.dma && !chip.started && chip.se[SE_DMA_TX_LEN/4] &&
        (chip.write_only || chip.se[SE_DMA_RX_LEN/4])) run(b, port.side);
    if (at != SE_GENI_TX_FIFOn || !chip.active || chip.no_fifo || chip.dma) return;
    for (unsigned i = 0; i < 4 && chip.sent < chip.length; ++i) receives(b, port.side, uint8_t(value >> 8*i));
}

// I2C engines. The kit tests check their setup in full. Every transfer ends at
// once unless the engine hangs.
enum : uint32_t { I2C_DONE = 1, I2C_ABORTED = 1u << 5, I2C_NO_ACK = 1u << 10 };
inline uint32_t i2c_read(void *c, uint32_t at) {
    Bus &bus = *static_cast<Bus *>(c);
    Board &b = *bus.board;
    if (damaged(b, SERIAL)) return ONES;
    RULE(clocked(bus) && at < 0x1000);   // an unclocked access hangs the bus of the SoC
    switch (at) {
    case 0x40: return bus.active || bus.busy;
    case 0x64: return bus.no_fifo;
    case 0x68: return (bus.wrong_protocol ? 1u : 3u) << 8;
    case 0x610: return bus.events;
    case 0x780: {
        uint32_t word = 0;
        for (unsigned i = 0; i < 4 && bus.taken < bus.filled; ++i) word |= uint32_t(bus.fifo[bus.taken++]) << 8*i;
        return word;
    }
    case 0x800: return bus.waiting;
    case 0x804: return (bus.filled - bus.taken + 3) / 4;
    case 0xe24: return 32u << 24 | 16u << 16;
    default: return bus.se[at % 0x1000 / 4];
    }
}
inline void i2c_write(void *c, uint32_t at, uint32_t value) {
    Bus &bus = *static_cast<Bus *>(c);
    Board &b = *bus.board;
    const auto &facts = i2c_facts[bus.index];
    if (damaged(b, SERIAL)) return;
    RULE(clocked(bus) && at < 0x1000 && !bus.busy);
    bus.se[at % 0x1000 / 4] = value;
    if (at == 0x618) bus.events &= ~value;
    if (at == 0x604 && !bus.deaf) {
        bus.active = false;
        bus.filled = bus.taken = bus.waiting = 0;
        bus.events |= I2C_ABORTED;
    }
    unsigned found = facts.count;
    if (at == 0x600) {
        bus.address = value >> 9 & 0x7f;
        bus.reading = value >> 27 == 2;
        ++bus.transfers;
        bus.sent = 0;
        // Never talk to a chip that has not booted.
        for (unsigned i = 0; i < facts.count; ++i) RULE(booted(b, bus.index, i));
        if (!b.hit)
            RULE(!bus.active && !bus.events && bus.filled == bus.taken && !bus.waiting && bus.connected &&
                 level_hz[bus.se[0x7c/4] % 8] == 19200000 && bus.se[0x48/4] == 0x21 && !bus.se[0xe1c/4]);
        bus.active = true;
    }
    if (!bus.active || (at != 0x600 && at != 0x700)) {
        if (at == 0x700) ++bus.waiting;
        return;
    }
    for (unsigned i = 0; i < facts.count; ++i)
        if (mdr_chip(facts.first + i)->address == bus.address) found = i;
    RULE(found < facts.count);
    if (bus.hangs || found == facts.count) return;
    Slave &slave = b.slaves[facts.first + found];
    if (at == 0x600 && slave.absent) {
        --slave.absent;
        bus.events |= I2C_NO_ACK;
    } else if (bus.reading) {
        const unsigned count = bus.se[0x270/4];
        const bool port = slave.device && slave.device->port && slave.pointer == slave.device->port;
        RULE(at == 0x600 && (b.hit || count == 1 || count == 2 || (port && count <= sizeof(bus.fifo))));
        bus.filled = bus.taken = 0;
        while (bus.filled < count && bus.filled < sizeof(bus.fifo)) {
            // The amplifiers have 16-bit registers.
            const unsigned index = port ? slave.pointer : bus.index ? slave.pointer + bus.filled
                                                                    : 2*slave.pointer + bus.filled;
            bus.fifo[bus.filled++] = slave.device ? slave.device->load(uint8_t(index)) : slave.registers[index & 255];
        }
    } else if (at == 0x700) {
        // Without a device nothing but the number of a register is written.
        const unsigned count = bus.se[0x26c/4];
        RULE(b.hit || (count && count <= (slave.device ? 65 : 1)));
        for (unsigned i = 0; i < 4 && bus.sent < count; ++i, ++bus.sent) {
            const uint8_t byte = uint8_t(value >> 8*i);
            if (!bus.sent) slave.pointer = byte;
            else if (slave.device) {
                slave.device->store(slave.pointer, byte);
                if (slave.pointer != slave.device->port) ++slave.pointer;
            }
        }
        if (bus.sent < count) return;
    } else {
        return;
    }
    bus.active = false;
    bus.events |= I2C_DONE;
}
inline void delay(void *c, unsigned us) { static_cast<Board::Port *>(c)->board->us += us; }
inline void pause(void *c) { static_cast<Board *>(c)->us += 10; }
inline void i2c_pause(void *c) { pause(static_cast<Bus *>(c)->board); }
inline void sleep(void *c, uint32_t us) { static_cast<Board *>(c)->us += us; }

// Controller replies
inline void put(uint8_t *p, unsigned value) { p[0] = uint8_t(value); p[1] = uint8_t(value >> 8); }
inline void sum(uint8_t *p, size_t n) {
    unsigned total = 0;
    for (size_t i = 0; i < n-2; ++i) total += p[i];
    put(p+n-2, total);
}
struct Finger { unsigned id, x, y; };
inline void report(Board &b, unsigned side, const Finger *fingers, unsigned count) {
    Chip &c = b.chips[side];
    for (uint8_t &byte : c.frame) byte = 0;
    c.frame[0] = 0x80;
    c.frame[2] = uint8_t(count);
    sum(c.frame, 8);
    for (unsigned i = 0; i < count; ++i) {
        uint8_t *p = c.frame + 8 + 8*i;
        p[0] = uint8_t(fingers[i].id << 4 | 2);
        put(p+2, fingers[i].x); put(p+4, fingers[i].y); put(p+6, 11);
    }
    if (count) sum(c.frame + 8, 8*count + 2);
    c.full = true;
    edge(b, side, true);
}
// The two layouts of the information about a controller. The vendor driver of the main one
// reads both and that of the rear one only the second. Returns the touch fields.
inline uint8_t *records(uint8_t *info) {
    static const struct { uint8_t bytes, type; } parts[] = {{20, 0}, {12, 20}, {28, 120}, {24, 160}, {32, 230}};
    uint8_t *p = info + 12, *touch = nullptr;
    info[3] = 2;
    for (const auto &part : parts) {
        p[0] = part.bytes; p[2] = uint8_t(part.type << 4); p[3] = uint8_t(part.type >> 4);
        if (part.type == 160) touch = p + 4 + 7;
        p += part.bytes;
    }
    put(info, unsigned(p + 2 - info));
    return touch;
}
inline uint8_t *lists(uint8_t *info) {
    static const uint8_t counts[] = {2, 3, 1, 1, 0};
    uint8_t *p = info + 32;
    info[3] = 1;
    for (uint8_t count : counts) { *p = count; p += 1 + 2*count; }
    put(info, unsigned(p + 142 + 2 - info));
    return p + 44;
}
inline void identity(Board &b) {
    static const struct { char product[8]; uint8_t version[4]; } firmware[SIDES] = MDR_GOODIX_IDENTITIES;
    for (unsigned side = 0; side < SIDES; ++side) {
        Chip &c = b.chips[side];
        for (uint8_t &byte : c.version) byte = 0;
        for (uint8_t &byte : c.info) byte = 0;
        const auto &runs = firmware[c.foreign != side];
        for (unsigned i = 0; i < 8; ++i) c.version[10+i] = uint8_t(runs.product[i]);
        for (unsigned i = 0; i < 4; ++i) c.version[18+i] = runs.version[i];
        c.version[23] = SENSOR;
        sum(c.version, 28);
        uint8_t *p = side ? lists(c.info) : records(c.info);
        put(p, MAILBOX & 0xffff); put(p+2, MAILBOX >> 16);
        put(p+4, 8); put(p+6, 8);
        sum(c.info, c.info[0] + 256u*c.info[1]);
    }
    // Wrong parts: a neighbour of the TFA986x and swapped bytes. For the motor
    // the older family, the AW86937S and a part that failed its factory test.
    static const uint8_t amps[3][2] = {{0x0a, 0x66}, {0x0a, 0x65}, {0x66, 0x0a}};
    for (unsigned i = 0; i < SLAVES; ++i) {
        Slave &slave = b.slaves[i];
        for (uint8_t &byte : slave.registers) byte = 0;
        if (i < AMPS) {
            slave.registers[6] = amps[slave.foreign % 3][0];
            slave.registers[7] = amps[slave.foreign % 3][1];
        } else {
            slave.registers[0x00] = slave.foreign == 1 ? 0x87 : 0x83;
            slave.registers[0x57] = 0x93;
            slave.registers[0x58] = slave.foreign == 2 ? 0x71 : 0x81;
            slave.registers[0x67] = slave.foreign == 3 ? 0x7f : 0x80;
        }
    }
}

// The firmware either left a part off or running. One bit per side, then one for
// the amplifiers, one for their supply alone and one for the motor.
enum { AMPS_RUN = 4, SUPPLY_RUNS = 8, MOTOR_RUNS = 16 };
inline void reset(Board &b, unsigned running) {
    b.fault = NONE;
    b.broken_clock = -1;
    b.us = 1000000;
    b.mx = HIGHEST_MX;
    b.cx = HIGHEST_CX;
    b.mx_needed = b.cx_needed = 1;
    b.clocks = 1u << 3 | 1u << 28;
    b.pmic[0x04] = 0x10;
    b.pmic[0x05] = 0x15;
    b.pmic[0x42] = 4;
    b.pmic[0x46] = 0x80;
    for (unsigned i = 0; i < PINS; ++i) b.pins[i] = {i <= SYNC && i % SIDE_PINS != RESET, 0, 0xe2, 0, false};
    if (running & (AMPS_RUN | SUPPLY_RUNS)) {
        b.l15b = true;
        b.amp_volts = 1800;
        b.amp_mode = 5;
    }
    for (unsigned i = 0; i < BUSES; ++i) {
        const auto &facts = i2c_facts[i];
        Bus &bus = b.buses[i];
        bus.board = &b;
        bus.index = i;
        bus.clocks = 1u << 4 | 1u << 28;
        if (running & (i ? MOTOR_RUNS : AMPS_RUN)) {
            bus.voted = bus.connected = true;
            bus.clocks |= facts.shared | facts.own;
            bus.events = I2C_DONE;
            b.pins[facts.sda].control = b.pins[facts.sda + 1].control = 1u << 13 | 1u << 2 | 3;
            for (unsigned k = 0; k < facts.count; ++k) {
                b.pins[(i ? MOTOR_RESET : AMP_RESET) + k] = {1u << 9 | (facts.milliamps/2 - 1) << 6, 2, 0xe2, 0, false};
                b.slaves[facts.first + k].released = true;
            }
        }
        bus.inherited = bus.clocks;
    }
    if (running & AMPS_RUN)
        for (unsigned i : speaker_pins) {
            b.pins[i].control = 1u << 9 | (i == COMPANION ? 0 : 3);
            b.pins[i].level = 2;
        }
    for (unsigned side = 0; side < SIDES; ++side) {
        b.ports[side] = {&b, side};
        for (unsigned i = 0; i < 4; ++i) pin(b, side, i).control |= 1u << 11;
        if (!(running >> side & 1)) continue;
        Chip &c = b.chips[side];
        c.iovdd = c.avdd = c.released = true;
        b.bus = 1;
        b.clocks |= 0xfu << 22 | 1u << (26 + side);
        for (unsigned i = 0; i < 4; ++i)
            pin(b, side, i).control = 1u << 11 | 1u << 12 | (i || side ? 2u : 1u) << 6 | 1u << 2 | 1;
        pin(b, side, RESET).control = 1u << 9 | 2u << 6;
        pin(b, side, RESET).level = 2;
        pin(b, side, IRQ).control = side ? 0 : 3;
        pin(b, side, IRQ).interrupt = 0xe2 | 1u << 4 | 2u << 2 | 1;
    }
    if (running & 1) {
        b.l10b = true;
        b.volts = 1800;
        b.mode = 5;
        b.pins[SYNC].control = 1u << 9 | 3;
        b.pins[AVDD].control = 1u << 9;
        b.pins[SYNC].level = b.pins[AVDD].level = 2;
    }
    if (running & 2) {
        b.pins[IOVDD].control = 1u << 9;
        b.pins[IOVDD].level = 2;
        // The vendor tree lets this pin follow its neighbour, inverted.
        b.pmic[0x40] = 1;
        b.pmic[0x41] = 2;
        b.pmic[0x44] = 0x81;
    }
    b.inherited = b.clocks;
    smmu::reset(b.smmu);
    b.smmu.memory = &b;
    b.smmu.word = word_at;
    for (uint8_t &byte : b.cached) byte = 0xcc;
    for (uint8_t &byte : b.memory) byte = 0xdd;
    for (unsigned side = 0; side < SIDES; ++side) b.chips[side].no_fifo = b.reserved >> side & 1;
    identity(b);
}
inline void repair(Board &b) {
    b.smmu.stuck = b.reports = false;
    b.fault = NONE;
    b.broken_clock = -1;
    b.silent_vote = 0;
    b.no_rate = b.no_19_mhz = false;
    for (Chip &c : b.chips) c.absent = c.foreign = c.wrong_protocol = c.no_fifo = c.hangs = false;
    for (unsigned side = 0; side < SIDES; ++side) b.chips[side].no_fifo = b.reserved >> side & 1;
    for (Slave &slave : b.slaves) slave.absent = slave.foreign = 0;
    for (Bus &bus : b.buses) {
        bus.wrong_protocol = bus.no_fifo = bus.busy = bus.hangs = bus.deaf = false;
    }
    for (bool &dead : b.dead) dead = false;
    for (unsigned i = 0; i < 3; ++i) if (b.sets[i].late) complete(b, i);
    identity(b);
}
#undef RULE

// Command database with the levels, both supplies and every bandwidth vote
struct Database { uint8_t bytes[1024]; size_t size; };
inline void row(uint8_t *p, const char *name, uint32_t address, unsigned aux, unsigned at) {
    for (unsigned i = 0; i < 8 && name[i]; ++i) p[i] = uint8_t(name[i]);
    put(p+16, address & 0xffff); put(p+18, address >> 16);
    put(p+20, aux); put(p+22, at);
}
inline void database(Database &db) {
    static const struct { const char *name; uint32_t address; } votes[] = {
        {"SN0", SHARED}, {"SN2", SHARED + 4}, {"SN3", SHARED + 8}, {"SH0", SHARED + 12}, {"SH1", SHARED + 16},
        {"MC0", SHARED + 20}, {"MM0", SHARED + 24}, {"MM1", SHARED + 28}, {"CN0", SHARED + 32}, {"CN1", SHARED + 36},
        {"LP0", SHARED + 40}, {"CO0", SHARED + 44}, {"CE0", SHARED + 48}, {"QUP1", QUP1}, {"QUP2", QUP2},
        {"QUP3", 0x50054}, {"QUP4", QUP4}};
    enum { HEADER = 144, ROW = 24, VOTES = sizeof(votes) / sizeof(*votes), LEVELS = 2*ROW, SUPPLIES = LEVELS + 128,
           BANDWIDTH = SUPPLIES + 2*ROW, SCALES = BANDWIDTH + VOTES*ROW };
    db = {};
    uint8_t *p = db.bytes;
    p[0] = 1; p[4] = 0xdb; p[5] = 0x30; p[6] = 0x03; p[7] = 0x0c;
    const unsigned heads[] = {0, SUPPLIES, BANDWIDTH}, data[] = {LEVELS, BANDWIDTH, SCALES}, count[] = {2, 2, VOTES};
    for (unsigned i = 0; i < 3; ++i) {
        put(p+8+16*i, 3+i); put(p+10+16*i, heads[i]); put(p+12+16*i, data[i]); put(p+14+16*i, count[i]);
    }
    p += HEADER;
    row(p, "cx.lvl", CX, 64, 0);
    row(p + ROW, "mx.lvl", MX, 64, 64);
    for (unsigned i = 0; i <= HIGHEST_CX; ++i) put(p + LEVELS + 2*i, rail_levels[i]);
    for (unsigned i = 0; i <= HIGHEST_MX; ++i) put(p + LEVELS + 64 + 2*i, rail_levels[i]);
    row(p + SUPPLIES, "L10B_E0", L10B, 0, 0);
    row(p + SUPPLIES + ROW, "L15B_E0", L15B, 0, 0);
    for (unsigned i = 0; i < VOTES; ++i) row(p + BANDWIDTH + ROW*i, votes[i].name, votes[i].address, 8, 0);
    put(p + SCALES, 1000);   // one unit for all
    put(p + SCALES + 4, 4);
    db.size = HEADER + SCALES + 8;
}

struct Setup {
    Board board;
    Database db;
    ArtRsc rsc;
    ArtSpmi spmi;
    MdrSupplyOwner supply_owner;
    MdrSupply supply;
    geni_spi spi[SIDES];
    MdrSmmu smmu;
    MdrTouchDmaOwner dma_owner;
    MdrTouchDma dma;
    MdrTouchOwner owner;
    MdrTouchPower power;
    MdrChipBusOwner i2c_owner[BUSES];
    MdrChipBus i2c[BUSES];
};
// Floors release the votes that are shared with the firmware.
inline bool prepare(Setup &s, unsigned running, uint32_t mx_floor = 0, uint32_t cx_floor = 0, unsigned reserved = 0,
                    bool dma = true) {
    s = {};
    Board &b = s.board;
    b.reserved = reserved;
    reset(b, running);
    database(s.db);
    const ArtIo rsc = {&b, rsc_read, rsc_write, pause, 3}, gcc = {&b, gcc_read, gcc_write, pause, 2000},
                   pmic = {&b, pmic_read, pmic_write, pause, 3};
    for (unsigned side = 0; side < SIDES; ++side) {
        s.spi[side].se = {&b.ports[side], serial_read, serial_write, delay};
        s.spi[side].wrapper = {&b.ports[side], wrapper_read, nullptr, nullptr};
        s.spi[side].poll_limit = 200;
    }
    s.supply_owner = {&s.rsc, &s.spmi, {gcc}, {&b, tlmm_read, tlmm_write, pause, 3}, s.db.bytes, s.db.size, sleep, &b};
    s.owner = {&s.supply, {&s.spi[0], &s.spi[1]}, reserved ? &s.dma : nullptr};
    s.dma_owner = {&s.smmu, b.cached, DMA_MEMORY, clean, clean_inval, inval, &b};
    const ArmSmmu4KIo io = {&b, 0x100000, smmu_read, smmu_read_wide, smmu_write, smmu_write_wide, smmu_barrier};
    uint64_t tables;
    if (reserved && !(mdr_smmu_open(&s.smmu, &io) && mdr_smmu_keep(&s.smmu, MDR_SMMU_UFS, &tables) &&
                      mdr_smmu_keep(&s.smmu, MDR_SMMU_DISPLAY, &tables))) return false;
    if (reserved && dma && !mdr_touch_dma_open(&s.dma, &s.dma_owner)) return false;
    for (unsigned i = 0; i < BUSES; ++i)
        s.i2c_owner[i] = {&s.supply, {&b.buses[i], i2c_read, i2c_write, i2c_pause, 4}};
    return art_rsc_open(&s.rsc, &rsc) == ART_RSC_OK && art_spmi_open(&s.spmi, &pmic) &&
           mdr_supply_open(&s.supply, &s.supply_owner) && mdr_touch_power_open(&s.power, &s.owner) &&
           mdr_chips_open(&s.i2c[SPEAKERS], SPEAKERS, &s.i2c_owner[SPEAKERS]) &&
           mdr_chips_open(&s.i2c[MOTOR], MOTOR, &s.i2c_owner[MOTOR]) &&
           ((!mx_floor && !cx_floor) || mdr_supply_release(&s.supply, mx_floor, cx_floor));
}
// The owner of the SMMU takes the faults that were recorded.
inline bool take_faults(Setup &s) {
    if (!s.smmu.slots) return true;
    MdrSmmuFault fault = {};
    for (unsigned i = 0; i < 4; ++i)
        if (!mdr_smmu_take_fault(&s.smmu, &fault) || !fault.status) break;
    return !fault.status;
}
inline unsigned turn(unsigned side) { return side ? MDR_CW : MDR_NATIVE; }
inline MdrTouchProfile session(unsigned side, uint64_t generation) {
    return {generation, MDR_MAIN_SCREEN + side, {MAILBOX, uint16_t(turn(side)), SENSOR}};
}
inline bool on(Setup &s, unsigned side) {
    const MdrTouchProfile profile = session(side, 1);
    return mdr_touch_power_on(&s.power, &profile);
}
inline bool off(Setup &s, unsigned side) { return mdr_touch_power_off(&s.power, MDR_MAIN_SCREEN + side); }

}  // namespace powerboard
