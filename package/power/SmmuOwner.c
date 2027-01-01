// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

#include "power/SmmuOwner.h"

enum { PAGE = 4096, BYTES = 0x100000, POLLS = 1 << 16 };
// Global registers. A stream matches one register and takes the route beside it.
enum { CONTROL = 0, ID0 = 0x20, ID1 = 0x24, FAULT_ADDRESS = 0x40, FAULT = 0x48, SYNDROME = 0x50, SOURCE = 0x54,
       MATCH = 0x800, ROUTE = 0xc00, TYPE = 0x1000, BANK_SOURCE = 0x1400, WIDTH = 0x1800 };
enum { TRANSLATE, BYPASS, FAULTING };         // kinds of a route
enum { REPORT = 6, REPORT_UNMATCHED = 1 << 10 };  // bits of CONTROL
// Registers of a context bank
enum { BANK_ROOT = 0x20, BANK_FAULT = 0x58, BANK_ADDRESS = 0x60, BANK_SYNDROME = 0x68 };
enum { FREE, LEFT, MAPPED, LOST };
#define GIB (UINT64_C(1) << 30)
#define LIMIT (UINT64_C(1) << 36)
// Never executed, not global, accessed, inner shareable, user, write-back, a block
#define DRAM_BLOCK (UINT64_C(3) << 53 | 1 << 11 | 1 << 10 | 3 << 8 | 1 << 6 | 1 << 2 | 1)

// The identities agree with the iommus properties of the vendor tree. A masked
// bit gives a client its second stream.
static const struct { uint16_t id, mask; } clients[MDR_SMMU_CLIENTS] = {
    [MDR_SMMU_UFS] = {0x60, 0}, [MDR_SMMU_DISPLAY] = {0x400, 2}, [MDR_SMMU_TOUCH] = {0x123, 0},
    [MDR_SMMU_PCIE] = {0x1000, 1}, [MDR_SMMU_CAMERA] = {0x1800, 0}, [MDR_SMMU_USB] = {0x40, 0}};

// An unpowered block reads as all ones. No register used here has that value.
static bool get(const struct MdrSmmu *s, size_t at, uint32_t *value)
{
    return !s->io.read32(s->io.cookie, at, value) && *value != UINT32_MAX;
}

static bool get_wide(const struct MdrSmmu *s, size_t at, uint64_t *value)
{
    return !s->io.read64(s->io.cookie, at, value) && *value != UINT64_MAX;
}

static bool put(const struct MdrSmmu *s, size_t at, uint32_t value)
{
    uint32_t now;
    return !s->io.write32(s->io.cookie, at, value) && !s->io.barrier(s->io.cookie) && get(s, at, &now) && now == value;
}

static size_t bank_at(const struct MdrSmmu *s, unsigned bank) { return s->contexts + bank * (size_t)PAGE; }
static unsigned kind(uint32_t route) { return route >> 16 & 3; }
static void mark(uint32_t set[8], unsigned i) { set[i / 32] |= 1u << i % 32; }

// Read what routes the streams of a client. A count of 0 means nothing.
static bool find(const struct MdrSmmu *s, unsigned client, struct MdrSmmuLeft *out)
{
    *out = (struct MdrSmmuLeft){0};
    for (unsigned slot = 0; slot < s->slots; ++slot) {
        uint32_t match, route;
        if (!get(s, MATCH + 4*slot, &match)) return false;
        if (!(match >> 31) || ((match ^ clients[client].id) & 0x7fff & ~(match >> 16) & ~clients[client].mask))
            continue;
        if (!get(s, ROUTE + 4*slot, &route)) return false;
        // A stream that matches twice has no defined route. Two streams of one
        // client must share theirs.
        if (out->count == 2 || (out->count && (route != out->route ||
            !((match ^ out->match[0]) & 0x7fff & ~(match >> 16) & ~(out->match[0] >> 16))))) return false;
        out->slot[out->count] = slot;
        out->match[out->count++] = match;
        out->route = route;
    }
    // A single match may leave out the second stream. Two different ones cover both.
    if (out->count == 1 && clients[client].mask & ~(out->match[0] >> 16)) return false;
    if (!out->count || kind(out->route) != TRANSLATE) return true;
    const unsigned bank = out->route & 255;
    return bank < s->banks && get(s, TYPE + 4*bank, &out->type) && get(s, WIDTH + 4*bank, &out->width) &&
           get(s, bank_at(s, bank), &out->control) && get_wide(s, bank_at(s, bank) + BANK_ROOT, &out->root);
}

// Whether the route leads anywhere, and through which tables
static bool usable(const struct MdrSmmuLeft *left, uint64_t *tables)
{
    *tables = 0;
    if (kind(left->route) == BYPASS) return true;
    // Stage 1 only, and no type was read if nothing routes the client. With its
    // translation off, addresses pass unchanged.
    if ((left->type >> 16 & 3) != 1) return false;
    if (!(left->control & 1)) return true;
    *tables = left->root & UINT64_C(0xfffffffff000);
    return left->width & 1 && *tables;
}

