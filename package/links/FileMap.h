// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// A disk kept in a file of another system, read without that system's file system. The system writes down where the
// blocks of the file are, and this checks the map before anything is read through it. Nothing here writes.
//
// The map is good until the file system could have changed. Its data can be encrypted, so this cannot ask it. The
// map has a witness instead: a digest of places that no mounted file system and no update of the system leaves as they
// were. If they are, the blocks still belong to the file. docs/storage.md gives the reasons.
#pragma once
#include "links/StorageDisk.h"

#ifdef __cplusplus
extern "C" {
#endif

enum {
    MDR_FILE_EXTENTS = 65536,         // a large file on a full file system has many
    MDR_FILE_WITNESS = 32 << 20       // bytes at the start of each partition of the witness, or all that it has
};

// Starts the map. Numbers are little endian and docs/storage.md describes them. The extents follow as struct
// MdrExtent, in the order of the file and with first counted from the start of the partition.
struct MdrFileHeader {
    uint8_t magic[8];                 // "MDRFILE1"
    uint8_t digest[32];               // SHA-256 of everything that follows
    uint8_t witness[32];              // SHA-256 of the SHA-256 of this partition, vbmeta_a and vbmeta_b
    uint8_t disk[16], partition[16];  // identities in the partition table
    uint64_t first, last;             // blocks of the partition on the unit
    uint64_t blocks;                  // of the file
    uint32_t block_bytes, flags;      // the flags of FIEMAP of all extents together
    uint32_t count, reserved;
};

enum MdrFileFault {
    MDR_FILE_OK,
    MDR_FILE_FORMAT,                  // no map of this form and length, or more extents than there is room for
    MDR_FILE_DIGEST,                  // damaged
    MDR_FILE_READ,                    // a unit or a block could not be read
    MDR_FILE_PARTITION,               // a partition is not there, is there twice or is at another place
    MDR_FILE_FLAGS,                   // part of the file is not stored as it is, for example never written
    MDR_FILE_HOLE,                    // blocks of the file without a place
    MDR_FILE_OVERLAP,                 // two extents share a block of the file or of the partition
    MDR_FILE_OUTSIDE,                 // an extent is empty, or leaves the file or the partition
    MDR_FILE_CHANGED                  // the witness differs, so the blocks can belong to something else
};

// Check the map and make the disk. extents has room for that many and belongs to the disk from then on. page with
// MDR_STORAGE_PAGE bytes, the table and the map are needed for the time of the call. Call it each time that the link has
// started.
enum MdrFileFault mdr_file_open(struct MdrDisk *disk, struct MdrExtent *extents, uint32_t room,
                                struct MdrStorageQueue *queue, uint8_t *page, struct MdrPartitionTable *table,
                                const void *map, size_t bytes);

#ifdef __cplusplus
}
#endif
