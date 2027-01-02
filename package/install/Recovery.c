// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

#define _GNU_SOURCE
#include "install/Recovery.h"

#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#define ENTRY "entry.img"
#define OLD "recovery.old"

enum { BLOCK = 4096, PIECE = MDR_STORAGE_PAGE, NAME = 24 };
static _Alignas(BLOCK) uint8_t now[PIECE], stock_piece[PIECE], entry_piece[PIECE];

static uint64_t size_of(const struct MdrRecovery *r) { return r->disk.blocks * r->disk.unit.block_bytes; }
static size_t piece_at(const struct MdrRecovery *r, uint64_t at)
{
    return size_of(r) - at < PIECE ? (size_t)(size_of(r) - at) : PIECE;
}

static bool find(struct MdrRecovery *r, char slot)
{
    const char name[] = {'r', 'e', 'c', 'o', 'v', 'e', 'r', 'y', '_', slot, 0};
    return mdr_android_partition(r->android, name, &r->disk, &r->extent) && !(BLOCK % r->disk.unit.block_bytes) &&
           !(size_of(r) % BLOCK);
}

static const char *copy_name(char name[NAME], char slot)
{
    snprintf(name, NAME, "recovery_%c.img", slot);
    return name;
}

static int open_copy(const struct MdrRecovery *r, const char *name)
{
    struct stat s;
    const int file = openat(r->folder, name, O_RDONLY | O_NOFOLLOW | O_CLOEXEC);
    if (file < 0 || (!fstat(file, &s) && S_ISREG(s.st_mode) && (uint64_t)s.st_size == size_of(r))) return file;
    close(file);
    errno = EINVAL;
    return -1;
}

// A whole block with a pass and nothing else, where the copy of the entry has zeros
static bool is_pass(const uint8_t *block, const uint8_t *entry)
{
    static const uint8_t zero[BLOCK];
    const size_t end = sizeof(struct MdrFilePass);
    return !memcmp(block, "MDRPASS1", 8) && !memcmp(block + end, zero, BLOCK - end) && !memcmp(entry, zero, BLOCK);
}

enum { IS_STOCK = 1, IS_ENTRY = 2, IS_EITHER = 4 };

// Compare the partition with the copies, block by block. A bit stays if it holds for every one of them.
static bool judge(const struct MdrRecovery *r, int stock, int entry, unsigned *is)
{
    *is = IS_STOCK | IS_EITHER | (entry < 0 ? 0 : IS_ENTRY);
    // The copies have to come from the flash as well, and not from the memory of the kernel.
    posix_fadvise(stock, 0, 0, POSIX_FADV_DONTNEED);
    if (entry >= 0) posix_fadvise(entry, 0, 0, POSIX_FADV_DONTNEED);
    for (uint64_t at = 0; at < size_of(r); at += PIECE) {
        const size_t bytes = piece_at(r, at);
        if (!disk_take(&r->disk, at, bytes, r->android->page, now) ||
            !file_take(stock, (int64_t)at, stock_piece, bytes) ||
            (entry >= 0 && !file_take(entry, (int64_t)at, entry_piece, bytes))) return false;
        for (size_t i = 0; i < bytes; i += BLOCK) {
            const bool old = !memcmp(now + i, stock_piece + i, BLOCK);
            const bool new = entry >= 0 && !memcmp(now + i, entry_piece + i, BLOCK);
            if (!old) *is &= ~(unsigned)IS_STOCK;
            if (!new) *is &= ~(unsigned)IS_ENTRY;
            if (!old && !new && (entry < 0 || !is_pass(now + i, entry_piece + i))) *is &= ~(unsigned)IS_EITHER;
        }
    }
    return true;
}

// Write the blocks that differ from a copy.
static bool write_copy(struct MdrRecovery *r, int file)
{
    if (!mdr_android_unlock(r->android, &r->disk.unit, r->extent.first, r->extent.blocks) ||
        !mdr_disk_unlock(&r->disk)) return false;
    for (uint64_t at = 0; at < size_of(r); at += PIECE) {
        const size_t bytes = piece_at(r, at);
        if (!disk_take(&r->disk, at, bytes, r->android->page, now) ||
            !file_take(file, (int64_t)at, entry_piece, bytes)) return false;
        for (size_t i = 0; i < bytes; i += BLOCK)
            if (memcmp(now + i, entry_piece + i, BLOCK) &&
                !disk_give(&r->disk, at + i, BLOCK, false, r->android->page, entry_piece + i)) return false;
    }
    return mdr_disk_flush(&r->disk) == MDR_DISK_DONE;
}

