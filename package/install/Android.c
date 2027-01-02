// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

#define _GNU_SOURCE
#include "install/Android.h"

#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <linux/dm-ioctl.h>
#include <linux/fs.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/statfs.h>
#include <sys/sysmacros.h>
#include <sys/wait.h>
#include <unistd.h>

enum { SECTOR = 512 };                // of sysfs and the device mapper, whatever the block size is

// links/StorageQueue.h over block devices of Linux. The code in links/ does not notice the difference.
bool mdr_queue_unit(struct MdrStorageQueue *q, unsigned number, struct MdrStorageUnit *unit)
{
    const struct MdrAndroid *a = q->context;
    if (number >= MDR_ANDROID_UNITS) return false;
    const struct MdrAndroidUnit *u = &a->units[number];
    // The answer of a device that has no such unit
    q->sense = u->file ? (struct MdrStorageSense){0} : (struct MdrStorageSense){.status = 2, .key = 5, .code = 0x25};
    if (u->file) *unit = (struct MdrStorageUnit){q->generation, u->blocks, u->block_bytes, (uint8_t)number};
    return u->file;
}

bool mdr_queue_read(struct MdrStorageQueue *q, const struct MdrStorageUnit *unit, uint64_t first, uint32_t blocks,
                    void *out)
{
    const struct MdrAndroid *a = q->context;
    const struct MdrAndroidUnit *u = &a->units[unit->number];
    const size_t bytes = (size_t)blocks * u->block_bytes;
    return blocks && first < u->blocks && blocks <= u->blocks - first && bytes <= MDR_STORAGE_PAGE &&
           pread(u->file, out, bytes, (off_t)(first * u->block_bytes)) == (ssize_t)bytes;
}

bool mdr_queue_write(struct MdrStorageQueue *q, const struct MdrStorageUnit *unit, uint64_t first, uint32_t blocks,
                     const void *data, bool durable)
{
    const struct MdrAndroid *a = q->context;
    const struct MdrAndroidWindow *w = &a->window;
    const size_t bytes = (size_t)blocks * unit->block_bytes;
    return w->file && unit->number == w->unit && blocks && first >= w->first && first - w->first < w->blocks &&
           blocks <= w->blocks - (first - w->first) && bytes <= MDR_STORAGE_PAGE &&
           pwrite(w->file, data, bytes, (off_t)((first - w->first) * unit->block_bytes)) == (ssize_t)bytes &&
           (!durable || !fsync(w->file));
}

bool mdr_queue_flush(struct MdrStorageQueue *q, const struct MdrStorageUnit *unit)
{
    const struct MdrAndroid *a = q->context;
    return a->window.file && unit->number == a->window.unit && !fsync(a->window.file);
}

__attribute__((format(printf, 3, 4)))
static const char *path_of(char path[PATH_MAX], const char *root, const char *format, ...)
{
    va_list list;
    va_start(list, format);
    const int length = snprintf(path, PATH_MAX, "%s", root), room = PATH_MAX - length;
    if (length < 0 || room <= 0 || vsnprintf(path + length, (size_t)room, format, list) >= room) path[0] = 0;
    va_end(list);
    return path;
}

// All of a small file, with a zero behind it. -1 if it cannot be read or is longer.
static ssize_t read_file(const char *path, char *text, size_t room)
{
    const int file = open(path, O_RDONLY | O_CLOEXEC);
    size_t length = 0;
    ssize_t got = -1;
    if (file < 0) return -1;
    while (length < room && (got = read(file, text + length, room - length)) > 0) length += (size_t)got;
    const int error = errno;
    close(file);
    errno = error;
    if (got || length == room) return -1;
    text[length] = 0;
    return (ssize_t)length;
}

static bool read_word(const char *path, char *word, size_t room)
{
    if (read_file(path, word, room) <= 0) return false;
    word[strcspn(word, "\n")] = 0;
    return *word;
}

static bool read_number(const char *path, uint64_t *value)
{
    char word[32], *end;
    if (!read_word(path, word, sizeof(word)) || *word < '0' || *word > '9') return false;
    errno = 0;
    *value = strtoull(word, &end, 10);
    return !errno && !*end;
}

