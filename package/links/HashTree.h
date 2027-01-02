// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Reads a disk whose blocks are compared with a tree of SHA-256 digests first. The tree is a disk of its own. Its first
// level has the digests of the blocks of the disk, 128 in each block. The next level has the digests of the blocks of
// that level, and so on until one block is left. The size of the disk and the digest of this last block come from the
// boot image and not from the storage, so the storage cannot change the disk unnoticed.
#pragma once
#include "links/Sha256.h"
#include "links/StorageDisk.h"

#ifdef __cplusplus
extern "C" {
#endif

enum {
    MDR_TREE_BLOCK = 4096,
    MDR_TREE_FANOUT = MDR_TREE_BLOCK / MDR_SHA256_BYTES,
    MDR_TREE_LEVELS = 5,          // enough for 128 TiB
    MDR_TREE_CACHE = 256,         // blocks of the tree that stay in memory
    MDR_TREE_ROOT = 8 + MDR_SHA256_BYTES
};

typedef void MdrTreeHash(const void *data, size_t bytes, uint8_t digest[MDR_SHA256_BYTES]);

// It has about 1 MiB and everything in it is private.
struct MdrHashTree {
    const struct MdrDisk *data, *tree;
    MdrTreeHash *hash;
    uint8_t root[MDR_TREE_ROOT];
    uint32_t levels;
    uint64_t first[MDR_TREE_LEVELS];
    bool changed;
    uint64_t held[MDR_TREE_CACHE];   // the number of the block plus one, zero for none
    uint8_t cache[MDR_TREE_CACHE][MDR_TREE_BLOCK];
};

// The blocks that the tree of a disk with so many blocks has. Zero if it cannot have one.
uint64_t mdr_tree_blocks(uint64_t blocks);

// root is the number of blocks of the disk in little endian, followed by the digest of the last block of the tree. It
// has to match both disks, which must outlive the tree and have blocks of MDR_TREE_BLOCK bytes.
bool mdr_tree_open(struct MdrHashTree *tree, const struct MdrDisk *data, const struct MdrDisk *digests,
                   const uint8_t root[MDR_TREE_ROOT], MdrTreeHash *hash);

// As mdr_disk_read for the disk of the tree. After the first block that does not match, this and every later read end
// with MDR_DISK_CHANGED, and the sink gets nothing of that block.
enum MdrDiskResult mdr_tree_read(struct MdrHashTree *tree, uint64_t first, uint64_t blocks, uint8_t *page,
                                 MdrDiskSink *sink, void *context, uint64_t *done);

#ifdef __cplusplus
}
#endif
