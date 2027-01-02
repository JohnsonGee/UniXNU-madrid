// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Lends the recovery partition of the current slot to iOS for one start, and gives it back. Two copies in a folder of
// the data partition, one of what was there and one of what goes there, are on the flash before the first block of the
// partition changes. So whatever stops the work, each block is one of the two, and the old ones can be put back. The
// copies are also the only note that there is something to put back.
#pragma once
#include "install/Tool.h"
#include "links/BootRecord.h"

struct MdrRecovery {
    struct MdrAndroid *android;
    int folder;
    // Filled in by the functions
    struct MdrDisk disk;
    struct MdrExtent extent;
    uint64_t record;                  // where the record begins, see links/BootRecord.h
};

// Whether an image and a record of these bytes together fit into the partition of a slot without touching what the
// boot program needs to find at its end.
bool recovery_fits(struct MdrRecovery *recovery, char slot, uint64_t image, uint64_t record);

// Put the image and a record with the map and without a pass into the partition. After REFUSED it is as it was.
int recovery_lend(struct MdrRecovery *recovery, char slot, const char *image, const void *map, size_t bytes);

// Write the pass into the record, or take it away with NULL. Needs nothing from the data partition.
bool recovery_seal(struct MdrRecovery *recovery, const struct MdrFilePass *pass);

// Put back what both partitions had, if there is something to put back.
int recovery_restore(struct MdrRecovery *recovery);
enum MdrAnswer recovery_lent(int folder, char slot);
