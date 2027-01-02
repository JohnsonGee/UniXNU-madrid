// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Where this system finds the map and the pass of its disk when it starts. Android leaves both behind the boot image
// in the recovery partition of one slot, so no file system has to be read. docs/install.md has the reasons.
//
// The record begins at a multiple of a mebibyte. Its first 4 KiB have the pass and the map follows. Android writes the
// pass last, and alone, so a record without one is not finished.
#pragma once
#include "links/FileMap.h"

#ifdef __cplusplus
extern "C" {
#endif

enum {
    MDR_RECORD_STEP = 1 << 20,        // the record begins at a multiple of these bytes
    MDR_RECORD_MAP = 4096,            // and its map so many bytes later
    MDR_RECORD_BYTES = 13 << 20       // room for the longest
};
// Look for a record in recovery_a and recovery_b whose pass is good, and make the disk. MDR_FILE_PASS says that there
// is no record at all, other faults are those of the last one. map has MDR_RECORD_BYTES and is only needed for the
// time of the call. For the rest see mdr_file_open.
enum MdrFileFault mdr_record_open(struct MdrDisk *disk, struct MdrExtent *extents, uint32_t room,
                                  struct MdrStorageQueue *queue, uint8_t *page, struct MdrPartitionTable *table,
                                  uint8_t *map);

#ifdef __cplusplus
}
#endif