static int restore_slot(struct MdrRecovery *r, char slot)
{
    char name[NAME];
    unsigned is;
    int code = STUCK;
    const enum MdrAnswer lent = recovery_lent(r->folder, slot);
    if (lent == MDR_NO) return GOOD;
    printf("recovery_%c: ", slot);
    if (lent != MDR_YES || !find(r, slot)) return say(STUCK, "problem: layout");
    const int stock = open_copy(r, copy_name(name, slot)), entry = open_copy(r, ENTRY);
    if (stock < 0 || !judge(r, stock, entry, &is)) failed("compare");
    else if (is & IS_STOCK) code = say(GOOD, "is as it was");
    else if (entry < 0) say(STUCK, "problem: " ENTRY " is gone, so nobody knows what the partition has");
    else if (!(is & IS_EITHER)) code = say(GOOD, "was written by another program since, and stays like that");
    else if (!write_copy(r, stock) || !judge(r, stock, entry, &is) || !(is & IS_STOCK)) failed("restore");
    else code = say(GOOD, "was restored");
    mdr_android_lock(r->android);
    if (stock >= 0) close(stock);
    if (entry >= 0) close(entry);
    if (code) return code;
    // What another program wrote is newer than the copy, which stays until the next time in case somebody wants it.
    return (is & IS_STOCK ? unlinkat(r->folder, name, 0) : renameat(r->folder, name, r->folder, OLD))
           ? failed(name), STUCK : GOOD;
}

enum MdrAnswer recovery_lent(int folder, char slot)
{
    char name[NAME];
    if (folder < 0) return errno == ENOENT ? MDR_NO : MDR_UNKNOWN;
    if (!faccessat(folder, copy_name(name, slot), F_OK, AT_SYMLINK_NOFOLLOW)) return MDR_YES;
    return errno == ENOENT ? MDR_NO : MDR_UNKNOWN;
}

int recovery_restore(struct MdrRecovery *r)
{
    const int a = restore_slot(r, 'a'), b = restore_slot(r, 'b');
    if (a || b) return STUCK;
    // Not before both were put back, as both can need the entry. The others are copies that were not finished.
    static const char *const names[] = {ENTRY, ENTRY ".new", "recovery_a.img.new", "recovery_b.img.new"};
    int code = GOOD;
    for (unsigned i = 0; i < sizeof(names) / sizeof(*names); ++i)
        if (unlinkat(r->folder, names[i], 0) && errno != ENOENT) failed(names[i]), code = STUCK;
    return code;
}

static uint64_t up(uint64_t value, uint64_t step) { return (value + step - 1) / step * step; }

// The boot program reads the last 64 bytes of the partition, which say where it finds the signature, and it does not
// start an image without them even if the phone is unlocked. So neither may be written over.
bool recovery_fits(struct MdrRecovery *r, char slot, uint64_t image, uint64_t record)
{
    enum { FOOTER = 64, OFFSET = 20 };
    if (!find(r, slot) || !disk_take(&r->disk, size_of(r) - BLOCK, BLOCK, r->android->page, now)) return false;
    const uint8_t *f = now + BLOCK - FOOTER;
    uint64_t end = size_of(r), signature = 0;
    for (unsigned i = 0; i < 8; ++i) signature = signature << 8 | f[OFFSET + i];
    if (!memcmp(f, "AVBf", 4) && signature < end) end = signature;
    return image && image <= end && up(image, MDR_RECORD_STEP) + record <= end;
}

static void lay(uint8_t *piece, uint64_t at, size_t bytes, uint64_t place, const uint8_t *data, size_t length)
{
    const uint64_t first = at > place ? at : place;
    const uint64_t end = at + bytes < place + length ? at + bytes : place + length;
    if (first >= end) return;
    if (data) memcpy(piece + (first - at), data + (first - place), (size_t)(end - first));
    else memset(piece + (first - at), 0, (size_t)(end - first));
}

