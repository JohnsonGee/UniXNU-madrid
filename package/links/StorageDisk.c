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

static bool listed(const struct MdrPartitionTable *table, const struct MdrPartition *p)
{
    return table && p && p >= table->list && p < table->list + table->count;
}

bool mdr_disk_partition(struct MdrDisk *d, struct MdrExtent *extent, struct MdrStorageQueue *q,
                        const struct MdrPartitionTable *table, const struct MdrPartition *p)
{
    if (!d || !extent || !q || !listed(table, p)) return false;
    *extent = (struct MdrExtent){0, p->first, p->blocks};
    *d = (struct MdrDisk){q, table->unit, p->blocks, extent, 1, false, 0};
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

// One block after the other, because the next one can be anywhere
static bool read_disk(void *context, uint64_t first, uint32_t blocks, uint8_t *page)
{
    const struct MdrDisk *d = context;
    for (uint32_t i = 0; i < blocks; ++i) {
        const uint64_t block = d->start + first + i;
        const struct MdrExtent *e = &d->extents[find(d, block)];
        if (!mdr_queue_read(d->queue, &d->unit, e->first + (block - e->start), 1, page + i * d->unit.block_bytes))
            return false;
    }
    return true;
}

enum MdrTableFault mdr_disk_table(const struct MdrDisk *d, uint8_t *page, struct MdrPartitionTable *table)
{
    if (table) table->count = 0;
    if (!mdr_disk_present(d)) return MDR_TABLE_READ;
    // Without a generation this is no unit, and mdr_disk_partition refuses it.
    const struct MdrStorageUnit unit = {0, d->blocks, d->unit.block_bytes, d->unit.number};
    return mdr_table_read_from(read_disk, (void *)d, &unit, page, table);
}

bool mdr_disk_part(struct MdrDisk *part, const struct MdrDisk *d, const struct MdrPartitionTable *table,
                   const struct MdrPartition *p)
{
    if (!part || !mdr_disk_present(d) || !listed(table, p) || table->unit.generation || table->unit.blocks != d->blocks ||
        table->unit.number != d->unit.number || table->unit.block_bytes != d->unit.block_bytes) return false;
    *part = *d;
    part->start += p->first;
    part->blocks = p->blocks;
    part->writable = false;
    return true;
}

static uint64_t least(uint64_t a, uint64_t b) { return a < b ? a : b; }

// Read into the page and call the sink, or call the source and write, for one piece after the other.
struct Work {
    uint8_t *page;
    MdrDiskSink *sink;
    MdrDiskSource *source;
    void *context;
    bool durable;
};

static enum MdrDiskResult move(const struct MdrDisk *d, uint64_t first, uint64_t blocks, const struct Work *w,
                               uint64_t *done)
{
    if (done) *done = 0;
    if (!mdr_disk_present(d)) return MDR_DISK_GONE;
    if (w->source && !d->writable) return MDR_DISK_LOCKED;
    if (!w->page || (!w->sink && !w->source) || !done || !blocks || first >= d->blocks || blocks > d->blocks - first)
        return MDR_DISK_OUTSIDE;
    first += d->start;
    for (uint32_t at = find(d, first); blocks; ++at) {
        const struct MdrExtent *e = &d->extents[at];
        const uint64_t end = e->start + least(e->blocks, first + blocks - e->start);
        while (first < end) {
            const uint32_t n = (uint32_t)least(end - first, MDR_STORAGE_PAGE / d->unit.block_bytes);
            const uint32_t bytes = n * d->unit.block_bytes;
            const uint64_t place = e->first + (first - e->start);
            if (w->source && !w->source(w->context, *done, w->page, bytes)) return MDR_DISK_FAILED;
            if (w->source ? !mdr_queue_write(d->queue, &d->unit, place, n, w->page, w->durable)
                          : !mdr_queue_read(d->queue, &d->unit, place, n, w->page))
                return mdr_disk_present(d) ? MDR_DISK_FAILED : MDR_DISK_GONE;
            if (w->sink && !w->sink(w->context, *done, w->page, bytes)) return MDR_DISK_FAILED;
            *done += bytes;
            first += n;
            blocks -= n;
        }
    }
    return MDR_DISK_DONE;
}

enum MdrDiskResult mdr_disk_read(const struct MdrDisk *d, uint64_t first, uint64_t blocks, uint8_t *page,
                                 MdrDiskSink *sink, void *context, uint64_t *done)
{
    const struct Work work = {page, sink, NULL, context, false};
    return move(d, first, blocks, &work, done);
}

bool mdr_disk_unlock(struct MdrDisk *d) { return mdr_disk_present(d) && (d->writable = d->queue->writable); }

enum MdrDiskResult mdr_disk_write(const struct MdrDisk *d, uint64_t first, uint64_t blocks, bool durable,
                                  uint8_t *page, MdrDiskSource *source, void *context, uint64_t *done)
{
    const struct Work work = {page, NULL, source, context, durable};
    return move(d, first, blocks, &work, done);
}

enum MdrDiskResult mdr_disk_flush(const struct MdrDisk *d)
{
    if (!mdr_disk_present(d)) return MDR_DISK_GONE;
    if (!d->writable) return MDR_DISK_LOCKED;
    if (mdr_queue_flush(d->queue, &d->unit)) return MDR_DISK_DONE;
    return mdr_disk_present(d) ? MDR_DISK_FAILED : MDR_DISK_GONE;
}