// The only entry of a directory
static bool only_entry(const char *path, char name[NAME_MAX + 1])
{
    DIR *list = opendir(path);
    unsigned count = 0;
    if (!list) return false;
    for (const struct dirent *e; (e = readdir(list));) {
        if (e->d_name[0] == '.') continue;
        ++count;
        snprintf(name, NAME_MAX + 1, "%s", e->d_name);
    }
    closedir(list);
    return count == 1;
}

// The output of a program of Android, which has to end well
static bool ask(const char *root, char *text, size_t room, const char *const arguments[])
{
    char path[PATH_MAX];
    int ends[2], status;
    path_of(path, root, "/system/bin/%s", arguments[0]);
    if (access(path, X_OK) || pipe2(ends, O_CLOEXEC)) return false;
    const pid_t child = fork();
    if (!child) {
        const int nothing = open("/dev/null", O_RDWR);
        if (nothing < 0 || dup2(nothing, 0) < 0 || dup2(nothing, 2) < 0 || dup2(ends[1], 1) < 0) _exit(127);
        execv(path, (char *const *)(uintptr_t)arguments);
        _exit(127);
    }
    close(ends[1]);
    size_t length = 0;
    ssize_t got = 0;
    while (child > 0 && length < room && (got = read(ends[0], text + length, room - length)) > 0) length += (size_t)got;
    close(ends[0]);
    if (child < 0 || waitpid(child, &status, 0) != child || got || length == room) return false;
    text[length] = 0;
    return WIFEXITED(status) && !WEXITSTATUS(status);
}

static void read_property(const char *root, const char *name, char *value, size_t room)
{
    if (!ask(root, value, room, (const char *const[]){"getprop", name, NULL})) *value = 0;
    value[strcspn(value, "\n")] = 0;
}

// Calls of android.hardware.boot.IBootControl, by their place in the interface, which is frozen. Those from 8 on
// change something and are never used here.
enum { ACTIVE_SLOT = 1, CURRENT_SLOT = 2, MERGE_STATUS = 4, IS_SUCCESSFUL = 7 };

// bootctl is not on phones that are sold, but service is. It prints the words of the answer: no exception, the value.
static bool ask_boot(const char *root, unsigned call, unsigned slot, uint32_t *value)
{
    char text[512], number[12], argument[12];
    unsigned exception;
    snprintf(number, sizeof(number), "%u", call);
    snprintf(argument, sizeof(argument), "%u", slot);
    const char *const arguments[] = {"service", "call", "android.hardware.boot.IBootControl/default", number,
                                     call == IS_SUCCESSFUL ? "i32" : NULL, argument, NULL};
    return ask(root, text, sizeof(text), arguments) &&
           sscanf(text, "Result: Parcel( %8x %8x '", &exception, value) == 2 && !exception;
}

// A value that the boot program gave to the kernel. The properties with the same names can be changed by programs that
// hide root, this cannot.
static bool read_boot_value(const char *root, const char *name, char *value, size_t room)
{
    char path[PATH_MAX], text[16384], line[160];
    if (read_file(path_of(path, root, "/proc/bootconfig"), text, sizeof(text)) <= 0) return false;
    const int length = snprintf(line, sizeof(line), "androidboot.%s = \"", name);
    for (char *at = text; at; at = (at = strchr(at, '\n')) ? at + 1 : NULL) {
        if (strncmp(at, line, (size_t)length)) continue;
        at += length;
        const size_t end = strcspn(at, "\"\n");
        if (at[end] != '"' || end >= room) return false;
        memcpy(value, at, end);
        value[end] = 0;
        return true;
    }
    return false;
}

// Whether libsnapshot of Android has no update under way. Its file is a message of protobuf whose field 1 is the
// state. No field means none, and so does a phone that never had an update.
static enum MdrAnswer no_snapshots(const char *root)
{
    char path[PATH_MAX], text[4096];
    const ssize_t length = read_file(path_of(path, root, "/metadata/ota/state"), text, sizeof(text));
    if (length < 0) {
        // Without /metadata nothing is known.
        return errno == ENOENT && !access(path_of(path, root, "/metadata/ota"), F_OK) ? MDR_YES : MDR_UNKNOWN;
    }
    uint64_t state = 0;
    for (ssize_t at = 0; at < length;) {
        uint64_t part[2] = {0};       // the key and its value or length
        for (unsigned i = 0; i < 2; ++i) {
            for (unsigned shift = 0;; shift += 7) {
                if (at == length || shift > 63) return MDR_UNKNOWN;
                part[i] |= (uint64_t)(text[at] & 127) << shift;
                if (!(text[at++] & 128)) break;
            }
        }
        if (part[0] == 1 << 3) state = part[1];
        else if ((part[0] & 7) == 2 && part[1] <= (uint64_t)(length - at)) at += (ssize_t)part[1];
        else if (part[0] & 7 || part[0] < 8) return MDR_UNKNOWN;
    }
    return state ? MDR_NO : MDR_YES;
}

