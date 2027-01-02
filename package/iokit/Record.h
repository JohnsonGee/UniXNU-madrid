// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// The disk of iOS in a file of Android. Android leaves a record of links/FileMap.h in memory when it hands the machine
// over, the firmware keeps it there, and /chosen/mdr-record of the device tree of XNU says where that is. A kernel with
// this property uses no other disk. If the record does not allow the file, nothing is written and the phone goes back
// to Android.
#pragma once
#include "links/FileMap.h"

// Whether the device tree has the property
bool mdr_record_expected();

// Copy the record and open the disk of the file. page has MDR_STORAGE_PAGE bytes. Both it and the table are needed for
// the time of the call. The list of the extents belongs to the disk and stays until the machine stops, so this works
// once.
MdrFileFault mdr_record_take(MdrDisk *disk, MdrStorageQueue *queue, uint8_t *page, MdrPartitionTable *table);

// Say why there is no disk, leave time to read it, and restart.
[[noreturn]] void mdr_record_refuse(const char *reason, int fault);
