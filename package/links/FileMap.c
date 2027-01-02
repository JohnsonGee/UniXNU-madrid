// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

#include "links/FileMap.h"
#include "links/Sha256.h"

enum {
    COVERED = 40,   // the digest of the map and that of the pass are of the bytes from here on
    // FIEMAP_EXTENT_LAST and FIEMAP_EXTENT_MERGED, which F2FS sets for every extent. All other flags are about blocks
    // that do not hold the bytes of the file, or that are not its own.
    HARMLESS = 0x1001
};

_Static_assert(sizeof(struct MdrFileHeader) == 112 && sizeof(struct MdrExtent) == 24 &&
               sizeof(struct MdrFilePass) == 104, "the formats have no padding");
_Static_assert(offsetof(struct MdrFileHeader, disk) == COVERED && offsetof(struct MdrFilePass, map) == COVERED, "");

static bool same(const void *a, const void *b, size_t bytes)
{
    const uint8_t *p = a, *q = b;
    while (bytes && *p == *q) ++p, ++q, --bytes;
    return !bytes;
}

static bool whole(const uint8_t *data, size_t bytes, const uint8_t expected[MDR_SHA256_BYTES])
{
    uint8_t digest[MDR_SHA256_BYTES];
    mdr_sha256(data + COVERED, bytes - COVERED, digest);
    return same(digest, expected, sizeof(digest));
}

static enum MdrFileFault check_header(const struct MdrFileHeader *h, const uint8_t *map, size_t bytes, uint32_t room)
{
    if (!same(h->magic, "MDRFILE2", sizeof(h->magic)) || !h->count || h->count > room ||
        bytes != sizeof(*h) + (uint64_t)h->count * sizeof(struct MdrExtent)) return MDR_FILE_FORMAT;
    if (!whole(map, bytes, h->digest)) return MDR_FILE_DIGEST;
    if (h->flags & ~(uint32_t)HARMLESS) return MDR_FILE_FLAGS;
    return h->head && (uint64_t)h->head * h->block_bytes <= MDR_FILE_WITNESS ? MDR_FILE_OK : MDR_FILE_HEAD;
}

static enum MdrFileFault check_pass(const struct MdrFilePass *p, const struct MdrFileHeader *h)
{
    if (!same(p->magic, "MDRPASS1", sizeof(p->magic)) || !whole((const uint8_t *)p, sizeof(*p), p->digest))
        return MDR_FILE_PASS;
    return same(p->map, h->digest, sizeof(p->map)) ? MDR_FILE_OK : MDR_FILE_OTHER;
}

// The partitions of the witness, the one with the file first
enum { FILE_SYSTEM, VBMETA_A, VBMETA_B, PLACES };

struct Place {
    struct MdrStorageUnit unit;
    struct MdrExtent extent;
    uint32_t found;
};

struct Search {
    const struct MdrFileHeader *header;
    struct Place places[PLACES];
};

static void note(struct Place *place, const struct MdrPartitionTable *table, const struct MdrPartition *p)
{
    if (!p) return;
    *place = (struct Place){table->unit, {0, p->first, p->blocks}, place->found + 1};
}

// A unit whose table has a fault has no partitions here.
static bool visit(void *context, const struct MdrPartitionTable *table, enum MdrTableFault fault)
{
    struct Search *s = context;
    (void)fault;
    note(&s->places[VBMETA_A], table, mdr_table_find(table, "vbmeta_a"));
    note(&s->places[VBMETA_B], table, mdr_table_find(table, "vbmeta_b"));
    if (!same(table->disk, s->header->disk, sizeof(table->disk))) return true;
    for (uint32_t i = 0; i < table->count; ++i)
        if (same(table->list[i].id, s->header->partition, sizeof(table->list[i].id)))
            note(&s->places[FILE_SYSTEM], table, &table->list[i]);
    return true;
}

static bool is_there(const struct Search *s)
{
    const struct Place *p = &s->places[FILE_SYSTEM];
    for (unsigned i = 0; i < PLACES; ++i) if (s->places[i].found != 1) return false;
    return p->extent.first == s->header->first && p->extent.first + p->extent.blocks - 1 == s->header->last &&
           p->unit.block_bytes == s->header->block_bytes && s->header->head <= p->extent.blocks;
}

static bool add(void *sum, uint64_t offset, const uint8_t *data, uint32_t bytes)
{
    (void)offset;
    mdr_sha256_add(sum, data, bytes);
    return true;
}