static void read_state(struct MdrAndroid *a)
{
    struct MdrInstallFacts *f = &a->facts;
    char path[PATH_MAX], word[64];
    uint64_t percent;
    uint32_t current, next, value;
    read_property(a->root, "ro.product.device", a->model, sizeof(a->model));
    read_property(a->root, "ro.build.version.incremental", a->release, sizeof(a->release));
    f->device = a->model;
    f->release = a->release;
    if (read_boot_value(a->root, "vbmeta.device_state", word, sizeof(word)))
        f->unlocked = strcmp(word, "unlocked") ? MDR_NO : MDR_YES;
    if (read_number(path_of(path, a->root, "/sys/class/power_supply/battery/capacity"), &percent) && percent <= 100)
        f->battery = (uint32_t)percent;
    // Both sources have to name the same slot, which also shows that the calls are understood.
    if (read_boot_value(a->root, "slot_suffix", word, sizeof(word)) && ask_boot(a->root, CURRENT_SLOT, 0, &current) &&
        current < 2 && word[0] == '_' && word[1] == (char)('a' + current) && !word[2]) {
        f->current_slot = word[1];
        if (ask_boot(a->root, ACTIVE_SLOT, 0, &next) && next < 2) f->next_slot = (char)('a' + next);
        if (ask_boot(a->root, IS_SUCCESSFUL, current, &value)) f->successful = value == 1 ? MDR_YES : MDR_NO;
        if (ask_boot(a->root, MERGE_STATUS, 0, &value)) f->merged = value ? MDR_NO : no_snapshots(a->root);
    }
}

// The device of the kernel under /data, such as dm-5
static bool find_mount(struct MdrAndroid *a, char name[NAME_MAX + 1])
{
    char path[PATH_MAX], real[PATH_MAX], *text = malloc(1 << 20), *line = text, *rest;
    bool found = false;
    if (!text || read_file(path_of(path, a->root, "/proc/mounts"), text, 1 << 20) <= 0) line = NULL;
    for (; line && *line; line = rest) {
        char device[256], place[256], type[32], options[2048];
        if ((rest = strchr(line, '\n'))) *rest++ = 0;
        // A later line covers an earlier one.
        if (sscanf(line, "%255s %255s %31s %2047s", device, place, type, options) != 4 || strcmp(place, "/data"))
            continue;
        a->facts.committed = strstr(options, "checkpoint=disable") ? MDR_NO : MDR_YES;
        a->facts.f2fs = strcmp(type, "f2fs") ? MDR_NO : MDR_UNKNOWN;
        found = realpath(path_of(path, a->root, "%s", device), real);
        if (found) snprintf(name, NAME_MAX + 1, "%s", strrchr(real, '/') + 1);
    }
    free(text);
    if (!found) a->facts.committed = MDR_UNKNOWN;
    return found;
}

static int open_device(const struct MdrAndroid *a, const char *name, int flags)
{
    char path[PATH_MAX];
    const int file = open(path_of(path, a->root, "/dev/block/%s", name), flags | O_CLOEXEC);
    return file >= 0 || errno != ENOENT ? file : open(path_of(path, a->root, "/dev/%s", name), flags | O_CLOEXEC);
}