bool mdr_smmu_open(struct MdrSmmu *s, const ArmSmmu4KIo *io)
{
    if (!s || s->slots || !io || io->register_bytes != BYTES || !io->read32 || !io->read64 || !io->write32 ||
        !io->write64 || !io->barrier) return false;
    s->io = *io;
    uint32_t id0, id1, control;
    if (!get(s, ID0, &id0) || !get(s, ID1, &id1) || !get(s, CONTROL, &control)) return false;
    // Stream matching without extended IDs, register pages of 4 KiB and clients on
    if (!(id0 >> 27 & 1) || id0 >> 8 & 1 || !(id0 & 255) || id1 >> 31 || control & 9) return false;
    s->first = id1 >> 16 & 255;
    s->banks = id1 & 255;
    s->contexts = ((size_t)2 << (id1 >> 28 & 7)) * PAGE;
    if (s->first >= s->banks || bank_at(s, s->banks) > BYTES) return false;
    struct MdrSmmu found = *s;
    found.slots = id0 & 255;
    if (!(control & REPORT_UNMATCHED))
        for (unsigned client = MDR_SMMU_UFS; client <= MDR_SMMU_DISPLAY; ++client) {
            struct MdrSmmuLeft left;
            uint64_t tables;
            if (!find(&found, client, &left) || !usable(&left, &tables)) return false;
        }
    const uint32_t wanted = control | REPORT | REPORT_UNMATCHED;
    if (control != wanted && !put(s, CONTROL, wanted)) return false;
    s->slots = found.slots;
    return true;
}

bool mdr_smmu_keep(struct MdrSmmu *s, unsigned client, uint64_t *tables)
{
    if (!s || client >= MDR_SMMU_CLIENTS || !tables) return false;
    struct MdrSmmuRoute *r = &s->routes[client];
    struct MdrSmmuLeft left;
    if (r->state != FREE || !find(s, client, &left) || !usable(&left, tables)) return false;
    r->left = left;
    r->state = LEFT;
    return true;
}

// Collect the context banks that cannot be used. The stock kernel takes the
// lowest free bank and uses its number as the ASID. A number that another bank
// already has as its ASID is therefore left out as well.
static bool survey(const struct MdrSmmu *s, uint32_t used[8])
{
    for (unsigned i = 0; i < 8; ++i) used[i] = s->tried[i];
    for (unsigned slot = 0; slot < s->slots; ++slot) {
        uint32_t match, route;
        if (!get(s, MATCH + 4*slot, &match) || (match >> 31 && !get(s, ROUTE + 4*slot, &route))) return false;
        if (match >> 31 && kind(route) == TRANSLATE) mark(used, route & 255);
    }
    for (unsigned bank = 0; bank < s->banks; ++bank) {
        uint32_t control;
        if (!get(s, bank_at(s, bank), &control)) return false;
        if (!(control & 1)) continue;
        mark(used, bank);
        for (unsigned i = 0; i < 2; ++i) {
            uint64_t root;
            if (!get_wide(s, bank_at(s, bank) + BANK_ROOT + 8*i, &root)) return false;
            if (root >> 48 < 256) mark(used, (unsigned)(root >> 48));
        }
    }
    return true;
}

// Give a client the finished tables.
static bool route(struct MdrSmmu *s, unsigned client)
{
    struct MdrSmmuRoute *r = &s->routes[client];
    ArmSmmu4KStream streams[2];
    const unsigned wanted = clients[client].mask ? 2 : 1;
    unsigned count = 0;
    for (unsigned slot = 0; slot < s->slots && count < wanted; ++slot) {
        uint32_t match;
        if (!get(s, MATCH + 4*slot, &match)) return false;
        // An unused register may still have any route. Let it fault before it matches.
        if (match >> 31 || !put(s, ROUTE + 4*slot, FAULTING << 16)) continue;
        streams[count] = (ArmSmmu4KStream){slot, (uint16_t)(clients[client].id | (count ? clients[client].mask : 0))};
        ++count;
    }
    uint32_t used[8];
    if (count < wanted || !survey(s, used)) return false;
    for (unsigned bank = s->first; bank < s->banks; ++bank) {
        if (used[bank / 32] >> bank % 32 & 1) continue;
        ArmSmmu4KStreamResult route;
        if (ArmSmmu4KCheckFaultedStreams(&s->io, streams, count, bank, &route)) return false;
        r->translation = (ArmSmmu4KContextConfig){.lower = &r->map, .lower_tables = &r->tables, .asid = bank};
        r->state = LOST;
        mark(s->tried, bank);
        ArmSmmu4KProgramResult context;
        if (!ArmSmmu4KProgramDisabledContext(&s->io, bank, &r->translation, POLLS, &context)) {
            if (ArmSmmu4KAttachStreams(&s->io, &r->streams, streams, count, bank, &r->translation, &route))
                return false;
            r->state = MAPPED;
            return true;
        }
        if (context.must_retain_tables) return false;
        // The hypervisor may keep a bank. It is off and forgot the tables, so try the next one.
        r->state = FREE;
    }
    return false;
}

