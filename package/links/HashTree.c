// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

#include "links/HashTree.h"

static uint64_t parents(uint64_t blocks) { return blocks / MDR_TREE_FANOUT + (blocks % MDR_TREE_FANOUT != 0); }

// Find where every level begins. Returns the number of levels, and zero if the tree cannot have so many.
static uint32_t place(uint64_t blocks, uint64_t first[MDR_TREE_LEVELS], uint64_t *all)
{
    uint32_t levels = 0;
    *all = 0;
    if (!blocks) return 0;
    do {
        if (levels == MDR_TREE_LEVELS) return 0;
        first[levels++] = *all;
        blocks = parents(blocks);
        *all += blocks;
    } while (blocks > 1);
    return levels;
}

uint64_t mdr_tree_blocks(uint64_t blocks)
{
    uint64_t first[MDR_TREE_LEVELS], all;
    return place(blocks, first, &all) ? all : 0;
}

static bool usable(const struct MdrDisk *d) { return mdr_disk_present(d) && d->unit.block_bytes == MDR_TREE_BLOCK; }

bool mdr_tree_open(struct MdrHashTree *t, const struct MdrDisk *data, const struct MdrDisk *digests,
                   const uint8_t root[MDR_TREE_ROOT], MdrTreeHash *hash)
{
    if (!t || !usable(data) || !usable(digests) || !root || !hash) return false;
    uint64_t blocks = 0, all;
    for (unsigned i = 0; i < 8; ++i) blocks |= (uint64_t)root[i] << 8 * i;
    t->levels = place(blocks, t->first, &all);
    if (!t->levels || blocks != data->blocks || all > digests->blocks) return false;
    t->data = data;
    t->tree = digests;
    t->hash = hash;
    t->changed = false;
    for (unsigned i = 0; i < MDR_TREE_ROOT; ++i) t->root[i] = root[i];
    for (unsigned i = 0; i < MDR_TREE_CACHE; ++i) t->held[i] = 0;
    return true;
}

static bool matches(struct MdrHashTree *t, const uint8_t *block, const uint8_t *wanted)
{
    uint8_t found[MDR_SHA256_BYTES], differences = 0;
    t->hash(block, MDR_TREE_BLOCK, found);
    for (unsigned i = 0; i < MDR_SHA256_BYTES; ++i) differences |= found[i] ^ wanted[i];
    if (differences) t->changed = true;
    return !differences;
}

static bool taken(void *context, uint64_t offset, const uint8_t *data, uint32_t bytes)
{
    (void)context, (void)offset, (void)data, (void)bytes;
    return true;   // the read put it into the cache
}

// What a block below the level has to match. Level 0 has the digests of the disk.
static bool digest(struct MdrHashTree *t, uint32_t level, uint64_t block, uint8_t out[MDR_SHA256_BYTES])
{
    const uint8_t *from = t->root + 8;
    if (level < t->levels) {
        const uint64_t row = block / MDR_TREE_FANOUT, at = t->first[level] + row;
        const uint32_t slot = at % MDR_TREE_CACHE;
        if (t->held[slot] != at + 1) {
            uint8_t wanted[MDR_SHA256_BYTES];
            uint64_t done;
            if (!digest(t, level + 1, row, wanted)) return false;
            t->held[slot] = 0;
            if (mdr_disk_read(t->tree, at, 1, t->cache[slot], taken, 0, &done) != MDR_DISK_DONE ||
                !matches(t, t->cache[slot], wanted)) return false;
            t->held[slot] = at + 1;
        }
        from = t->cache[slot] + block % MDR_TREE_FANOUT * MDR_SHA256_BYTES;
    }
    for (unsigned i = 0; i < MDR_SHA256_BYTES; ++i) out[i] = from[i];
    return true;
}

struct Check {
    struct MdrHashTree *tree;
    uint64_t first;
    MdrDiskSink *sink;
    void *context;
};

static bool check(void *context, uint64_t offset, const uint8_t *data, uint32_t bytes)
{
    const struct Check *c = context;
    for (uint32_t at = 0; at < bytes; at += MDR_TREE_BLOCK) {
        uint8_t wanted[MDR_SHA256_BYTES];
        if (!digest(c->tree, 0, c->first + (offset + at) / MDR_TREE_BLOCK, wanted) ||
            !matches(c->tree, data + at, wanted)) return false;
    }
    return c->sink(c->context, offset, data, bytes);
}

enum MdrDiskResult mdr_tree_read(struct MdrHashTree *t, uint64_t first, uint64_t blocks, uint8_t *page,
                                 MdrDiskSink *sink, void *context, uint64_t *done)
{
    if (done) *done = 0;
    if (!sink) return MDR_DISK_OUTSIDE;
    if (t->changed) return MDR_DISK_CHANGED;
    struct Check c = {t, first, sink, context};
    const enum MdrDiskResult result = mdr_disk_read(t->data, first, blocks, page, check, &c, done);
    return t->changed ? MDR_DISK_CHANGED : result == MDR_DISK_FAILED && !mdr_disk_present(t->tree) ? MDR_DISK_GONE
                                                                                                   : result;
}