// The layer under the file system, which has to be dm-default-key over all of the partition and without an offset
static enum MdrAnswer is_covered(const struct MdrAndroid *a, const char *name, const char *partition,
                                 uint64_t sectors)
{
    struct {
        struct dm_ioctl head;
        char rest[2048];
    } b = {.head = {.version = {4, 0, 0}, .data_size = sizeof(b), .data_start = sizeof(b.head),
                    .flags = DM_STATUS_TABLE_FLAG}};
    char path[PATH_MAX], word[32], cipher[64], key[256];
    unsigned major, minor, below_major, below_minor;
    unsigned long long iv, start;
    if (!read_word(path_of(path, a->root, "/sys/class/block/%s/dev", name), word, sizeof(word)) ||
        sscanf(word, "%u:%u", &major, &minor) != 2) return MDR_UNKNOWN;
    b.head.dev = makedev(major, minor);
    int control = open(path_of(path, a->root, "/dev/device-mapper"), O_RDWR | O_CLOEXEC);
    if (control < 0) control = open(path_of(path, a->root, "/dev/mapper/control"), O_RDWR | O_CLOEXEC);
    const bool answered = control >= 0 && !ioctl(control, DM_TABLE_STATUS, &b);
    if (control >= 0) close(control);
    if (!answered || b.head.flags & DM_BUFFER_FULL_FLAG || b.head.data_start != sizeof(b.head)) return MDR_UNKNOWN;
    struct dm_target_spec target;
    memcpy(&target, b.rest, sizeof(target));
    b.rest[sizeof(b.rest) - 1] = 0;
    return b.head.target_count == 1 && !target.sector_start &&
           !strncmp(target.target_type, "default-key", sizeof(target.target_type)) &&
           target.length == sectors && sscanf(b.rest + sizeof(target), "%63s %255s %llu %u:%u %llu", cipher, key, &iv,
                                              &below_major, &below_minor, &start) == 6 && !iv && !start &&
           read_word(path_of(path, a->root, "/sys/class/block/%s/dev", partition), word, sizeof(word)) &&
           sscanf(word, "%u:%u", &major, &minor) == 2 && major == below_major && minor == below_minor
           ? MDR_YES : MDR_NO;
}

static uint32_t get32(const uint8_t *p) { return p[0] | p[1] << 8 | p[2] << 16 | (uint32_t)p[3] << 24; }

// The superblock of F2FS, 1 KiB into the device that is mounted. fs/f2fs has the offsets.
static void read_file_system(struct MdrAndroid *a, const char *name, const char *disk)
{
    enum { AT = 1024, MAGIC = 0xf2f52010, FEATURE = 2180, DEVICES = 2201, ZONED = 2 };
    struct MdrInstallFacts *f = &a->facts;
    const uint8_t *s = a->page + AT;
    char path[PATH_MAX], word[32];
    uint64_t free_segments, ovp;
    struct statfs fs;
    const int file = open_device(a, name, O_RDONLY | O_DIRECT);
    const bool got = file >= 0 && pread(file, a->page, 4096, 0) == 4096;
    if (file >= 0) close(file);
    if (!got) return;
    // Blocks of 4 KiB, segments of 2 MiB, and no second device
    const bool known = get32(s) == MAGIC && get32(s + 16) == 12 && get32(s + 20) == 9 && !s[DEVICES];
    if (known && read_word(path_of(path, a->root, "/sys/fs/f2fs/features/pin_file"), word, sizeof(word)) &&
        !strcmp(word, "supported")) f->f2fs = MDR_YES;
    else f->f2fs = MDR_NO;
    if (!known) return;
    f->section_bytes = (uint64_t)get32(s + 24) * MDR_F2FS_SEGMENT;
    f->head_bytes = (uint64_t)get32(s + 80) * 4096;          // where the SIT starts
    if (read_word(path_of(path, a->root, "/sys/class/block/%s/queue/zoned", disk), word, sizeof(word)))
        f->conventional = strcmp(word, "none") || get32(s + FEATURE) & ZONED ? MDR_NO : MDR_YES;
    if (!statfs(path_of(path, a->root, "/data"), &fs)) f->free_bytes = (uint64_t)fs.f_bavail * (uint64_t)fs.f_bsize;
    if (read_number(path_of(path, a->root, "/sys/fs/f2fs/%s/free_segments", name), &free_segments) &&
        read_number(path_of(path, a->root, "/sys/fs/f2fs/%s/ovp_segments", name), &ovp) &&
        free_segments <= UINT32_MAX && ovp <= UINT32_MAX) {
        f->free_segments = (uint32_t)free_segments;
        f->ovp_segments = (uint32_t)ovp;
    }
}

