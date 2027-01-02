// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

#define _GNU_SOURCE
#include "install/Contents.h"
#include "links/Sha256.h"

#include <stdio.h>
#include <string.h>

enum { COVERED = 40, BLOCK = 4096, HEADER = 1, PIECE = 1 << 20 };
_Static_assert(offsetof(struct MdrContents, blocks) == COVERED && sizeof(struct MdrContents) == 56 &&
               sizeof(struct MdrContentsRun) == 48, "the format has no padding");

static _Alignas(8) uint8_t described[sizeof(struct MdrContents) + MDR_CONTENTS_RUNS * sizeof(struct MdrContentsRun)];
static uint8_t piece[PIECE], header[BLOCK];
static const uint8_t zero[BLOCK];

enum MdrFinished contents_finished(const struct MdrDisk *d, uint8_t *page)
{
    uint8_t block[BLOCK];
    if (d->unit.block_bytes != BLOCK || !disk_take(d, HEADER * BLOCK, BLOCK, page, block)) return MDR_DISK_UNREADABLE;
    if (!memcmp(block, zero, BLOCK)) return MDR_DISK_EMPTY;
    return memcmp(block, "EFI PART", 8) ? MDR_DISK_OTHER : MDR_DISK_FINISHED;
}

static bool put_header(const struct MdrDisk *d, uint8_t *page, const uint8_t *data)
{
    uint8_t block[BLOCK];
    return disk_give(d, HEADER * BLOCK, BLOCK, true, page, data) && mdr_disk_flush(d) == MDR_DISK_DONE &&
           disk_take(d, HEADER * BLOCK, BLOCK, page, block) && !memcmp(block, data, BLOCK);
}

bool contents_reset(const struct MdrDisk *d, uint8_t *page)
{
    return d->unit.block_bytes == BLOCK && put_header(d, page, zero);
}

static const struct MdrContentsRun *read_runs(const struct MdrDisk *d, int file, uint32_t *count)
{
    const struct MdrContents *h = (const struct MdrContents *)described;
    const struct MdrContentsRun *runs = (const struct MdrContentsRun *)(described + sizeof(*h));
    uint8_t digest[MDR_SHA256_BYTES], rest[BLOCK];
    if (!file_take(file, -1, described, sizeof(*h)) || memcmp(h->magic, "MDRDISK1", sizeof(h->magic)) || !h->count ||
        h->count > MDR_CONTENTS_RUNS || h->block_bytes != BLOCK || d->unit.block_bytes != BLOCK) return NULL;
    const size_t bytes = sizeof(*h) + h->count * sizeof(*runs);
    if (!file_take(file, -1, described + sizeof(*h), bytes - sizeof(*h)) ||
        !file_take(file, -1, rest, -bytes % BLOCK)) return NULL;
    mdr_sha256(described + COVERED, bytes - COVERED, digest);
    if (memcmp(digest, h->digest, sizeof(digest)) || h->blocks != d->blocks) return NULL;
    // The first run has the table, and its header has to be in it.
    if (runs[0].start || runs[0].blocks <= HEADER || runs[0].zero) return NULL;
    uint64_t next = 0;
    for (uint32_t i = 0; i < h->count; ++i) {
        if (!runs[i].blocks || runs[i].zero > 1 || runs[i].start < next || runs[i].start >= d->blocks ||
            runs[i].blocks > d->blocks - runs[i].start) return NULL;
        next = runs[i].start + runs[i].blocks;
    }
    *count = h->count;
    return runs;
}

// The next bytes of the file, or zeros, which a run has from at on. The header stays behind.
static bool fetch(const struct MdrContentsRun *run, int file, uint64_t at, size_t bytes, struct MdrSha256 *sum)
{
    if (run->zero) return memset(piece, 0, bytes), true;
    if (!file_take(file, -1, piece, bytes)) return false;
    mdr_sha256_add(sum, piece, bytes);
    if (run->start + at / BLOCK <= HEADER && run->start + (at + bytes) / BLOCK > HEADER) {
        uint8_t *const own = piece + (HEADER - run->start) * BLOCK - at;
        memcpy(header, own, BLOCK);
        memset(own, 0, BLOCK);
    }
    return true;
}

static bool is_right(const struct MdrContentsRun *run, struct MdrSha256 *sum)
{
    uint8_t digest[MDR_SHA256_BYTES];
    mdr_sha256_end(sum, digest);
    return run->zero || !memcmp(digest, run->digest, sizeof(digest));
}

static bool write_run(const struct MdrDisk *d, const struct MdrContentsRun *run, int file, uint8_t *page)
{
    struct MdrSha256 sum;
    const uint64_t length = (uint64_t)run->blocks * BLOCK;
    mdr_sha256_start(&sum);
    for (uint64_t at = 0; at < length; at += PIECE) {
        const size_t bytes = length - at < PIECE ? (size_t)(length - at) : PIECE;
        if (!fetch(run, file, at, bytes, &sum) || !disk_give(d, run->start * BLOCK + at, bytes, false, page, piece))
            return false;
    }
    return is_right(run, &sum);
}

static bool read_back(const struct MdrDisk *d, const struct MdrContentsRun *run, uint8_t *page)
{
    struct MdrSha256 sum;
    const uint64_t length = (uint64_t)run->blocks * BLOCK;
    mdr_sha256_start(&sum);
    for (uint64_t at = 0; at < length; at += PIECE) {
        const size_t bytes = length - at < PIECE ? (size_t)(length - at) : PIECE;
        if (!disk_take(d, run->start * BLOCK + at, bytes, page, piece)) return false;
        if (run->start + at / BLOCK <= HEADER && run->start + (at + bytes) / BLOCK > HEADER)
            memcpy(piece + (HEADER - run->start) * BLOCK - at, header, BLOCK);
        if (!run->zero) mdr_sha256_add(&sum, piece, bytes);
        else for (size_t i = 0; i < bytes; i += BLOCK) if (memcmp(piece + i, zero, BLOCK)) return false;
    }
    return is_right(run, &sum);
}

int contents_write(const struct MdrDisk *d, int file, uint8_t *page)
{
    uint32_t count;
    const struct MdrContentsRun *runs = read_runs(d, file, &count);
    if (!runs) return say(REFUSED, "problem: contents");
    for (uint32_t i = 0; i < count; ++i)
        if (!write_run(d, &runs[i], file, page)) {
            printf("failed: run %u of %u\n", i + 1, count);
            return REFUSED;
        } else if (!(i % 64)) printf("wrote %u of %u\n", i + 1, count);
    if (mdr_disk_flush(d) != MDR_DISK_DONE) return say(REFUSED, "failed: flush");
    for (uint32_t i = 0; i < count; ++i)
        if (!read_back(d, &runs[i], page)) {
            printf("failed: run %u of %u is not what was written\n", i + 1, count);
            return REFUSED;
        }
    if (memcmp(header, "EFI PART", 8)) return say(REFUSED, "problem: contents");
    return put_header(d, page, header) ? GOOD : say(REFUSED, "failed: header");
}
