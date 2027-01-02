// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// What iokit/DataTest.cpp needs from the storage of the virtual board
#pragma once
#include <stdint.h>

// Read or write the number in the partition mdr_marks. After a write the media have it. False without the partition,
// after a failure, or if nothing was written yet.
bool mdr_virtual_mark(uint32_t *number, bool write);
