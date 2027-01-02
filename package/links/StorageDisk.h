// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Disks on a logical unit. A disk is a list of ranges, which for a partition is one. It can have partitions of its own,
// as a file with a whole disk in it does. It is read-only until its owner unlocks it, which only works where the owner
// of the queue allows writes.
#pragma once
#include "links/PartitionTable.h"

#ifdef __cplusplus
extern "C" {
#endif

// Blocks of the disk from start on are the blocks of the unit from first on.
struct MdrExtent {
    uint64_t start, first, blocks;
};

// Filled in by the function that checked the extents. The queue and the list must outlive it.
struct MdrDisk {
    struct MdrStorageQueue *queue;
    struct MdrStorageUnit unit;
    uint64_t blocks;
    const struct MdrExtent *extents;  // without gaps and in order, and all on the unit
    uint32_t count;
    bool writable;
    uint64_t start;                   // block of the extents where the disk begins
};

enum MdrDiskResult {
    MDR_DISK_DONE,
    MDR_DISK_OUTSIDE,                 // not a range of the disk. Nothing was read or written.
    MDR_DISK_GONE,                    // the link started again or was turned off
    MDR_DISK_FAILED,                  // a block could not be read or written, or was not taken or given
    MDR_DISK_CHANGED,                 // only mdr_tree_read: a block is not the one that the boot image names
    MDR_DISK_LOCKED                   // the disk is read-only. Nothing was written.
};

// Called for the units 0 to 31 that the device has. table is valid until it returns, and empty after a fault.
// Return false to stop.
typedef bool MdrTableVisit(void *context, const struct MdrPartitionTable *table, enum MdrTableFault fault);

// Takes bytes of a read that start at offset. Return false to end the read.
typedef bool MdrDiskSink(void *context, uint64_t offset, const uint8_t *data, uint32_t bytes);

// Gives the bytes of a write that start at offset. Return false to end the write.
typedef bool MdrDiskSource(void *context, uint64_t offset, uint8_t *data, uint32_t bytes);

// Read the table of every unit. page has MDR_STORAGE_PAGE bytes. False if a unit could not be asked or
// the visitor stopped.
bool mdr_disk_scan(struct MdrStorageQueue *queue, uint8_t *page, struct MdrPartitionTable *table,
                   MdrTableVisit *visit, void *context);

// The disk of a partition in a table without a fault. It needs the extent, but not the table.
bool mdr_disk_partition(struct MdrDisk *disk, struct MdrExtent *extent, struct MdrStorageQueue *queue,
                        const struct MdrPartitionTable *table, const struct MdrPartition *partition);

// Read the partition table that is on a disk itself. The table is only good for mdr_disk_part.
enum MdrTableFault mdr_disk_table(const struct MdrDisk *disk, uint8_t *page, struct MdrPartitionTable *table);

// The disk of a partition in the table of another one. It shares the extents and is read-only, whatever the other is.
bool mdr_disk_part(struct MdrDisk *part, const struct MdrDisk *disk, const struct MdrPartitionTable *table,
                   const struct MdrPartition *partition);

bool mdr_disk_present(const struct MdrDisk *disk);

// Hand blocks to the sink in order. page has MDR_STORAGE_PAGE bytes. done counts the bytes that the sink took.
// Serialize it with everything else that uses the queue.
enum MdrDiskResult mdr_disk_read(const struct MdrDisk *disk, uint64_t first, uint64_t blocks, uint8_t *page,
                                 MdrDiskSink *sink, void *context, uint64_t *done);

// Let the disk be written. What its blocks hold is lost, so this is for media that hold nothing else.
bool mdr_disk_unlock(struct MdrDisk *disk);

// Write blocks in order, and only blocks of the disk. done counts the bytes that the device took. The blocks behind
// them may be written or not after a failure. Only what was written durable, or before a flush that returned
// MDR_DISK_DONE, is certain to be there after a loss of power.
enum MdrDiskResult mdr_disk_write(const struct MdrDisk *disk, uint64_t first, uint64_t blocks, bool durable,
                                  uint8_t *page, MdrDiskSource *source, void *context, uint64_t *done);
enum MdrDiskResult mdr_disk_flush(const struct MdrDisk *disk);

#ifdef __cplusplus
}
#endif
