// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

#include "links/BootRecord.h"

enum { SLOTS = 2 };
_Static_assert(MDR_MAP_BYTES <= MDR_RECORD_BYTES - 2 * MDR_RECORD_MAP, "the longest map fits in whole blocks");

struct Search {
    struct MdrStorageQueue *queue;
    struct MdrDisk disks[SLOTS];
    struct MdrExtent extents[SLOTS];
};

static bool visit(void *context, const struct MdrPartitionTable *table, enum MdrTableFault fault)
{
    static const char *const names[SLOTS] = {"recovery_a", "recovery_b"};
    struct Search *s = context;
    (void)fault;                      // the list is empty then
    for (unsigned i = 0; i < SLOTS; ++i) {
        const struct MdrPartition *p = mdr_table_find(table, names[i]);
        if (p) mdr_disk_partition(&s->disks[i], &s->extents[i], s->queue, table, p);
    }
    return true;
}

static bool copy(void *to, uint64_t offset, const uint8_t *data, uint32_t bytes)
{
    __builtin_memcpy((uint8_t *)to + offset, data, bytes);
    return true;
}

// Whole blocks from a place in the partition, in bytes
static bool fetch(const struct MdrDisk *d, uint64_t at, uint64_t bytes, uint8_t *page, void *out)
{
    const uint32_t block = d->unit.block_bytes;
    uint64_t done;
    return mdr_disk_read(d, at / block, bytes / block, page, copy, out, &done) == MDR_DISK_DONE;
}

static enum MdrFileFault try_record(const struct MdrDisk *recovery, uint64_t at, struct MdrDisk *disk,
                                    struct MdrExtent *extents, uint32_t room, uint8_t *page,
                                    struct MdrPartitionTable *table, uint8_t *map)
{
    struct MdrFilePass pass;
    struct MdrFileHeader head;
    const uint64_t left = recovery->blocks * recovery->unit.block_bytes - at;
    if (!fetch(recovery, at, MDR_RECORD_MAP, page, map)) return MDR_FILE_READ;
    __builtin_memcpy(&pass, map, sizeof(pass));
    if (__builtin_memcmp(pass.magic, "MDRPASS1", sizeof(pass.magic))) return MDR_FILE_PASS;
    if (left < 2 * MDR_RECORD_MAP) return MDR_FILE_FORMAT;
    if (!fetch(recovery, at + MDR_RECORD_MAP, MDR_RECORD_MAP, page, map)) return MDR_FILE_READ;
    __builtin_memcpy(&head, map, sizeof(head));
    if (head.count > MDR_FILE_EXTENTS) return MDR_FILE_FORMAT;
    const uint64_t bytes = sizeof(head) + (uint64_t)head.count * sizeof(struct MdrExtent);
    const uint64_t whole = (bytes + MDR_RECORD_MAP - 1) / MDR_RECORD_MAP * MDR_RECORD_MAP;
    if (whole > left - MDR_RECORD_MAP) return MDR_FILE_FORMAT;
    if (!fetch(recovery, at + MDR_RECORD_MAP, whole, page, map)) return MDR_FILE_READ;
    return mdr_file_open(disk, extents, room, recovery->queue, page, table, map, bytes, &pass, sizeof(pass));
}

enum MdrFileFault mdr_record_open(struct MdrDisk *disk, struct MdrExtent *extents, uint32_t room,
                                  struct MdrStorageQueue *queue, uint8_t *page, struct MdrPartitionTable *table,
                                  uint8_t *map)
{
    struct Search s = {.queue = queue};
    enum MdrFileFault last = MDR_FILE_PASS;
    if (!disk || !extents || !queue || !page || !table || !map) return MDR_FILE_FORMAT;
    *disk = (struct MdrDisk){.queue = queue, .extents = extents};
    if (!mdr_disk_scan(queue, page, table, visit, &s)) return MDR_FILE_READ;
    for (unsigned i = 0; i < SLOTS; ++i) {
        const struct MdrDisk *d = &s.disks[i];
        if (!d->queue || MDR_RECORD_MAP % d->unit.block_bytes) continue;
        const uint64_t bytes = d->blocks * d->unit.block_bytes;
        for (uint64_t at = MDR_RECORD_STEP; at < bytes && bytes - at >= MDR_RECORD_MAP; at += MDR_RECORD_STEP) {
            const enum MdrFileFault fault = try_record(d, at, disk, extents, room, page, table, map);
            if (!fault) return MDR_FILE_OK;
            if (fault != MDR_FILE_PASS) last = fault;
        }
    }
    return last;
}
