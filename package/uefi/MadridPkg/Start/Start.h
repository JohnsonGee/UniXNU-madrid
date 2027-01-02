// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

#pragma once

#include <PiPei.h>

// Enough for the phone, whose device tree reserves 64 ranges. More than that stops the start.
#define MEMORY_RANGES  256

typedef struct {
  UINT64    Base;
  UINT64    End;
} RANGE;

typedef struct {
  UINTN    Count;
  RANGE    Row[MEMORY_RANGES];
} MEMORY;

// The banks of the device tree, and the same without what it reserves. FALSE if the tree makes no sense.
BOOLEAN FindMemory (CONST VOID *Tree, MEMORY *Banks, MEMORY *Free);

// Only keep what is in one of two ranges, which do not overlap or are the same. FALSE if the list has no room.
BOOLEAN KeepMemory (MEMORY *Free, CONST RANGE *One, CONST RANGE *Other);

// Take a range out of the free memory, in whole pages. FALSE if the list has no room for the rest.
BOOLEAN TakeMemory (MEMORY *Free, UINT64 Base, UINT64 End);

BOOLEAN IsFree (CONST MEMORY *Free, UINT64 Base, UINT64 End);

// The lowest free place of this size from After on, or the lowest one at all. Zero if there is none.
UINT64 PickMemory (CONST MEMORY *Free, UINT64 Bytes, UINT64 After);

// The first range in the property reg of a node.
BOOLEAN NodeRange (CONST VOID *Tree, INT32 Node, UINT64 *Base, UINT64 *Bytes);
