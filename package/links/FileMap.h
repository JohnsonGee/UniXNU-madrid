// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// A disk kept in a file of another system, read without that system's file system. The system writes down where the
// blocks of the file are, and this checks the map before anything is read through it. Nothing here writes.
#pragma once
#include "links/StorageDisk.h"

#ifdef __cplusplus
extern "C" {
#endif

enum { MDR_FILE_EXTENTS = 65536 };    // A file of 64 GB was seen in more than 13,000 pieces.

// Starts the map. Numbers are little endian and docs/storage.md describes them. The extents follow as struct
// MdrExtent, in the order of the file and with first counted from the start of the partition.
struct MdrFileHeader {
    uint8_t magic[8];                 // "MDRFILE1"
    uint8_t digest[32];               // SHA-256 of everything that follows
    uint8_t disk[16], partition[16];  // identities in the partition table
    uint64_t first, last;             // blocks of the partition on the unit
    uint64_t blocks;                  // of the file
    uint32_t block_bytes, flags;      // the flags of FIEMAP of all extents together
    uint32_t count, reserved;
};

enum MdrFileFault {
    MDR_FILE_OK,
    MDR_FILE_GONE,                    // the link started again after the table was read
    MDR_FILE_FORMAT,                  // no map of this form and length, or more extents than there is room for
    MDR_FILE_DIGEST,                  // damaged
    MDR_FILE_PARTITION,               // the table has no such partition at this place
    MDR_FILE_FLAGS,                   // part of the file is not stored as it is, for example never written
    MDR_FILE_HOLE,                    // blocks of the file without a place
    MDR_FILE_OVERLAP,                 // two extents share a block of the file or of the partition
    MDR_FILE_OUTSIDE                  // an extent is empty, or leaves the file or the partition
};

// Check the map and make the disk. The table is of the unit that has the partition. extents has room for that many and
// belongs to the disk from then on. Neither the map nor the table is needed later.
enum MdrFileFault mdr_file_open(struct MdrDisk *disk, struct MdrExtent *extents, uint32_t room,
                                struct MdrStorageQueue *queue, const struct MdrPartitionTable *table, const void *map,
                                size_t bytes);

#ifdef __cplusplus
}
#endif