static enum MdrFileFault read_witness(const struct Search *s, struct MdrStorageQueue *q, uint8_t *page,
                                      uint8_t witness[MDR_SHA256_BYTES])
{
    struct MdrSha256 all, one;
    uint8_t digest[MDR_SHA256_BYTES];
    mdr_sha256_start(&all);
    for (unsigned i = 0; i < PLACES; ++i) {
        const struct Place *p = &s->places[i];
        const struct MdrDisk disk = {q, p->unit, p->extent.blocks, &p->extent, 1, false, 0};
        const uint64_t most = MDR_FILE_WITNESS / p->unit.block_bytes;
        const uint64_t blocks = disk.blocks < most ? disk.blocks : most;
        uint64_t done;
        mdr_sha256_start(&one);
        if (mdr_disk_read(&disk, 0, blocks, page, add, &one, &done) != MDR_DISK_DONE) return MDR_FILE_READ;
        mdr_sha256_end(&one, digest);
        mdr_sha256_add(&all, digest, sizeof(digest));
    }
    mdr_sha256_end(&all, witness);
    return MDR_FILE_OK;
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
                                       const struct MdrExtent *p)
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

// Everything except the comparison of the witness. pass is NULL if there is none yet.
static enum MdrFileFault examine(struct MdrDisk *d, struct MdrExtent *extents, uint32_t room, struct MdrStorageQueue *q,
                                 uint8_t *page, struct MdrPartitionTable *table, const void *map, size_t bytes,
                                 const struct MdrFilePass *pass, uint8_t witness[MDR_SHA256_BYTES])
{
    struct MdrFileHeader h;
    struct Search s = {.header = &h};
    __builtin_memcpy(&h, map, sizeof(h));
    enum MdrFileFault fault = check_header(&h, map, bytes, room);
    if (!fault && pass) fault = check_pass(pass, &h);
    if (fault) return fault;
    if (!mdr_disk_scan(q, page, table, visit, &s)) return MDR_FILE_READ;
    if (!is_there(&s)) return MDR_FILE_PARTITION;
    __builtin_memcpy(extents, (const uint8_t *)map + sizeof(h), h.count * sizeof(*extents));
    fault = check_extents(extents, h.count, h.blocks, &s.places[FILE_SYSTEM].extent);
    if (!fault) fault = read_witness(&s, q, page, witness);
    if (fault) return fault;
    *d = (struct MdrDisk){q, s.places[FILE_SYSTEM].unit, h.blocks, extents, h.count, false, 0};
    return MDR_FILE_OK;
}

enum MdrFileFault mdr_file_open(struct MdrDisk *d, struct MdrExtent *extents, uint32_t room, struct MdrStorageQueue *q,
                                uint8_t *page, struct MdrPartitionTable *table, const void *map, size_t bytes,
                                const void *pass, size_t pass_bytes)
{
    struct MdrFilePass p;
    struct MdrDisk made;
    uint8_t witness[MDR_SHA256_BYTES];
    if (!d || !extents || !q || !page || !table || !map || bytes < sizeof(struct MdrFileHeader)) return MDR_FILE_FORMAT;
    *d = (struct MdrDisk){.queue = q, .extents = extents};
    if (!pass || pass_bytes != sizeof(p)) return MDR_FILE_PASS;
    __builtin_memcpy(&p, pass, sizeof(p));
    const enum MdrFileFault fault = examine(&made, extents, room, q, page, table, map, bytes, &p, witness);
    if (fault) return fault;
    if (!same(witness, p.witness, sizeof(witness))) return MDR_FILE_CHANGED;
    *d = made;
    return MDR_FILE_OK;
}

enum MdrFileFault mdr_file_witness(struct MdrDisk *d, uint8_t witness[MDR_SHA256_BYTES], struct MdrExtent *extents,
                                   uint32_t room, struct MdrStorageQueue *q, uint8_t *page,
                                   struct MdrPartitionTable *table, const void *map, size_t bytes)
{
    if (!d || !witness || !extents || !q || !page || !table || !map || bytes < sizeof(struct MdrFileHeader))
        return MDR_FILE_FORMAT;
    *d = (struct MdrDisk){.queue = q, .extents = extents};
    return examine(d, extents, room, q, page, table, map, bytes, NULL, witness);
}

_Static_assert(MDR_RECORD_MAP + MDR_MAP_BYTES <= MDR_RECORD_BYTES, "the longest map fits");

enum MdrFileFault mdr_record_open(struct MdrDisk *d, struct MdrExtent *extents, uint32_t room,
                                  struct MdrStorageQueue *q, uint8_t *page, struct MdrPartitionTable *table,
                                  const void *record, size_t bytes)
{
    struct MdrFileHeader head;
    const uint8_t *map = (const uint8_t *)record + MDR_RECORD_MAP;
    if (!d || !record) return MDR_FILE_FORMAT;
    *d = (struct MdrDisk){.queue = q, .extents = extents};
    if (bytes < MDR_RECORD_MAP + sizeof(head)) return MDR_FILE_FORMAT;
    if (__builtin_memcmp(record, "MDRPASS1", 8)) return MDR_FILE_PASS;
    __builtin_memcpy(&head, map, sizeof(head));
    const uint64_t length = sizeof(head) + (uint64_t)head.count * sizeof(struct MdrExtent);
    if (length > bytes - MDR_RECORD_MAP) return MDR_FILE_FORMAT;
    return mdr_file_open(d, extents, room, q, page, table, map, (size_t)length, record, sizeof(struct MdrFilePass));
}
