// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Writes the disk of iOS from a file that tools/install_disk.py made. Block 1 of the disk has the header of its
// partition table, and it is written last and alone. As long as it is zero the disk is not finished, and everything can
// be written once more.
#pragma once
#include "install/Tool.h"

// Starts the file. Numbers are little endian. The runs follow, then zeros up to a whole block, then the contents of the
// runs that are not zero, one after the other.
struct MdrContents {
    uint8_t magic[8];                 // "MDRDISK1"
    uint8_t digest[32];               // SHA-256 of the fields that follow and all runs
    uint64_t blocks;                  // of the disk
    uint32_t block_bytes, count;      // count is that of the runs
};

struct MdrContentsRun {               // in the order of the disk. Blocks in no run keep what they had.
    uint64_t start;
    uint32_t blocks;
    uint32_t zero;                    // 1 if the blocks are zero and not in the file
    uint8_t digest[32];               // SHA-256 of the contents, or zeros
};

enum { MDR_CONTENTS_RUNS = 65536 };

enum MdrFinished { MDR_DISK_EMPTY, MDR_DISK_FINISHED, MDR_DISK_OTHER, MDR_DISK_UNREADABLE };
enum MdrFinished contents_finished(const struct MdrDisk *disk, uint8_t *page);

// Mark the disk as not finished.
bool contents_reset(const struct MdrDisk *disk, uint8_t *page);

// Write a disk that is not finished, read it back and finish it. The disk has to be unlocked.
int contents_write(const struct MdrDisk *disk, int file, uint8_t *page);
