// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Read-only disks on a logical unit. A disk is a list of ranges, which for a partition is one.
// There is no function that writes.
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
};

enum MdrDiskResult {
    MDR_DISK_DONE,
    MDR_DISK_OUTSIDE,                 // not a range of the disk. Nothing was read.
    MDR_DISK_GONE,                    // the link started again or was turned off
    MDR_DISK_FAILED,                  // a block could not be read or was not taken
    MDR_DISK_CHANGED                  // only mdr_tree_read: a block is not the one that the boot image names
};

// Called for the units 0 to 31 that the device has. table is valid until it returns, and empty after a fault.
// Return false to stop.
typedef bool MdrTableVisit(void *context, const struct MdrPartitionTable *table, enum MdrTableFault fault);

// Takes bytes of a read that start at offset. Return false to end the read.
typedef bool MdrDiskSink(void *context, uint64_t offset, const uint8_t *data, uint32_t bytes);

// Read the table of every unit. page has MDR_STORAGE_PAGE bytes. False if a unit could not be asked or
// the visitor stopped.
bool mdr_disk_scan(struct MdrStorageQueue *queue, uint8_t *page, struct MdrPartitionTable *table,
                   MdrTableVisit *visit, void *context);

// The disk of a partition in a table without a fault. It needs the extent, but not the table.
bool mdr_disk_partition(struct MdrDisk *disk, struct MdrExtent *extent, struct MdrStorageQueue *queue,
                        const struct MdrPartitionTable *table, const struct MdrPartition *partition);

bool mdr_disk_present(const struct MdrDisk *disk);

// Hand blocks to the sink in order. page has MDR_STORAGE_PAGE bytes. done counts the bytes that the sink took.
// Serialize it with everything else that uses the queue.
enum MdrDiskResult mdr_disk_read(const struct MdrDisk *disk, uint64_t first, uint64_t blocks, uint8_t *page,
                                 MdrDiskSink *sink, void *context, uint64_t *done);

#ifdef __cplusplus
}
#endif