// Make both copies. Returns false if something could not be read or written, or if the partition has a record.
static bool make_copies(const struct MdrRecovery *r, int image, uint64_t length, const uint8_t *map, size_t map_bytes,
                        int stock, int entry)
{
    for (uint64_t at = 0; at < size_of(r); at += PIECE) {
        const size_t bytes = piece_at(r, at);
        if (!disk_take(&r->disk, at, bytes, r->android->page, now)) return false;
        if (at && !(at % MDR_RECORD_STEP) && !memcmp(now + MDR_RECORD_MAP, "MDRFILE2", 8)) return errno = EEXIST, false;
        if (!file_give(stock, now, bytes)) return false;
        const size_t part = at >= length ? 0 : length - at < bytes ? (size_t)(length - at) : bytes;
        if (part && !file_take(image, (int64_t)at, now, part)) return false;
        lay(now, at, bytes, length, NULL, (size_t)(up(length, BLOCK) - length));
        const uint64_t end = r->record + MDR_RECORD_MAP + map_bytes;
        lay(now, at, bytes, r->record, NULL, MDR_RECORD_MAP);
        lay(now, at, bytes, r->record + MDR_RECORD_MAP, map, map_bytes);
        lay(now, at, bytes, end, NULL, (size_t)(up(end, BLOCK) - end));
        if (!file_give(entry, now, bytes)) return false;
    }
    return !fsync(stock) && !fsync(entry);
}

static int create_copy(const struct MdrRecovery *r, const char *name)
{
    return openat(r->folder, name, O_CREAT | O_TRUNC | O_WRONLY | O_NOFOLLOW | O_CLOEXEC, 0600);
}

static bool keep_copies(struct MdrRecovery *r, char slot, int image, uint64_t length, const void *map, size_t bytes)
{
    char name[NAME], other[NAME + 4];
    snprintf(other, sizeof(other), "%s.new", copy_name(name, slot));
    const int stock = create_copy(r, other), entry = create_copy(r, ENTRY ".new");
    const bool made = stock >= 0 && entry >= 0 && make_copies(r, image, length, map, bytes, stock, entry);
    const int error = errno;
    if (stock >= 0) close(stock);
    if (entry >= 0) close(entry);
    errno = error;
    // The copy of the old contents comes last, as it is what counts. Android mounts F2FS so that fsync does not wait
    // for the flash, and only syncfs does.
    if (made && !renameat(r->folder, ENTRY ".new", r->folder, ENTRY) && !renameat(r->folder, other, r->folder, name))
        return !syncfs(r->folder);
    return false;
}

int recovery_lend(struct MdrRecovery *r, char slot, const char *path, const void *map, size_t bytes)
{
    char name[NAME];
    struct stat s;
    unsigned is = 0;
    const int image = open(path, O_RDONLY | O_CLOEXEC);
    if (image < 0 || fstat(image, &s)) return failed(path);
    if (!recovery_fits(r, slot, (uint64_t)s.st_size, MDR_RECORD_MAP + up(bytes, BLOCK)))
        return close(image), say(REFUSED, "problem: entry");
    r->record = up((uint64_t)s.st_size, MDR_RECORD_STEP);
    const bool kept = keep_copies(r, slot, image, (uint64_t)s.st_size, map, bytes);
    close(image);
    if (!kept) {
        failed("copy of recovery");
        return recovery_restore(r) ? STUCK : REFUSED;
    }
    const int stock = open_copy(r, copy_name(name, slot)), entry = open_copy(r, ENTRY);
    bool good = stock >= 0 && entry >= 0 && judge(r, stock, entry, &is) && is & IS_STOCK;
    good = good && write_copy(r, entry) && judge(r, stock, entry, &is) && is & IS_ENTRY;
    if (!good) failed("recovery");
    if (stock >= 0) close(stock);
    if (entry >= 0) close(entry);
    return good ? GOOD : recovery_restore(r) ? STUCK : REFUSED;
}

bool recovery_seal(struct MdrRecovery *r, const struct MdrFilePass *pass)
{
    memset(now, 0, BLOCK);
    if (pass) memcpy(now, pass, sizeof(*pass));
    return disk_give(&r->disk, r->record, BLOCK, true, r->android->page, now) &&
           mdr_disk_flush(&r->disk) == MDR_DISK_DONE;
}
