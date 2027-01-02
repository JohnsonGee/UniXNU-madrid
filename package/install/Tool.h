// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// What the parts of the program mdr-install share
#pragma once
#include "install/Android.h"

enum {
    GOOD,
    REFUSED,                          // Android is as it was. What was begun in the file can be done once more.
    WRONG_CALL,
    STOPPED,                          // the data partition was stopped, so Android has to start again
    STUCK                             // recovery may still have the entry of iOS. Android itself is not affected.
};

int say(int code, const char *what);
int failed(const char *what);         // with the reason from errno. Returns REFUSED.

// Bytes of a disk in whole blocks, of any number. page has MDR_STORAGE_PAGE bytes.
bool disk_take(const struct MdrDisk *disk, uint64_t at, uint64_t bytes, uint8_t *page, void *out);
bool disk_give(const struct MdrDisk *disk, uint64_t at, uint64_t bytes, bool durable, uint8_t *page,
               const void *data);

// Read or write all of this or fail. at is -1 for the next bytes, as of a pipe.
bool file_take(int file, int64_t at, void *out, size_t bytes);
bool file_give(int file, const void *data, size_t bytes);
