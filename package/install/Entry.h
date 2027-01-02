// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// What Android hands to install/module, which starts it in place of Android at the next restart. It is written into
// MDR_ENTRY_DEVICE in one go: this header, and then the contents of every segment one after the other. All of it stays
// in memory, so no boot partition is touched, and a restart of any other kind leads back to Android.
//
// tools/phone_image.py makes a file with the header and the first segment, which is UniXNU. In such a file the second
// segment is for the device tree of the phone and the third for the record of links/FileMap.h. mdr-install adds both.
#pragma once
#ifdef __KERNEL__
#include <linux/types.h>
#else
#include <stdint.h>
#endif

#define MDR_ENTRY_DEVICE "/dev/unixnu"
#define MDR_ENTRY_COMMAND "unixnu"    // of the restart. Without it, Android starts again.
#define MDR_ENTRY_MAGIC "MDRENTR1"

enum { MDR_ENTRY_SEGMENTS = 16, MDR_ENTRY_PAGE = 4096 };

enum { MDR_ENTRY_IMAGE, MDR_ENTRY_TREE, MDR_ENTRY_RECORD, MDR_ENTRY_PARTS };       // the segments of such a file

struct MdrEntrySegment {
    uint64_t place, bytes;            // in whole pages of ordinary memory that no other segment has
};

struct MdrEntryHeader {
    uint8_t magic[8];
    uint64_t start;                   // the first instruction, which runs with the MMU and the caches off
    uint64_t tree, record;            // in x0 and x1. The boot program of the phone leaves x1 at zero.
    uint32_t count, zero;
    struct MdrEntrySegment segments[MDR_ENTRY_SEGMENTS];
};
