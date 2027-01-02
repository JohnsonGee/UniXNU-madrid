// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Hands UniXNU to install/module. It is kept in memory until the restart, so nothing on the flash says that iOS comes
// next. If anything fails, the program ends or the power goes, Android starts again.
#pragma once
#include "install/Entry.h"
#include "install/Tool.h"

struct MdrHandover {
    int device;                       // after handover_begin
};

// Hand over everything but the record: image is a file of tools/phone_image.py, and the tree comes from this kernel.
// The functions return GOOD or REFUSED and say why.
int handover_begin(struct MdrHandover *handover, const char *image);

// The record has MDR_RECORD_BYTES. With its last byte the next restart with MDR_ENTRY_COMMAND starts UniXNU.
int handover_end(struct MdrHandover *handover, const uint8_t *record);

// Forget it all, unless it was ended.
void handover_cancel(struct MdrHandover *handover);
