// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

#include "links/StorageDisk.h"

enum { UNITS = 32, ILLEGAL_REQUEST = 5, NO_SUCH_UNIT = 0x25 };

bool mdr_disk_scan(struct MdrStorageQueue *q, uint8_t *page, struct MdrPartitionTable *table, MdrTableVisit *visit,
                   void *context)
{
    if (!q || !page || !table || !visit) return false;
    for (unsigned i = 0; i < UNITS; ++i) {
        struct MdrStorageUnit unit;
        if (!mdr_queue_unit(q, i, &unit)) {
            // Any other answer leaves open whether there is a unit.
            if (q->sense.key == ILLEGAL_REQUEST && q->sense.code == NO_SUCH_UNIT) continue;
            return false;
        }
        const enum MdrTableFault fault = mdr_table_read(q, &unit, page, table);
        if (!visit(context, table, fault)) return false;
    }
    return true;
}

bool mdr_disk_partition(struct MdrDisk *d, struct MdrExtent *extent, struct MdrStorageQueue *q,
                        const struct MdrPartitionTable *table, const struct MdrPartition *p)
{
    if (!d || !extent || !q || !table || !p || p < table->list || p >= table->list + table->count) return false;
    *extent = (struct MdrExtent){0, p->first, p->blocks};
    *d = (struct MdrDisk){q, table->unit, p->blocks, extent, 1};
    return mdr_disk_present(d);
}

bool mdr_disk_present(const struct MdrDisk *d)
{
    return d && d->queue && d->unit.generation && d->unit.generation == d->queue->generation;
}

// The extent that has the block. Files can have tens of thousands.
static uint32_t find(const struct MdrDisk *d, uint64_t block)
{
    uint32_t low = 0, high = d->count;
    while (high - low > 1) {
        const uint32_t middle = low + (high - low) / 2;
        if (d->extents[middle].start <= block) low = middle;
        else high = middle;
    }
    return low;
}

static uint64_t least(uint64_t a, uint64_t b) { return a < b ? a : b; }

enum MdrDiskResult mdr_disk_read(const struct MdrDisk *d, uint64_t first, uint64_t blocks, uint8_t *page,
                                 MdrDiskSink *sink, void *context, uint64_t *done)
{
    if (done) *done = 0;
    if (!mdr_disk_present(d)) return MDR_DISK_GONE;
    if (!page || !sink || !done || !blocks || first >= d->blocks || blocks > d->blocks - first) return MDR_DISK_OUTSIDE;
    for (uint32_t at = find(d, first); blocks; ++at) {
        const struct MdrExtent *e = &d->extents[at];
        const uint64_t end = e->start + least(e->blocks, first + blocks - e->start);
        while (first < end) {
            const uint32_t n = (uint32_t)least(end - first, MDR_STORAGE_PAGE / d->unit.block_bytes);
            if (!mdr_queue_read(d->queue, &d->unit, e->first + (first - e->start), n, page))
                return mdr_disk_present(d) ? MDR_DISK_FAILED : MDR_DISK_GONE;
            if (!sink(context, *done, page, n * d->unit.block_bytes)) return MDR_DISK_FAILED;
            *done += n * d->unit.block_bytes;
            first += n;
            blocks -= n;
        }
    }
    return MDR_DISK_DONE;
}
