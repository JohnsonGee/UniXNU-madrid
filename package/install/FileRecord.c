// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

#include "install/FileRecord.h"
#include "links/Sha256.h"

enum {
    COVERED = 40,                     // of both formats, see links/FileMap.c
    HARMLESS = 0x1001                 // FIEMAP_EXTENT_LAST and FIEMAP_EXTENT_MERGED
};
_Static_assert(offsetof(struct MdrFileHeader, disk) == COVERED && offsetof(struct MdrFilePass, map) == COVERED, "");
_Static_assert(sizeof(struct MdrFileMark) == 48, "the attribute has no padding");

enum MdrFileFault mdr_map_make(void *map, size_t *made, const struct MdrFilePart *parts, size_t count, uint64_t bytes,
                               const struct MdrPartitionTable *table, const struct MdrPartition *p, uint64_t head)
{
    struct MdrFileHeader h = {.magic = "MDRFILE2", .first = p->first, .last = p->first + p->blocks - 1};
    struct MdrExtent *list = (struct MdrExtent *)((uint8_t *)map + sizeof(h)), *e = NULL;
    const uint32_t block = table->unit.block_bytes;
    if (bytes % block) return MDR_FILE_OUTSIDE;
    if (head % block || head > MDR_FILE_WITNESS) return MDR_FILE_HEAD;
    for (size_t i = 0; i < count; ++i) {
        const struct MdrFilePart *q = &parts[i];
        // These two come and go with the way that the file system reports. The others say that the bytes are elsewhere.
        if (q->flags & ~(uint32_t)HARMLESS) return MDR_FILE_FLAGS;
        if (q->start % block || q->place % block || q->bytes % block || !q->bytes) return MDR_FILE_OUTSIDE;
        const struct MdrExtent next = {q->start / block, q->place / block, q->bytes / block};
        if (e && next.start == e->start + e->blocks && next.first == e->first + e->blocks) {
            e->blocks += next.blocks;
            continue;
        }
        if (h.count == MDR_FILE_EXTENTS) return MDR_FILE_FORMAT;
        *(e = &list[h.count++]) = next;
    }
    __builtin_memcpy(h.disk, table->disk, sizeof(h.disk));
    __builtin_memcpy(h.partition, p->id, sizeof(h.partition));
    h.blocks = bytes / block;
    h.block_bytes = block;
    h.head = (uint32_t)(head / block);
    *made = sizeof(h) + h.count * sizeof(*list);
    __builtin_memcpy(map, &h, sizeof(h));
    mdr_sha256((const uint8_t *)map + COVERED, *made - COVERED, h.digest);
    __builtin_memcpy(map, &h, sizeof(h));
    return MDR_FILE_OK;
}

void mdr_pass_make(struct MdrFilePass *pass, const struct MdrFileHeader *map, const uint8_t witness[32])
{
    *pass = (struct MdrFilePass){.magic = "MDRPASS1"};
    __builtin_memcpy(pass->map, map->digest, sizeof(pass->map));
    __builtin_memcpy(pass->witness, witness, sizeof(pass->witness));
    mdr_sha256((const uint8_t *)pass + COVERED, sizeof(*pass) - COVERED, pass->digest);
}
