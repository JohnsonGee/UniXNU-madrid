// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Whether iOS can be put next to the Android of a phone, and how large its disk can be. This is for the program that
// runs under Android and is not linked into the kernel. It reads the partition tables, compares them with what Android
// says, and writes nothing. What could not be read stays zero, and zero is never good. docs/install.md has the reasons.
#pragma once
#include "links/StorageDisk.h"

#ifdef __cplusplus
extern "C" {
#endif

enum MdrAnswer { MDR_UNKNOWN, MDR_NO, MDR_YES };

struct MdrInstallFacts {
    const char *device;               // ro.product.device
    const char *release;              // ro.build.version.incremental
    enum MdrAnswer unlocked;          // ro.boot.vbmeta.device_state is unlocked
    uint32_t battery;                 // percent
    // Slots, as 'a' or 'b', and the last system update. The functions are those of IBootControl.
    char current_slot, next_slot;     // getCurrentSlot and getActiveBootSlot
    enum MdrAnswer successful;        // isSlotMarkedSuccessful of the current slot
    enum MdrAnswer merged;            // getSnapshotMergeStatus is NONE
    enum MdrAnswer committed;         // /proc/mounts has /data without checkpoint=disable
    enum MdrAnswer no_command;        // the command at the start of misc is empty
    // The file system of /data
    enum MdrAnswer f2fs;              // on one device only, with pinned files: /sys/fs/f2fs/features/pin_file
    enum MdrAnswer conventional;      // neither the file system nor the flash has zones
    enum MdrAnswer covered;           // one dm-default-key from block 0 to the end of userdata, and nothing else
    uint64_t data_bytes;              // of the partition, BLKGETSIZE64
    uint64_t free_bytes;              // for programs: f_bavail of statfs
    uint64_t section_bytes;           // pinned files are made of these
    uint64_t head_bytes;              // up to the end of the last checkpoint
    uint32_t free_segments;           // of MDR_F2FS_SEGMENT. Both are in /sys/fs/f2fs/<device>.
    uint32_t ovp_segments;            // that F2FS keeps for itself
    uint64_t entry_bytes;             // of the image that goes into the recovery partition
};

enum { MDR_F2FS_SEGMENT = 2 << 20 };

// Each is a bit of problems
enum MdrInstallProblem {
    MDR_INSTALL_DEVICE = 1 << 0,      // another model
    MDR_INSTALL_RELEASE = 1 << 1,     // a release of the system that nobody compared with this port
    MDR_INSTALL_CAPACITY = 1 << 2,    // no capacity that this model is sold with
    MDR_INSTALL_LOCKED = 1 << 3,
    MDR_INSTALL_BATTERY = 1 << 4,
    MDR_INSTALL_SLOT = 1 << 5,        // another slot starts next, or the current one was not marked successful
    MDR_INSTALL_UPDATE = 1 << 6,      // an update is not committed or not merged
    MDR_INSTALL_COMMAND = 1 << 7,     // recovery has work to do, such as a factory reset
    MDR_INSTALL_READ = 1 << 8,        // a unit could not be asked
    MDR_INSTALL_TABLE = 1 << 9,       // the partition table of a unit has a fault
    MDR_INSTALL_LAYOUT = 1 << 10,     // a partition is not there, is there twice or has another size than expected
    MDR_INSTALL_FILES = 1 << 11,      // no F2FS that can keep a file in its place, or a form of it that is not known
    MDR_INSTALL_ZONES = 1 << 12,
    MDR_INSTALL_ENCRYPTION = 1 << 13, // not the layer that the design reckons with
    MDR_INSTALL_SPACE = 1 << 14       // not even the smallest disk fits
};

struct MdrInstallResult {
    uint32_t problems;                // Nothing may be installed unless this is zero.
    // Where a table or the layout is wrong, for the message to the user
    uint8_t unit;
    enum MdrTableFault fault;
    const char *partition;
    // Zero with a problem of the layout or of the file system
    uint64_t reserve;                 // bytes that stay free for Android
    uint64_t room;                    // most that the file can have, in whole sections
    uint64_t ready;                   // as much of it as F2FS can give without cleaning up first
    uint32_t sizes, ready_sizes;      // so many of mdr_install_sizes fit into each
};

enum { MDR_INSTALL_SIZES = 4 };
extern const uint64_t mdr_install_sizes[MDR_INSTALL_SIZES];     // bytes, the smallest first

// page has MDR_STORAGE_PAGE bytes, and table is room for one table. Both are needed for the time of the call.
void mdr_install_check(struct MdrInstallResult *result, const struct MdrInstallFacts *facts,
                       struct MdrStorageQueue *queue, uint8_t *page, struct MdrPartitionTable *table);

#ifdef __cplusplus
}
#endif
