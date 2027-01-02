// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

#define _GNU_SOURCE
#include "install/Tool.h"

#include <errno.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>

int say(int code, const char *what)
{
    printf("%s\n", what);
    return code;
}

int failed(const char *what)
{
    printf("failed: %s: %s\n", what, strerror(errno));
    return REFUSED;
}

static bool take(void *out, uint64_t offset, const uint8_t *data, uint32_t bytes)
{
    memcpy((uint8_t *)out + offset, data, bytes);
    return true;
}

static bool give(void *data, uint64_t offset, uint8_t *out, uint32_t bytes)
{
    memcpy(out, (const uint8_t *)data + offset, bytes);
    return true;
}

bool disk_take(const struct MdrDisk *d, uint64_t at, uint64_t bytes, uint8_t *page, void *out)
{
    const uint32_t block = d->unit.block_bytes;
    uint64_t done;
    return !(at % block) && !(bytes % block) &&
           mdr_disk_read(d, at / block, bytes / block, page, take, out, &done) == MDR_DISK_DONE;
}

bool disk_give(const struct MdrDisk *d, uint64_t at, uint64_t bytes, bool durable, uint8_t *page, const void *data)
{
    const uint32_t block = d->unit.block_bytes;
    uint64_t done;
    return !(at % block) && !(bytes % block) &&
           mdr_disk_write(d, at / block, bytes / block, durable, page, give, (void *)(uintptr_t)data, &done) ==
           MDR_DISK_DONE;
}

bool file_take(int file, int64_t at, void *out, size_t bytes)
{
    size_t done = 0;
    while (done < bytes) {
        uint8_t *const to = (uint8_t *)out + done;
        const ssize_t got = at < 0 ? read(file, to, bytes - done) : pread(file, to, bytes - done, at + (off_t)done);
        if (got < 0) return false;
        if (!got) return errno = ENODATA, false;
        done += (size_t)got;
    }
    return true;
}

bool file_give(int file, const void *data, size_t bytes)
{
    for (size_t done = 0; done < bytes;) {
        const ssize_t wrote = write(file, (const uint8_t *)data + done, bytes - done);
        if (wrote <= 0) return false;
        done += (size_t)wrote;
    }
    return true;
}