// Open the units of the device that has this disk. Another device, such as one on USB, has nothing to say.
static bool open_units(struct MdrAndroid *a, const char *disk, unsigned *unit)
{
    char path[PATH_MAX], real[PATH_MAX], name[NAME_MAX + 1];
    unsigned home[3], at[3];
    unsigned long long number;
    if (!realpath(path_of(path, a->root, "/sys/class/block/%s/device", disk), real) ||
        sscanf(strrchr(real, '/'), "/%u:%u:%u:%llu", &home[0], &home[1], &home[2], &number) != 4 ||
        number >= MDR_ANDROID_UNITS) return false;
    *unit = (unsigned)number;
    DIR *list = opendir(path_of(path, a->root, "/sys/class/scsi_disk"));
    bool good = list;
    for (const struct dirent *e; good && (e = readdir(list));) {
        if (sscanf(e->d_name, "%u:%u:%u:%llu", &at[0], &at[1], &at[2], &number) != 4 || memcmp(home, at, sizeof(at)) ||
            number >= MDR_ANDROID_UNITS) continue;
        struct MdrAndroidUnit *u = &a->units[number];
        uint64_t sectors, block;
        good = only_entry(path_of(path, a->root, "/sys/class/scsi_disk/%s/device/block", e->d_name), name) &&
               read_number(path_of(path, a->root, "/sys/class/block/%s/size", name), &sectors) &&
               read_number(path_of(path, a->root, "/sys/class/block/%s/queue/logical_block_size", name), &block) &&
               block >= SECTOR && block <= 4096 && !(block & (block - 1)) &&
               (u->file = open_device(a, name, O_RDONLY | O_DIRECT)) > 0;
        if (!good) {
            u->file = 0;
            break;
        }
        snprintf(u->name, sizeof(u->name), "%s", name);
        u->block_bytes = (uint32_t)block;
        u->blocks = sectors * SECTOR / block;
    }
    if (list) closedir(list);
    a->queue.generation = good;
    return good;
}

struct Places {
    struct MdrAndroid *android;
    struct MdrStorageUnit misc_unit;
    uint64_t misc;
    unsigned data_unit, data_found, misc_found;
    uint64_t data_first, data_blocks; // of sectors, from sysfs
};

static bool visit(void *context, const struct MdrPartitionTable *table, enum MdrTableFault fault)
{
    struct Places *s = context;
    const uint32_t sectors = table->unit.block_bytes / SECTOR;
    (void)fault;                      // mdr_install_check reports it, and the list is empty
    for (uint32_t i = 0; i < table->count; ++i) {
        const struct MdrPartition *p = &table->list[i];
        if (mdr_partition_named(p, "misc")) {
            ++s->misc_found;
            s->misc_unit = table->unit;
            s->misc = p->first;
        }
        if (mdr_partition_named(p, "userdata") && ++s->data_found == 1 && table->unit.number == s->data_unit &&
            p->first * sectors == s->data_first && p->blocks * sectors == s->data_blocks) {
            s->android->data_table = *table;
            s->android->data = &s->android->data_table.list[i];
        }
    }
    return true;
}

static void read_storage(struct MdrAndroid *a)
{
    char path[PATH_MAX], real[PATH_MAX], name[NAME_MAX + 1], partition[NAME_MAX + 1];
    struct Places s = {.android = a};
    if (!find_mount(a, name) || !only_entry(path_of(path, a->root, "/sys/class/block/%s/slaves", name), partition) ||
        !realpath(path_of(path, a->root, "/sys/class/block/%s", partition), real)) return;
    *strrchr(real, '/') = 0;          // the directory of a partition is in that of its disk
    const char *disk = strrchr(real, '/') + 1;
    if (!read_number(path_of(path, a->root, "/sys/class/block/%s/start", partition), &s.data_first) ||
        !read_number(path_of(path, a->root, "/sys/class/block/%s/size", partition), &s.data_blocks)) return;
    a->facts.data_bytes = s.data_blocks * SECTOR;
    if (a->facts.f2fs != MDR_NO) read_file_system(a, name, disk);
    a->facts.covered = is_covered(a, name, partition, s.data_blocks);
    const bool scanned = open_units(a, disk, &s.data_unit) &&
                         mdr_disk_scan(&a->queue, a->page, &a->table, visit, &s);
    if (!scanned || s.data_found != 1) a->data = NULL;
    // The layer has to be over the partition that the table calls userdata.
    if (!a->data && a->facts.covered == MDR_YES) a->facts.covered = MDR_NO;
    // A command for recovery starts the partition, such as a factory reset.
    if (scanned && s.misc_found == 1 && mdr_queue_read(&a->queue, &s.misc_unit, s.misc, 1, a->page))
        a->facts.no_command = a->page[0] ? MDR_NO : MDR_YES;
}

