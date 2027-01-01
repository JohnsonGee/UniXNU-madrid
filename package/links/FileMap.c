// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

#include "links/FileMap.h"
#include "links/Sha256.h"

enum {
    COVERED = offsetof(struct MdrFileHeader, disk),  // the digest is of the bytes from here on
    // FIEMAP_EXTENT_LAST and FIEMAP_EXTENT_MERGED, which F2FS sets for every extent. All other flags are about blocks
    // that do not hold the bytes of the file, or that are not its own.
    HARMLESS = 0x1001
};

_Static_assert(sizeof(struct MdrFileHeader) == 112 && sizeof(struct MdrExtent) == 24, "the format has no padding");

static bool same(const void *a, const void *b, size_t bytes)
{
    const uint8_t *p = a, *q = b;
    while (bytes && *p == *q) ++p, ++q, --bytes;
    return !bytes;
}

static enum MdrFileFault check_header(const struct MdrFileHeader *h, const uint8_t *map, size_t bytes, uint32_t room)
{
    struct MdrSha256 sum;
    uint8_t digest[MDR_SHA256_BYTES];
    if (!same(h->magic, "MDRFILE1", sizeof(h->magic)) || h->reserved || !h->count || h->count > room ||
        bytes != sizeof(*h) + (uint64_t)h->count * sizeof(struct MdrExtent)) return MDR_FILE_FORMAT;
    mdr_sha256_start(&sum);
    mdr_sha256_add(&sum, map + COVERED, bytes - COVERED);
    mdr_sha256_end(&sum, digest);
    return same(digest, h->digest, sizeof(digest)) ? MDR_FILE_OK : MDR_FILE_DIGEST;
}

// The table has every identity once.
static const struct MdrPartition *find(const struct MdrPartitionTable *table, const struct MdrFileHeader *h)
{
    if (!same(table->disk, h->disk, sizeof(h->disk)) || table->unit.block_bytes != h->block_bytes) return NULL;
    for (uint32_t i = 0; i < table->count; ++i) {
        const struct MdrPartition *p = &table->list[i];
        if (same(p->id, h->partition, sizeof(p->id)))
            return p->first == h->first && p->first + p->blocks - 1 == h->last ? p : NULL;
    }
    return NULL;
}

// Heap sort. It needs no memory, and no order of the extents makes it slow.
static uint64_t key(const struct MdrExtent *e, bool in_file) { return in_file ? e->start : e->first; }

static void settle(struct MdrExtent *list, uint32_t at, uint32_t count, bool in_file)
{
    for (uint32_t child; (child = 2 * at + 1) < count; at = child) {
        if (child + 1 < count && key(&list[child], in_file) < key(&list[child + 1], in_file)) ++child;
        if (key(&list[at], in_file) >= key(&list[child], in_file)) return;
        const struct MdrExtent other = list[at];
        list[at] = list[child];
        list[child] = other;
    }
}

static void sort(struct MdrExtent *list, uint32_t count, bool in_file)
{
    for (uint32_t i = count / 2; i--;) settle(list, i, count, in_file);
    while (count > 1) {
        const struct MdrExtent last = list[--count];
        list[count] = list[0];
        list[0] = last;
        settle(list, 0, count, in_file);
    }
}

static enum MdrFileFault check_extents(struct MdrExtent *list, uint32_t count, uint64_t blocks,
                                       const struct MdrPartition *p)
{
    uint64_t next = 0;
    for (uint32_t i = 0; i < count; ++i) {
        struct MdrExtent *e = &list[i];
        if (e->start != next) return e->start > next ? MDR_FILE_HOLE : MDR_FILE_OVERLAP;
        if (!e->blocks || e->first >= p->blocks || e->blocks > p->blocks - e->first) return MDR_FILE_OUTSIDE;
        next += e->blocks;
        e->first += p->first;
    }
    if (next != blocks) return next < blocks ? MDR_FILE_HOLE : MDR_FILE_OUTSIDE;
    sort(list, count, false);
    for (uint32_t i = 1; i < count; ++i)
        if (list[i].first - list[i - 1].first < list[i - 1].blocks) return MDR_FILE_OVERLAP;
    sort(list, count, true);
    return MDR_FILE_OK;
}

enum MdrFileFault mdr_file_open(struct MdrDisk *d, struct MdrExtent *extents, uint32_t room, struct MdrStorageQueue *q,
                                const struct MdrPartitionTable *table, const void *map, size_t bytes)
{
    struct MdrFileHeader h;
    if (!d || !extents || !q || !table || !map || bytes < sizeof(h)) return MDR_FILE_FORMAT;
    *d = (struct MdrDisk){q, table->unit, 0, extents, 0};
    if (!mdr_disk_present(d)) return MDR_FILE_GONE;
    __builtin_memcpy(&h, map, sizeof(h));
    const enum MdrFileFault fault = check_header(&h, map, bytes, room);
    if (fault) return fault;
    const struct MdrPartition *p = find(table, &h);
    if (!p) return MDR_FILE_PARTITION;
    if (h.flags & ~(uint32_t)HARMLESS) return MDR_FILE_FLAGS;
    __builtin_memcpy(extents, (const uint8_t *)map + sizeof(h), h.count * sizeof(*extents));
    const enum MdrFileFault wrong = check_extents(extents, h.count, h.blocks, p);
    if (wrong) return wrong;
    d->blocks = h.blocks;
    d->count = h.count;
    return MDR_FILE_OK;
}
