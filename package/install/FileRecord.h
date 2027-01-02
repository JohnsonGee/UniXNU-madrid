// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// What Android writes down about the file with the disk of iOS, in the formats that links/FileMap.h reads. The map is
// made from the places that the file system reports. Made again later, it has to be the same byte by byte. If it is
// not, the file was moved and its contents are lost, because the layer below the file system encrypts by place.
#pragma once
#include "links/FileMap.h"

#ifdef __cplusplus
extern "C" {
#endif

// A piece of a file as FS_IOC_FIEMAP reports it, in bytes
struct MdrFilePart {
    uint64_t start, place, bytes;
    uint32_t flags;
};

// What the file itself carries in an extended attribute, so that no other file passes for it
struct MdrFileMark {
    uint8_t map[32];                  // the digest in the header of the map
    uint64_t number;                  // of the inode
    uint64_t generation;              // of the inode, which another file with the same number does not have
};

enum { MDR_MAP_BYTES = sizeof(struct MdrFileHeader) + MDR_FILE_EXTENTS * sizeof(struct MdrExtent) };

// Write the map of a file of this many bytes on a partition of the table. map has MDR_MAP_BYTES, and made says how many
// were needed. Pieces that touch become one, so that it does not matter how the file system cuts them. head is the end
// of the last checkpoint in bytes. mdr_file_witness has to check the map before anything relies on it.
enum MdrFileFault mdr_map_make(void *map, size_t *made, const struct MdrFilePart *parts, size_t count, uint64_t bytes,
                               const struct MdrPartitionTable *table, const struct MdrPartition *partition,
                               uint64_t head);

// Write the pass for this map.
void mdr_pass_make(struct MdrFilePass *pass, const struct MdrFileHeader *map, const uint8_t witness[32]);

#ifdef __cplusplus
}
#endif
