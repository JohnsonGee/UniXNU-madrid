// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Stands in for install/Android.c, so that install/Recovery.c works on the device of tests/storage_fixture.c.
#include "install/Recovery.h"

static struct MdrStorageQueue *queue;
static struct MdrAndroid android;
static struct MdrRecovery recovery = {.android = &android};

struct Named {
    const char *name;
    struct MdrDisk *disk;
    struct MdrExtent *extent;
};

static bool visit(void *context, const struct MdrPartitionTable *table, enum MdrTableFault fault)
{
    const struct Named *s = context;
    const struct MdrPartition *p = mdr_table_find(table, s->name);
    if (p) mdr_disk_partition(s->disk, s->extent, queue, table, p);
    return !fault;
}

bool mdr_android_partition(struct MdrAndroid *a, const char *name, struct MdrDisk *disk, struct MdrExtent *extent)
{
    struct Named s = {name, disk, extent};
    *disk = (struct MdrDisk){0};
    return mdr_disk_scan(queue, a->page, &a->table, visit, &s) && disk->queue;
}

bool mdr_android_unlock(struct MdrAndroid *a, const struct MdrStorageUnit *unit, uint64_t first, uint64_t blocks)
{
    (void)a, (void)unit;
    return queue->writable = first == recovery.extent.first && blocks == recovery.extent.blocks;
}

void mdr_android_lock(struct MdrAndroid *a) { (void)a, queue->writable = false; }

void test_start(struct MdrStorageQueue *q, int folder)
{
    queue = q;
    queue->writable = false;
    recovery.folder = folder;
}
int test_lend(char slot, const char *image, const void *map, size_t bytes)
{
    return recovery_lend(&recovery, slot, image, map, bytes);
}
int test_restore(void) { return recovery_restore(&recovery); }
bool test_seal(const struct MdrFilePass *pass) { return recovery_seal(&recovery, pass); }
bool test_fits(char slot, uint64_t image, uint64_t record) { return recovery_fits(&recovery, slot, image, record); }