void mdr_android_read(struct MdrAndroid *a, const char *root)
{
    memset(a, 0, sizeof(*a));
    a->root = root;
    a->queue.context = a;
    read_state(a);
    read_storage(a);
}

struct Named {
    const char *name;
    struct MdrStorageQueue *queue;
    struct MdrDisk *disk;
    struct MdrExtent *extent;
    unsigned found;
};

static bool visit_named(void *context, const struct MdrPartitionTable *table, enum MdrTableFault fault)
{
    struct Named *s = context;
    for (uint32_t i = 0; i < table->count; ++i)
        if (mdr_partition_named(&table->list[i], s->name) &&
            mdr_disk_partition(s->disk, s->extent, s->queue, table, &table->list[i])) ++s->found;
    return !fault;
}

bool mdr_android_partition(struct MdrAndroid *a, const char *name, struct MdrDisk *disk, struct MdrExtent *extent)
{
    struct Named s = {name, &a->queue, disk, extent, 0};
    return a->queue.generation && mdr_disk_scan(&a->queue, a->page, &a->table, visit_named, &s) && s.found == 1;
}

// The device of the kernel for these blocks of a unit, such as sda5
static bool find_partition(const struct MdrAndroid *a, const struct MdrAndroidUnit *u, uint64_t first, uint64_t blocks,
                           char name[NAME_MAX + 1])
{
    char path[PATH_MAX];
    const uint32_t sectors = u->block_bytes / SECTOR;
    bool found = false;
    DIR *list = opendir(path_of(path, a->root, "/sys/class/block/%s", u->name));
    for (const struct dirent *e; list && !found && (e = readdir(list));) {
        uint64_t start, size;
        found = !strncmp(e->d_name, u->name, strlen(u->name)) &&
                read_number(path_of(path, a->root, "/sys/class/block/%s/%s/start", u->name, e->d_name), &start) &&
                read_number(path_of(path, a->root, "/sys/class/block/%s/%s/size", u->name, e->d_name), &size) &&
                start == first * sectors && size == blocks * sectors;
        if (found) snprintf(name, NAME_MAX + 1, "%s", e->d_name);
    }
    if (list) closedir(list);
    return found;
}

bool mdr_android_unlock(struct MdrAndroid *a, const struct MdrStorageUnit *unit, uint64_t first, uint64_t blocks)
{
    struct MdrAndroidWindow *w = &a->window;
    char name[NAME_MAX + 1];
    int locked = 0, open = 0;
    mdr_android_lock(a);
    if (unit->number >= MDR_ANDROID_UNITS || !find_partition(a, &a->units[unit->number], first, blocks, name))
        return false;
    const int file = open_device(a, name, O_RDONLY);
    if (file < 0) return false;
    // Android can have the partitions of its system read-only. That is only a mark in the kernel.
    const bool ready = !ioctl(file, BLKROGET, &locked) && (!locked || !ioctl(file, BLKROSET, &open));
    const int writer = ready ? open_device(a, name, O_RDWR | O_DIRECT) : -1;
    if (writer < 0 && ready && locked) ioctl(file, BLKROSET, &locked);
    close(file);
    if (writer < 0) return false;
    *w = (struct MdrAndroidWindow){writer, locked, unit->number, first, blocks};
    return a->queue.writable = true;
}

void mdr_android_lock(struct MdrAndroid *a)
{
    const int locked = 1;
    if (a->window.file) {
        if (a->window.was_locked) ioctl(a->window.file, BLKROSET, &locked);
        close(a->window.file);
    }
    a->window = (struct MdrAndroidWindow){0};
    a->queue.writable = false;
}

void mdr_android_close(struct MdrAndroid *a)
{
    mdr_android_lock(a);
    for (unsigned i = 0; i < MDR_ANDROID_UNITS; ++i) if (a->units[i].file) close(a->units[i].file);
    a->queue.generation = 0;
}