static bool complete(const struct MdrSmmu *s, unsigned client, const struct MdrSmmuPages *p)
{
    return s && client < MDR_SMMU_CLIENTS && p && p->ranges && p->tables && !((uintptr_t)p->tables % PAGE) &&
           p->clean && s->routes[client].state == FREE;
}

bool mdr_smmu_map(struct MdrSmmu *s, unsigned client, const struct MdrSmmuPages *p)
{
    if (client == MDR_SMMU_USB || !complete(s, client, p)) return false;
    struct MdrSmmuRoute *r = &s->routes[client];
    r->map = (ArmSmmu4KConfig){32, 36, p->tables_physical, 0};
    for (size_t i = 0; i < p->count; ++i) r->map.leaf_budget += (size_t)(p->ranges[i].bytes / PAGE);
    if (ArmSmmu4KBuild(&r->map, p->ranges, p->count, p->tables, p->table_pages, &r->tables)) return false;
    p->clean(p->context, p->tables, r->tables.table_pages * PAGE);
    return route(s, client);
}

// One entry of the first level stands for each GiB. The shared kit only builds
// tables that end in pages.
bool mdr_smmu_map_memory(struct MdrSmmu *s, const struct MdrSmmuPages *p)
{
    if (!complete(s, MDR_SMMU_USB, p) || !p->count || !p->table_pages || p->tables_physical % PAGE ||
        p->tables_physical >= LIMIT) return false;
    uint64_t end = 0;
    for (size_t i = 0; i < p->count; ++i) {
        const ArmSmmu4KRange *range = &p->ranges[i];
        if (!range->bytes || (range->iova | range->bytes) % GIB || range->iova != range->physical ||
            range->iova < end || range->iova >= LIMIT || range->bytes > LIMIT - range->iova ||
            range->permissions != (ArmSmmu4KRead | ArmSmmu4KWrite) || range->writeback != 1 ||
            range->shareability != 3) return false;
        end = range->iova + range->bytes;
    }
    for (unsigned i = 0; i < PAGE/8; ++i) p->tables[i] = 0;
    for (size_t i = 0; i < p->count; ++i)
        for (uint64_t at = 0; at < p->ranges[i].bytes; at += GIB)
            p->tables[(p->ranges[i].iova + at) / GIB] = (p->ranges[i].physical + at) | DRAM_BLOCK;
    p->clean(p->context, p->tables, PAGE);
    struct MdrSmmuRoute *r = &s->routes[MDR_SMMU_USB];
    r->map = (ArmSmmu4KConfig){36, 36, p->tables_physical, 0};
    r->tables = (ArmSmmu4KResult){.root_physical = p->tables_physical, .mair = 0xff44, .table_pages = 1,
                                  .start_level = 1};
    return route(s, MDR_SMMU_USB);
}

bool mdr_smmu_check(const struct MdrSmmu *s, unsigned client)
{
    if (!s || client >= MDR_SMMU_CLIENTS) return false;
    const struct MdrSmmuRoute *r = &s->routes[client];
    ArmSmmu4KStreamResult route;
    if (r->state == MAPPED) return !ArmSmmu4KObserveStreams(&s->io, &r->streams, &r->translation, &route);
    struct MdrSmmuLeft now;
    const struct MdrSmmuLeft *then = &r->left;
    return r->state == LEFT && find(s, client, &now) && now.slot[0] == then->slot[0] && now.slot[1] == then->slot[1] &&
           now.match[0] == then->match[0] && now.match[1] == then->match[1] && now.route == then->route &&
           now.type == then->type && now.width == then->width && now.control == then->control &&
           now.root == then->root;
}

bool mdr_smmu_take_fault(struct MdrSmmu *s, struct MdrSmmuFault *out)
{
    if (!s || !s->slots || !out) return false;
    *out = (struct MdrSmmuFault){.client = MDR_SMMU_CLIENTS};
    uint32_t status, source;
    if (!get(s, FAULT, &status)) return false;
    size_t clear = FAULT;
    if (status) {
        if (!get(s, SYNDROME, &out->syndrome) || !get(s, SOURCE, &source) ||
            !get_wide(s, FAULT_ADDRESS, &out->address)) return false;
    } else {
        for (unsigned client = 0; client < MDR_SMMU_CLIENTS && !status; ++client) {
            if (s->routes[client].state != MAPPED) continue;
            const unsigned bank = s->routes[client].streams.bank;
            const size_t at = bank_at(s, bank);
            if (!get(s, at + BANK_FAULT, &status)) return false;
            // The remaining bits describe the table format.
            status &= 0xc00001fe;
            if (!status) continue;
            if (!get(s, at + BANK_SYNDROME, &out->syndrome) || !get(s, BANK_SOURCE + 4*bank, &source) ||
                !get_wide(s, at + BANK_ADDRESS, &out->address)) return false;
            out->client = client;
            clear = at + BANK_FAULT;
        }
        if (!status) return true;
    }
    if (s->io.write32(s->io.cookie, clear, status) || s->io.barrier(s->io.cookie)) return false;
    out->status = status;
    out->stream = (uint16_t)source;
    return true;
}
