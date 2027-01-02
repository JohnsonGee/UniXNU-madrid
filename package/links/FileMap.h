// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// A disk kept in a file of another system, read without that system's file system. The system writes down where the
// blocks of the file are, and this checks the map before anything is read through it. Nothing here writes.
//
// The map is made once, with the file, and stays as it is for as long as the file stays in its place. Whether it does
// is a question for the file system, whose data can be encrypted, so this cannot ask it. The other system answers it
// each time that it hands the machine over. It compares the file with the map, stops writing and leaves a pass. That
// has the digest of places that no mounted file system and no update of the system leaves as they were. If they still
// are, the blocks belong to the file. docs/storage.md gives the reasons.
#pragma once
#include "links/StorageDisk.h"

#ifdef __cplusplus
extern "C" {
#endif

enum {
    MDR_FILE_EXTENTS = 524288,        // 1 TiB in the sections of 2 MiB that F2FS gives out
    MDR_FILE_WITNESS = 32 << 20       // bytes at the start of each partition of the witness, or all that it has
};

// Starts the map. Numbers are little endian and docs/storage.md describes them. The extents follow as struct
// MdrExtent, in the order of the file and with first counted from the start of the partition.
struct MdrFileHeader {
    uint8_t magic[8];                 // "MDRFILE2"
    uint8_t digest[32];               // SHA-256 of everything that follows
    uint8_t disk[16], partition[16];  // identities in the partition table
    uint64_t first, last;             // blocks of the partition on the unit
    uint64_t blocks;                  // of the file
    uint32_t block_bytes, flags;      // the flags of FIEMAP of all extents together
    uint32_t count;
    uint32_t head;                    // blocks of the partition up to the end of the last checkpoint
};

// The pass for one change to this system. It is written each time, and is not good for another map.
struct MdrFilePass {
    uint8_t magic[8];                 // "MDRPASS1"
    uint8_t digest[32];               // SHA-256 of everything that follows
    uint8_t map[32];                  // the digest in the header of the map
    uint8_t witness[32];              // SHA-256 of the SHA-256 of this partition, vbmeta_a and vbmeta_b
};

enum { MDR_MAP_BYTES = sizeof(struct MdrFileHeader) + MDR_FILE_EXTENTS * sizeof(struct MdrExtent) };     // the longest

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
    MDR_FILE_CHANGED,                 // the witness differs, so the blocks can belong to something else
    MDR_FILE_HEAD,                    // the witness would miss a checkpoint, as with zoned flash
    MDR_FILE_PASS,                    // the pass is not complete
    MDR_FILE_OTHER                    // the pass is for another map
};

// What the other system hands over: the pass, and the map MDR_RECORD_MAP bytes after its start
enum {
    MDR_RECORD_MAP = 4096,
    MDR_RECORD_BYTES = 13 << 20       // room for the longest, in whole pages
};

// Check the map and the pass and make the disk. extents has room for that many and belongs to the disk from then on.
// page with MDR_STORAGE_PAGE bytes, the table, the map and the pass are needed for the time of the call. Call it each
// time that the link has started.
enum MdrFileFault mdr_file_open(struct MdrDisk *disk, struct MdrExtent *extents, uint32_t room,
                                struct MdrStorageQueue *queue, uint8_t *page, struct MdrPartitionTable *table,
                                const void *map, size_t bytes, const void *pass, size_t pass_bytes);

// The same with a record, of which bytes can be read. What follows the map does not matter. Without a pass at its start
// the answer is MDR_FILE_PASS.
enum MdrFileFault mdr_record_open(struct MdrDisk *disk, struct MdrExtent *extents, uint32_t room,
                                  struct MdrStorageQueue *queue, uint8_t *page, struct MdrPartitionTable *table,
                                  const void *record, size_t bytes);

// Check the map in the same way without a pass, make the disk, and say which witness the pass would need now. This is
// only for the other system, which knows from its file system that the blocks belong to the file.
enum MdrFileFault mdr_file_witness(struct MdrDisk *disk, uint8_t witness[32], struct MdrExtent *extents, uint32_t room,
                                   struct MdrStorageQueue *queue, uint8_t *page, struct MdrPartitionTable *table,
                                   const void *map, size_t bytes);

#ifdef __cplusplus
}
#endif
