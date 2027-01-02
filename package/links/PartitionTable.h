// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// The GUID partition table of a logical unit or of a disk inside of one, read and checked only. A table counts if both of its
// copies are whole and say the same. Nothing is repaired and no copy stands in for the other, because
// every range on the unit follows from it.
#pragma once
#include "links/StorageQueue.h"

#ifdef __cplusplus
extern "C" {
#endif

enum {
    MDR_PARTITIONS = 256,               // used entries of one unit
    MDR_PARTITION_NAME = 36,            // UTF-16 units of a name, filled up with zeros
    MDR_TABLE_BYTES = 1 << 20           // longest list of entries, used or not
};

enum MdrTableFault {
    MDR_TABLE_OK,
    MDR_TABLE_READ,                     // the device did not return a block
    MDR_TABLE_PROTECTION,               // block 0 does not reserve the unit for a GPT, or also has other partitions
    MDR_TABLE_HEADER,                   // no header of a known form at this place
    MDR_TABLE_CHECKSUM,                 // of the header, or of the entries if the header is right
    MDR_TABLE_LAYOUT,                   // header, entries and usable blocks are not in their order on the unit
    MDR_TABLE_ENTRY,                    // a partition without an identity or outside of the usable blocks
    MDR_TABLE_OVERLAP,                  // two partitions share a block or an identity
    MDR_TABLE_FULL,                     // more than MDR_PARTITIONS
    MDR_TABLE_DIFFERS                   // both copies are whole and are not the same
};

struct MdrPartition {
    uint8_t type[16], id[16];           // GUIDs in the order of the disk
    uint64_t first, blocks, attributes;
    uint32_t entry;                     // place in the table, from 0
    uint16_t name[MDR_PARTITION_NAME];
};

// About 35 KiB, too much for a stack of the kernel
struct MdrPartitionTable {
    struct MdrStorageUnit unit;         // ends with its generation
    uint8_t disk[16];
    uint64_t first, last;               // usable blocks
    uint32_t entries;                   // used or not
    uint32_t count;                     // of the list, zero after a fault
    struct MdrPartition list[MDR_PARTITIONS];
    // Where the fault is: in the copy at the end of the unit, and at which entry
    bool backup;
    uint32_t entry;
};

// Read both copies. page has MDR_STORAGE_PAGE bytes for the time of the call. The order of the list is
// that of the entries.
enum MdrTableFault mdr_table_read(struct MdrStorageQueue *queue, const struct MdrStorageUnit *unit, uint8_t *page,
                                  struct MdrPartitionTable *table);

// The same for blocks that come from elsewhere. read fills the page with at most MDR_STORAGE_PAGE bytes, or returns
// false. unit says how many blocks there are and how long they are.
typedef bool MdrTableRead(void *context, uint64_t first, uint32_t blocks, uint8_t *page);
enum MdrTableFault mdr_table_read_from(MdrTableRead *read, void *context, const struct MdrStorageUnit *unit,
                                       uint8_t *page, struct MdrPartitionTable *table);

// Whether the partition has this ASCII name.
bool mdr_partition_named(const struct MdrPartition *partition, const char *name);

// The one partition with this ASCII name. NULL if there is none or more than one.
const struct MdrPartition *mdr_table_find(const struct MdrPartitionTable *table, const char *name);

#ifdef __cplusplus
}
#endif
