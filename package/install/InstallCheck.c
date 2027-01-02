// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

#include "install/InstallCheck.h"
#include "links/FileMap.h"

enum {
    LEAST_BATTERY = 50,               // percent. Writing a large disk takes long.
    SHARE = 15,                       // percent of the data partition that stay free, a first value
    FILE_BLOCK = 4096                 // of F2FS
};

// First values. In the worst case every section of the largest disk is an extent of its own.
const uint64_t mdr_install_sizes[MDR_INSTALL_SIZES] = {64ull << 30, 128ull << 30, 256ull << 30, 512ull << 30};
_Static_assert((512ull << 30) / MDR_F2FS_SEGMENT <= MDR_FILE_EXTENTS, "a map takes all of them");

// Sources of these releases were compared with this port. That does not say that iOS was started on them.
static const struct Model {
    const char *device, *release;
    uint16_t capacities[3];           // GB, as sold
} models[] = {
    {"madrid", "OS4.0.37.0.XEOCNXM", {256, 512, 1024}},
};

// The partitions that the design needs, in pairs for the slots
enum { USERDATA, SUPER, METADATA, MISC, PAIRS, NAMES = PAIRS + 6 };
static const char *const names[NAMES] = {
    "userdata", "super", "metadata", "misc", "vbmeta_a", "vbmeta_b", "boot_a", "boot_b", "recovery_a", "recovery_b"};
enum { RECOVERY_A = NAMES - 2 };

struct Layout {
    struct MdrInstallResult *result;
    uint64_t bytes[NAMES], total;     // total is that of all units
    uint32_t found[NAMES], data_block;
};

static bool same(const char *a, const char *b)
{
    if (!a || !b) return false;
    while (*a && *a == *b) ++a, ++b;
    return *a == *b;
}

static bool visit(void *context, const struct MdrPartitionTable *table, enum MdrTableFault fault)
{
    struct Layout *l = context;
    const uint32_t block = table->unit.block_bytes;
    if (fault) {
        l->result->problems |= MDR_INSTALL_TABLE;
        l->result->unit = table->unit.number;
        l->result->fault = fault;
        return false;
    }
    l->total += table->unit.blocks * block;
    for (unsigned i = 0; i < NAMES; ++i) {
        for (uint32_t k = 0; k < table->count; ++k) {
            if (!mdr_partition_named(&table->list[k], names[i])) continue;
            ++l->found[i];
            l->bytes[i] = table->list[k].blocks * block;
            if (i == USERDATA) l->data_block = block;
        }
    }
    return true;
}

static const char *wrong_partition(const struct Layout *l, const struct MdrInstallFacts *f)
{
    for (unsigned i = 0; i < NAMES; ++i) if (l->found[i] != 1) return names[i];
    for (unsigned i = PAIRS; i < NAMES; i += 2) if (l->bytes[i] != l->bytes[i + 1]) return names[i + 1];
    if (!f->entry_bytes || f->entry_bytes > l->bytes[RECOVERY_A]) return names[RECOVERY_A];
    // The blocks of the file have to be whole blocks of the unit.
    return l->bytes[USERDATA] != f->data_bytes || FILE_BLOCK % l->data_block ? names[USERDATA] : NULL;
}

// A disk of 256 GB has somewhat less or up to 256 GiB.
static bool is_capacity(uint64_t bytes, uint16_t sold)
{
    return sold && bytes >= sold * 900000000ull && bytes <= (uint64_t)sold << 30;
}

static uint32_t check_model(const struct MdrInstallFacts *f, const struct Layout *l)
{
    uint32_t problem = MDR_INSTALL_DEVICE;
    for (unsigned i = 0; i < sizeof(models) / sizeof(*models); ++i) {
        const struct Model *m = &models[i];
        if (!same(f->device, m->device)) continue;
        problem = MDR_INSTALL_RELEASE;
        if (!same(f->release, m->release)) continue;
        for (unsigned k = 0; k < sizeof(m->capacities) / sizeof(*m->capacities); ++k)
            if (is_capacity(l->total, m->capacities[k])) return 0;
        return MDR_INSTALL_CAPACITY;
    }
    return problem;
}

