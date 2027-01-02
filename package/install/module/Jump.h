// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Between Entry.c and Jump.S. The code and this table share one page.
#pragma once

#define JUMP_TABLE 1024               // where the table is in the page
#define JUMP_LIST 511                 // entries of a page of the list. The last word leads to the next page.

#define JUMP_CONTROL 0
#define JUMP_START 8
#define JUMP_TREE 16
#define JUMP_RECORD 24
#define JUMP_SOURCES 32
#define JUMP_COUNT 40
#define JUMP_SEGMENTS 48
#define JUMP_SEGMENT 16

#ifndef __ASSEMBLY__
struct Jump {
    u64 control;                      // SCTLR_EL1 with the MMU and the caches off
    u64 start, tree, record;
    u64 sources;                      // the list with the place of every page that is copied
    u64 count;
    struct { u64 place, pages; } segments[MDR_ENTRY_SEGMENTS];
};

extern const char mdr_jump[], mdr_jump_end[];
#endif
