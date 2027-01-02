// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

#define _GNU_SOURCE
#include "install/Handover.h"
#include "links/FileMap.h"

#include <errno.h>
#include <fcntl.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#define TREE "/sys/firmware/fdt"      // as the boot program left it

enum { PIECE = 1 << 20 };
static uint8_t piece[PIECE];

static bool is_entry(const struct MdrEntryHeader *h, uint64_t bytes)
{
    const struct MdrEntrySegment *s = h->segments;
    return !memcmp(h->magic, MDR_ENTRY_MAGIC, sizeof(h->magic)) && h->count == MDR_ENTRY_PARTS && !h->zero &&
           bytes > sizeof(*h) && s[MDR_ENTRY_IMAGE].bytes == bytes - sizeof(*h) &&
           h->tree == s[MDR_ENTRY_TREE].place && h->record == s[MDR_ENTRY_RECORD].place &&
           s[MDR_ENTRY_RECORD].bytes == MDR_RECORD_BYTES;
}

// This many bytes, of which those after the end of the file are zero
static bool pass_on(int from, int to, uint64_t bytes)
{
    while (bytes) {
        const size_t part = bytes < PIECE ? (size_t)bytes : PIECE;
        size_t have = 0;
        ssize_t got = 1;
        while (have < part && (got = read(from, piece + have, part - have)) > 0) have += (size_t)got;
        if (got < 0) return false;
        memset(piece + have, 0, part - have);
        if (!file_give(to, piece, part)) return false;
        bytes -= part;
    }
    return true;
}

// The tree says its own length in its second word, and the file has nothing else.
static bool is_tree(int file, uint64_t room)
{
    uint8_t head[8];
    struct stat s;
    if (!file_take(file, 0, head, sizeof(head)) || fstat(file, &s)) return false;
    const uint32_t bytes = (uint32_t)head[4] << 24 | (uint32_t)head[5] << 16 | (uint32_t)head[6] << 8 | head[7];
    return !memcmp(head, "\xd0\x0d\xfe\xed", 4) && bytes == (uint64_t)s.st_size && bytes <= room;
}

int handover_begin(struct MdrHandover *h, const char *path)
{
    struct MdrEntryHeader header;
    struct stat s;
    int code = REFUSED;
    h->device = -1;
    const int image = open(path, O_RDONLY | O_CLOEXEC), tree = open(TREE, O_RDONLY | O_CLOEXEC);
    if (image < 0 || fstat(image, &s)) failed(path);
    else if (!file_take(image, -1, &header, sizeof(header)) || !is_entry(&header, (uint64_t)s.st_size))
        say(REFUSED, "problem: entry");
    else if (tree < 0 || !is_tree(tree, header.segments[MDR_ENTRY_TREE].bytes)) say(REFUSED, "problem: tree");
    else if ((h->device = open(MDR_ENTRY_DEVICE, O_WRONLY | O_TRUNC | O_CLOEXEC)) < 0) failed(MDR_ENTRY_DEVICE);
    else if (!file_give(h->device, &header, sizeof(header)) ||
             !pass_on(image, h->device, header.segments[MDR_ENTRY_IMAGE].bytes) ||
             !pass_on(tree, h->device, header.segments[MDR_ENTRY_TREE].bytes)) failed("entry");
    else code = GOOD;
    if (image >= 0) close(image);
    if (tree >= 0) close(tree);
    if (code) handover_cancel(h);
    return code;
}

int handover_end(struct MdrHandover *h, const uint8_t *record)
{
    return file_give(h->device, record, MDR_RECORD_BYTES) ? GOOD : failed("entry");
}

void handover_cancel(struct MdrHandover *h)
{
    if (h->device >= 0) close(h->device);
    h->device = -1;
}