static uint32_t check_state(const struct MdrInstallFacts *f)
{
    uint32_t problems = 0;
    if (f->unlocked != MDR_YES) problems |= MDR_INSTALL_LOCKED;
    if (f->battery < LEAST_BATTERY || f->battery > 100) problems |= MDR_INSTALL_BATTERY;
    if ((f->current_slot != 'a' && f->current_slot != 'b') || f->next_slot != f->current_slot ||
        f->successful != MDR_YES) problems |= MDR_INSTALL_SLOT;
    if (f->merged != MDR_YES || f->committed != MDR_YES) problems |= MDR_INSTALL_UPDATE;
    if (f->no_command != MDR_YES) problems |= MDR_INSTALL_COMMAND;
    return problems;
}

static uint32_t check_files(const struct MdrInstallFacts *f)
{
    uint32_t problems = 0;
    // A section is a power of two of segments. FileMap.h needs the checkpoints within MDR_FILE_WITNESS.
    if (f->f2fs != MDR_YES || f->section_bytes < MDR_F2FS_SEGMENT || f->section_bytes & (f->section_bytes - 1) ||
        f->section_bytes > f->data_bytes || !f->head_bytes || f->head_bytes > MDR_FILE_WITNESS ||
        f->free_bytes > f->data_bytes || !f->free_segments ||
        f->free_segments > f->data_bytes / MDR_F2FS_SEGMENT || !f->ovp_segments)
        problems |= MDR_INSTALL_FILES;
    if (f->conventional != MDR_YES) problems |= MDR_INSTALL_ZONES;
    if (f->covered != MDR_YES) problems |= MDR_INSTALL_ENCRYPTION;
    return problems;
}

static uint64_t less(uint64_t a, uint64_t b) { return a > b ? a - b : 0; }

static uint32_t fitting(uint64_t bytes)
{
    uint32_t count = 0;
    while (count < MDR_INSTALL_SIZES && mdr_install_sizes[count] <= bytes) ++count;
    return count;
}

static void measure(struct MdrInstallResult *r, const struct MdrInstallFacts *f, uint64_t super)
{
    // A system update can need as much as super has.
    const uint64_t share = f->data_bytes / 100 * SHARE, whole = ~(f->section_bytes - 1);
    r->reserve = share > super ? share : super;
    r->room = less(f->free_bytes, r->reserve) & whole;
    // For each section of a pinned file F2FS cleans up first if fewer than its reserve and as many as
    // reserved_pin_section would be free. Neither is more than ovp_segments.
    r->ready = (less(f->free_segments, 2ull * f->ovp_segments) * MDR_F2FS_SEGMENT) & whole;
    if (r->ready > r->room) r->ready = r->room;
    r->sizes = fitting(r->room);
    r->ready_sizes = fitting(r->ready);
    if (!r->sizes) r->problems |= MDR_INSTALL_SPACE;
}

void mdr_install_check(struct MdrInstallResult *r, const struct MdrInstallFacts *f, struct MdrStorageQueue *queue,
                       uint8_t *page, struct MdrPartitionTable *table)
{
    *r = (struct MdrInstallResult){0};
    struct Layout l = {.result = r};
    const bool scanned = queue && page && table && mdr_disk_scan(queue, page, table, visit, &l);
    if (!scanned && !r->problems) r->problems = MDR_INSTALL_READ;
    r->problems |= check_state(f) | check_files(f);
    if (!scanned) return;
    r->problems |= check_model(f, &l);
    if ((r->partition = wrong_partition(&l, f))) r->problems |= MDR_INSTALL_LAYOUT;
    if (!(r->problems & (MDR_INSTALL_LAYOUT | MDR_INSTALL_FILES))) measure(r, f, l.bytes[SUPER]);
}
