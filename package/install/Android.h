// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// What Android and its kernel say about the phone. The units of the flash are read past all caches, with the functions
// of links/StorageQueue.h, so the code that checks a partition table or a pass at the start of iOS runs here as well.
// Nothing is written unless one partition was unlocked, and then only there.
#pragma once
#include "install/InstallCheck.h"

#ifdef __cplusplus
extern "C" {
#endif

enum { MDR_ANDROID_UNITS = 32 };

struct MdrAndroidUnit {
    int file;                         // zero if there is no such unit
    uint32_t block_bytes;
    uint64_t blocks;
    char name[32];                    // of the kernel, such as sda
};

// The only blocks that can be written. They are written through the device of the partition, so that the kernel checks
// its limits once more.
struct MdrAndroidWindow {
    int file;                         // zero while nothing can be written
    bool was_locked;                  // the kernel had it read-only
    uint8_t unit;
    uint64_t first, blocks;
};

// Large, and it points into itself, so it stays where it is.
struct MdrAndroid {
    const char *root;                 // in front of all paths, "" on a phone
    struct MdrInstallFacts facts;     // entry_bytes is for the caller
    struct MdrStorageQueue queue;     // of the device that has the data partition, with this as context
    struct MdrAndroidUnit units[MDR_ANDROID_UNITS];
    struct MdrAndroidWindow window;
    struct MdrPartitionTable table, data_table;     // data_table has the data partition
    const struct MdrPartition *data;  // NULL if it is not known for certain
    char model[96], release[96];
    uint8_t page[MDR_STORAGE_PAGE] __attribute__((aligned(4096)));
};

// Read everything. What could not be read stays zero in facts.
void mdr_android_read(struct MdrAndroid *android, const char *root);
void mdr_android_close(struct MdrAndroid *android);

// The disk of a partition if exactly one has this name. extent belongs to the disk from then on.
bool mdr_android_partition(struct MdrAndroid *android, const char *name, struct MdrDisk *disk,
                           struct MdrExtent *extent);

// Let this partition be written and no other. mdr_disk_unlock works then, and mdr_queue_write takes its blocks alone.
bool mdr_android_unlock(struct MdrAndroid *android, const struct MdrStorageUnit *unit, uint64_t first,
                        uint64_t blocks);
void mdr_android_lock(struct MdrAndroid *android);

#ifdef __cplusplus
}
#endif
