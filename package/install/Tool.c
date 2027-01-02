// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// The program that root runs under Android. It keeps one large file in the data partition for the disk of iOS, and for
// each change to iOS it lends it the recovery partition of the current slot, which says where that file is. Nothing
// else is written. Every command can be stopped at any time and given again. docs/install.md has the design.
//
//   mdr-install check IMAGE          whether the phone can take iOS, and how large the disk can be
//   mdr-install list                 what is changed on this phone, and the command that takes it back
//   mdr-install create IMAGE GIB     make the file and write its map
//   mdr-install write CONTENTS       write the disk of iOS into it, which can take long
//   mdr-install verify               whether the file still is where it was made
//   mdr-install switch IMAGE         lend the recovery partition and stop the data partition. A restart has to follow.
//   mdr-install restore              put the recovery partition back, at each start of Android
//   mdr-install remove               put it back and delete the file
//
// IMAGE starts iOS from the recovery partition, and CONTENTS is a file of tools/install_disk.py or - for the input. The
// results are in install/Tool.h.
#define _GNU_SOURCE
#include "install/Contents.h"
#include "install/FileRecord.h"
#include "install/Recovery.h"

#include <errno.h>
#include <fcntl.h>
#include <linux/f2fs.h>
#include <linux/fiemap.h>
#include <linux/fs.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/file.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <sys/statfs.h>
#include <sys/xattr.h>
#include <unistd.h>

#define FOLDER "/data/unixnu"
#define DISK "ios.img"
#define MAP "ios.map"
#define MARK "trusted.unixnu"

enum {
    STEP = 1 << 30,                   // bytes of one call of fallocate
    TRIES = 20,                       // for each, as F2FS gives up when it has to clean for long
    QUIET = 4, PAUSE = 500000         // so many equal readings with this many microseconds between them
};

// Static, as nothing may be fetched from the data partition after it was stopped
static struct MdrAndroid phone;
static struct MdrInstallResult result;
static uint8_t saved[MDR_MAP_BYTES + 1], made[MDR_MAP_BYTES];
static struct MdrFilePart parts[MDR_FILE_EXTENTS];
static struct MdrExtent extents[MDR_FILE_EXTENTS];
static size_t saved_bytes, made_bytes;
static struct MdrDisk disk;           // of the file, after open_disk
static uint8_t record[MDR_RECORD_BYTES];
static int folder = -1;

static const char *const problems[] = {
    "device", "release", "capacity", "locked", "battery", "slot", "update", "command", "read", "table", "layout",
    "files", "zones", "encryption", "space"};

// Judge the phone. Problems in ignored are not reported. Without an image nothing is said about its size.
static bool suits(const char *image, uint32_t ignored)
{
    struct MdrRecovery recovery = {.android = &phone};
    struct stat s;
    if (!image) phone.facts.entry_bytes = 1;
    else if (!stat(image, &s) && S_ISREG(s.st_mode)) phone.facts.entry_bytes = (uint64_t)s.st_size;
    mdr_install_check(&result, &phone.facts, &phone.queue, phone.page, &phone.table);
    result.problems &= ~ignored;
    for (unsigned i = 0; i < sizeof(problems) / sizeof(*problems); ++i)
        if (result.problems & 1u << i) printf("problem: %s\n", problems[i]);
    if (result.problems & MDR_INSTALL_TABLE) printf("unit %u, fault %u\n", result.unit, result.fault);
    if (result.problems & MDR_INSTALL_LAYOUT) printf("partition %s\n", result.partition ? result.partition : "?");
    if (result.problems || !phone.data) return false;
    // The map that is made later can be the longest one, and an update can change the slot.
    return !image || (recovery_fits(&recovery, 'a', phone.facts.entry_bytes, MDR_RECORD_BYTES) &&
                      recovery_fits(&recovery, 'b', phone.facts.entry_bytes, MDR_RECORD_BYTES)) ||
           say(false, "problem: entry");
}

// One program at a time. errno says why it did not work.
static bool open_folder(void)
{
    const int file = open(FOLDER, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
    if (file < 0) return false;
    if (!flock(file, LOCK_EX | LOCK_NB)) return folder = file, true;
    close(file);
    errno = EBUSY;
    return false;
}

// Where the file is now, as a map in made. After the file system was stopped, sync only gives an error.
static enum MdrFileFault locate(int file, bool sync)
{
    enum { PIECES = 512 };
    static _Alignas(struct fiemap) uint8_t room[sizeof(struct fiemap) + PIECES * sizeof(struct fiemap_extent)];
    struct fiemap *ask = (struct fiemap *)room;
    struct stat s;
    size_t count = 0;
    uint64_t at = 0;
    bool last = false;
    if (fstat(file, &s)) return MDR_FILE_READ;
    while (!last) {
        *ask = (struct fiemap){.fm_start = at, .fm_length = FIEMAP_MAX_OFFSET - at, .fm_extent_count = PIECES,
                               .fm_flags = sync ? FIEMAP_FLAG_SYNC : 0};
        if (ioctl(file, FS_IOC_FIEMAP, ask)) return MDR_FILE_READ;
        if (!ask->fm_mapped_extents) break;
        for (uint32_t i = 0; i < ask->fm_mapped_extents; ++i) {
            const struct fiemap_extent *e = &ask->fm_extents[i];
            struct MdrFilePart *p = count ? &parts[count - 1] : NULL;
            last = e->fe_flags & FIEMAP_EXTENT_LAST;
            at = e->fe_logical + e->fe_length;
            if (p && p->start + p->bytes == e->fe_logical && p->place + p->bytes == e->fe_physical) {
                p->bytes += e->fe_length;
                p->flags |= e->fe_flags;
                continue;
            }
            if (count == MDR_FILE_EXTENTS) return MDR_FILE_FORMAT;
            parts[count++] = (struct MdrFilePart){e->fe_logical, e->fe_physical, e->fe_length, e->fe_flags};
        }
    }
    return mdr_map_make(made, &made_bytes, parts, count, (uint64_t)s.st_size, &phone.data_table, phone.data,
                        phone.facts.head_bytes);
}

static bool read_mark(int file, struct MdrFileMark *mark)
{
    struct stat s;
    long generation = 0;              // the kernel writes an int
    if (fstat(file, &s) || ioctl(file, FS_IOC_GETVERSION, &generation)) return false;
    *mark = (struct MdrFileMark){.number = s.st_ino, .generation = (uint32_t)generation};
    return true;
}

static bool set_flag(int file, int flag, bool on)
{
    int flags;
    if (ioctl(file, FS_IOC_GETFLAGS, &flags)) return false;
    if (!(flags & flag) == !on) return true;
    flags = (on ? flags | flag : flags & ~flag) & FS_FL_USER_MODIFIABLE;
    return !ioctl(file, FS_IOC_SETFLAGS, &flags);
}

// Write all of a file under another name first, so that there is the old one, the new one or none.
static bool write_whole(int where, const char *name, const void *data, size_t bytes)
{
    char other[32];
    snprintf(other, sizeof(other), "%s.new", name);
    const int file = openat(where, other, O_CREAT | O_TRUNC | O_WRONLY | O_NOFOLLOW | O_CLOEXEC, 0600);
    size_t done = 0;
    ssize_t wrote = 1;
    if (file < 0) return false;
    while (done < bytes && (wrote = write(file, (const uint8_t *)data + done, bytes - done)) > 0) done += (size_t)wrote;
    const bool good = done == bytes && !fsync(file);
    return !close(file) && good && !renameat(where, other, where, name) && !fsync(where);
}

// The length, or 0. Files of room bytes are too long.
static size_t read_whole(int where, const char *name, void *data, size_t room)
{
    const int file = openat(where, name, O_RDONLY | O_NOFOLLOW | O_CLOEXEC);
    size_t done = 0;
    ssize_t got = 1;
    if (file < 0) return 0;
    while (done < room && (got = read(file, (uint8_t *)data + done, room - done)) > 0) done += (size_t)got;
    close(file);
    return got || done == room ? 0 : done;
}

enum Place { KEPT, NONE, UNFINISHED, GONE, REPLACED, LOOSE, MOVED, UNKNOWN };
static const char *const places[] = {
    [KEPT] = "kept",
    [NONE] = "none: there is no file for iOS",
    [UNFINISHED] = "unfinished: the file was not made to its end. Remove it.",
    [GONE] = "gone: the file was deleted, and the disk of iOS with it",
    [REPLACED] = "replaced: this is another file, and the disk of iOS is lost",
    [LOOSE] = "loose: the file system may move the file, so it cannot be used",
    [MOVED] = "moved: the file changed its place, so the disk of iOS is damaged. No new map is made.",
    [UNKNOWN] = "unknown: the file could not be read"};

// Compare the places of the file with the map of the installation, which is in saved.
static enum Place compare_places(int file, bool sync)
{
    const enum MdrFileFault fault = locate(file, sync);
    if (fault == MDR_FILE_READ) return UNKNOWN;
    return fault || made_bytes != saved_bytes || memcmp(made, saved, made_bytes) ? MOVED : KEPT;
}

static enum Place compare(int file)
{
    struct MdrFileMark now, mark;
    int flags;
    if (!read_mark(file, &now) || ioctl(file, FS_IOC_GETFLAGS, &flags)) return UNKNOWN;
    memcpy(now.map, ((const struct MdrFileHeader *)saved)->digest, sizeof(now.map));
    const ssize_t bytes = fgetxattr(file, MARK, &mark, sizeof(mark));
    if (bytes < 0 && errno != ENODATA && errno != ERANGE) return UNKNOWN;
    if (bytes != sizeof(mark) || memcmp(&mark, &now, sizeof(mark))) return REPLACED;
    const enum Place place = compare_places(file, true);
    if (place) return place;
    if (!(flags & FS_NOCOW_FL)) return LOOSE;                   // how F2FS reports a pinned file
    // This flag only keeps programs from deleting the file, so it can be set again.
    return set_flag(file, FS_IMMUTABLE_FL, true) ? KEPT : UNKNOWN;
}

static enum Place look(int *file)
{
    *file = -1;
    if (folder < 0) return errno == ENOENT ? NONE : UNKNOWN;
    saved_bytes = read_whole(folder, MAP, saved, sizeof(saved));
    *file = openat(folder, DISK, O_RDONLY | O_NOFOLLOW | O_CLOEXEC);
    if (*file < 0 && errno != ENOENT) return UNKNOWN;
    if (saved_bytes < sizeof(struct MdrFileHeader)) {
        if (!faccessat(folder, MAP, F_OK, AT_SYMLINK_NOFOLLOW)) return UNKNOWN;
        return *file < 0 ? NONE : UNFINISHED;
    }
    return *file < 0 ? GONE : compare(*file);
}

// The disk in the file, whose map has to be in saved
static enum MdrFileFault find_disk(void)
{
    uint8_t witness[32];
    return mdr_file_witness(&disk, witness, extents, MDR_FILE_EXTENTS, &phone.queue, phone.page, &phone.table, saved,
                            saved_bytes);
}

static bool open_disk(void)
{
    const enum MdrFileFault fault = find_disk();
    if (fault) printf("failed: disk: fault %u\n", fault);
    return !fault;
}

// Let it be written, through the data partition and not through its file system, which would encrypt.
static bool unlock_disk(void)
{
    return mdr_android_unlock(&phone, &phone.data_table.unit, phone.data->first, phone.data->blocks) &&
           mdr_disk_unlock(&disk);
}

static int check(const char *image)
{
    const bool good = suits(image, 0);
    printf("reserve %llu\nroom %llu\nready %llu\nsizes", (unsigned long long)result.reserve,
           (unsigned long long)result.room, (unsigned long long)result.ready);
    for (uint32_t i = 0; i < result.sizes; ++i) printf(" %llu", (unsigned long long)mdr_install_sizes[i] >> 30);
    return say(good ? GOOD : REFUSED, "");
}

// Everything between an empty file and its map. The map comes last, so a file without one was not finished.
static int fill(int file, uint64_t bytes)
{
    uint32_t pin = 1;
    struct MdrFileMark mark;
    struct statfs fs;
    if (ioctl(file, F2FS_IOC_SET_PIN_FILE, &pin) < 0) return failed("pin");
    for (uint64_t at = 0; at < bytes; at += STEP) {
        int tries = 0;
        while (fallocate(file, 0, (off_t)at, STEP)) if (errno != EAGAIN || ++tries == TRIES) return failed("allocate");
        printf("allocated %llu of %llu\n", (unsigned long long)(at + STEP) >> 30, (unsigned long long)bytes >> 30);
    }
    if (fsync(file) || syncfs(file)) return failed("sync");
    if (fstatfs(file, &fs)) return failed("size");
    if ((uint64_t)fs.f_bavail * (uint64_t)fs.f_bsize < result.reserve) return say(REFUSED, "problem: space");
    const enum MdrFileFault fault = locate(file, true);
    if (fault) {
        printf("failed: map: fault %u\n", fault);
        return REFUSED;
    }
    // The code of the other side checks the map before it is trusted. The blocks can have an older disk of iOS.
    memcpy(saved, made, saved_bytes = made_bytes);
    if (!open_disk()) return REFUSED;
    const bool empty = unlock_disk() && contents_reset(&disk, phone.page);
    mdr_android_lock(&phone);
    if (!empty) return failed("reset");
    if (!read_mark(file, &mark)) return failed("mark");
    memcpy(mark.map, ((const struct MdrFileHeader *)made)->digest, sizeof(mark.map));
    if (fsetxattr(file, MARK, &mark, sizeof(mark), 0) || !set_flag(file, FS_IMMUTABLE_FL, true) || fsync(file))
        return failed("mark");
    return write_whole(folder, MAP, made, made_bytes) && !syncfs(file) ? GOOD : failed("map");
}

static int delete_all(void)
{
    const int file = openat(folder, DISK, O_RDONLY | O_NOFOLLOW | O_CLOEXEC);
    if (file >= 0) {
        const bool unlocked = set_flag(file, FS_IMMUTABLE_FL, false);
        close(file);
        if (!unlocked) return failed("unlock");
    }
    // The map goes last, so that what was interrupted is not taken for a phone without iOS.
    static const char *const names[] = {DISK, MAP ".new", "recovery.old", MAP};
    for (unsigned i = 0; i < sizeof(names) / sizeof(*names); ++i)
        if (unlinkat(folder, names[i], 0) && errno != ENOENT) return failed(names[i]);
    if (rmdir(FOLDER) && errno != ENOENT && errno != ENOTEMPTY) return failed(FOLDER);
    return GOOD;
}

static int create(const char *image, const char *size)
{
    char *end;
    const uint64_t bytes = strtoull(size, &end, 10) << 30;
    bool offered = false;
    if (!suits(image, 0)) return REFUSED;
    for (uint32_t i = 0; i < result.sizes; ++i) offered |= !*end && mdr_install_sizes[i] == bytes;
    if (!offered) return say(REFUSED, "problem: size");
    if (mkdir(FOLDER, 0700) && errno != EEXIST) return failed(FOLDER);
    if (!open_folder()) return failed(FOLDER);
    int file;
    const enum Place before = look(&file);
    if (before == UNFINISHED) {
        // What an interrupted call left behind. A disk of iOS whose map was deleted looks the same from outside, but
        // there the file is whole.
        enum MdrFileFault fault = locate(file, true);
        memcpy(saved, made, saved_bytes = made_bytes);
        if (!fault) fault = find_disk();
        const enum MdrFinished state = fault ? MDR_DISK_EMPTY : contents_finished(&disk, phone.page);
        if (fault == MDR_FILE_READ || state == MDR_DISK_FINISHED || state == MDR_DISK_UNREADABLE)
            return say(REFUSED, "problem: there is a disk of iOS whose map is gone. Remove it first.");
        close(file);
        if (delete_all()) return REFUSED;
        if (mkdir(FOLDER, 0700) && errno != EEXIST) return failed(FOLDER);
        close(folder);
        if (!open_folder()) return failed(FOLDER);
    } else if (before != NONE) return say(REFUSED, "problem: there is a file already");
    file = openat(folder, DISK, O_CREAT | O_EXCL | O_RDWR | O_NOFOLLOW | O_CLOEXEC, 0600);
    if (file < 0) return failed(DISK);
    const int code = fill(file, bytes);
    close(file);
    if (code) {
        delete_all();
        return code;
    }
    int again;
    const enum Place place = look(&again);
    return say(place ? REFUSED : GOOD, places[place]);
}

static const char *const states[] = {[MDR_DISK_EMPTY] = "empty", [MDR_DISK_FINISHED] = "finished",
                                    [MDR_DISK_OTHER] = "other contents", [MDR_DISK_UNREADABLE] = "unreadable"};

static int verify(void)
{
    int file;
    if (!phone.data) return say(REFUSED, "problem: layout");
    open_folder();
    const enum Place place = look(&file);
    if (place) return say(REFUSED, places[place]);
    if (!open_disk()) return REFUSED;
    printf("%s\ndisk: %s\n", places[place], states[contents_finished(&disk, phone.page)]);
    return GOOD;
}

// Everything that this program ever changes on a phone, whether it is changed now, and how to take it back
static int list(void)
{
    static const char *const answers[] = {[MDR_UNKNOWN] = "unknown", [MDR_NO] = "no", [MDR_YES] = "yes"};
    static const char *const words[] = {"yes", "no", "begun", "lost", "lost", "loose", "moved", "unknown"};
    int file;
    open_folder();
    const int error = errno;
    const enum Place place = look(&file);
    const char *contents = place == NONE || place == UNFINISHED ? "no" : "unknown";
    if (place == KEPT && phone.data && open_disk()) {
        const enum MdrFinished state = contents_finished(&disk, phone.page);
        contents = state == MDR_DISK_FINISHED ? "yes" : state == MDR_DISK_EMPTY ? "no" : "unknown";
    }
    printf("change file %s undo remove\nchange disk %s undo remove\n", words[place], contents);
    for (char slot = 'a'; slot <= 'b'; ++slot) {
        errno = error;
        printf("change recovery_%c %s undo restore\n", slot, answers[recovery_lent(folder, slot)]);
    }
    return GOOD;
}

static int write_contents(const char *path)
{
    int file;
    if (!suits(NULL, MDR_INSTALL_SPACE)) return REFUSED;
    open_folder();
    const enum Place place = look(&file);
    if (place) return say(REFUSED, places[place]);
    if (!open_disk()) return REFUSED;
    const enum MdrFinished state = contents_finished(&disk, phone.page);
    // iOS keeps its data in there.
    if (state == MDR_DISK_FINISHED) return say(GOOD, "finished before, and nothing was written");
    if (state != MDR_DISK_EMPTY) return say(REFUSED, "problem: the file has something else");
    const int contents = strcmp(path, "-") ? open(path, O_RDONLY | O_CLOEXEC) : 0;
    if (contents < 0) return failed(path);
    const int code = unlock_disk() ? contents_write(&disk, contents, phone.page) : failed("unlock");
    mdr_android_lock(&phone);
    return code ? code : say(GOOD, "finished");
}

static int give_back(void)
{
    struct MdrRecovery recovery = {.android = &phone, .folder = folder};
    return folder < 0 ? errno == ENOENT ? GOOD : failed(FOLDER) : recovery_restore(&recovery);
}

static int restore(void)
{
    open_folder();
    const int error = errno;
    bool lent = false;
    for (char slot = 'a'; slot <= 'b'; ++slot) {
        errno = error;
        lent |= recovery_lent(folder, slot) != MDR_NO;
    }
    errno = error;
    const int code = give_back();
    return code || lent ? code : say(GOOD, "nothing to restore");
}

static int remove_all(void)
{
    int file;
    if (!open_folder()) return errno == ENOENT ? say(GOOD, "removed") : failed(FOLDER);
    const int code = give_back();
    if (code) return code;
    // If the file is somewhere else now, its old blocks are not ours.
    if (phone.data && !look(&file) && open_disk()) {
        const bool reset = unlock_disk() && contents_reset(&disk, phone.page);
        mdr_android_lock(&phone);
        if (!reset) return failed("reset");
    }
    return delete_all() ? REFUSED : say(GOOD, "removed");
}

// The superblock is written once more behind the back of the call that stops the file system.
static bool settled(uint8_t witness[32])
{
    uint8_t before[32];
    for (unsigned same = 0, tries = 0; tries < 40; ++tries) {
        if (mdr_file_witness(&disk, witness, extents, MDR_FILE_EXTENTS, &phone.queue, phone.page, &phone.table, saved,
                             saved_bytes)) return false;
        same = tries && !memcmp(before, witness, sizeof(before)) ? same + 1 : 0;
        if (same == QUIET) return true;
        memcpy(before, witness, sizeof(before));
        usleep(PAUSE);
    }
    return false;
}

// After the data partition was stopped. Only a pass that the other side takes may stay.
static int leave_pass(struct MdrRecovery *recovery, int file)
{
    struct MdrFilePass pass;
    uint8_t witness[32];
    // The file was open all the time, so it is the same one. Most calls of ioctl fail now, but not this one.
    const enum Place place = compare_places(file, false);
    if (place) return say(STOPPED, places[place]);
    if (!settled(witness)) return say(STOPPED, "failed: the data partition does not come to rest");
    mdr_pass_make(&pass, (const struct MdrFileHeader *)saved, witness);
    const enum MdrFileFault fault = !recovery_seal(recovery, &pass) ? MDR_FILE_READ :
        mdr_record_open(&disk, extents, MDR_FILE_EXTENTS, &phone.queue, phone.page, &phone.table, record);
    if (!fault) return say(GOOD, "ready: restart now");
    recovery_seal(recovery, NULL);
    printf("failed: pass: fault %u\n", fault);
    return STOPPED;
}

static int change(const char *image)
{
    struct MdrRecovery recovery = {.android = &phone};
    int file;
    // The file has taken its space already, and nothing long follows.
    if (!suits(image, MDR_INSTALL_SPACE | MDR_INSTALL_BATTERY)) return REFUSED;
    open_folder();
    const enum Place place = look(&file);
    if (place) return say(REFUSED, places[place]);
    if (!open_disk()) return REFUSED;
    if (contents_finished(&disk, phone.page) != MDR_DISK_FINISHED)
        return say(REFUSED, "problem: the disk is not finished");
    recovery.folder = folder;
    int code = give_back();
    if (!code) code = recovery_lend(&recovery, phone.facts.current_slot, image, saved, saved_bytes);
    if (code) return code;
    // The program itself can be on the data partition.
    uint32_t how = F2FS_GOING_DOWN_FULLSYNC;
    if (!mlockall(MCL_CURRENT | MCL_FUTURE) && !ioctl(file, F2FS_IOC_SHUTDOWN, &how))
        return leave_pass(&recovery, file);
    failed("stop");
    return give_back() ? STUCK : REFUSED;
}

static const struct Command {
    const char *name, *words;
    int count;
} commands[] = {{"check", "IMAGE", 1}, {"list", "", 0}, {"create", "IMAGE GIB", 2}, {"write", "CONTENTS", 1},
                {"verify", "", 0}, {"switch", "IMAGE", 1}, {"restore", "", 0}, {"remove", "", 0}};

int main(int count, char **words)
{
    enum { CHECK, LIST, CREATE, WRITE, VERIFY, SWITCH, RESTORE, REMOVE, COMMANDS };
    unsigned what = 0;
    setvbuf(stdout, NULL, _IONBF, 0);
    while (what < COMMANDS && (count != commands[what].count + 2 || strcmp(words[1], commands[what].name))) ++what;
    if (what == COMMANDS) {
        for (const struct Command *c = commands; c < commands + COMMANDS; ++c)
            printf("mdr-install %s %s\n", c->name, c->words);
        return WRONG_CALL;
    }
    mdr_android_read(&phone, "");
    switch (what) {
    case CHECK: return check(words[2]);
    case LIST: return list();
    case CREATE: return create(words[2], words[3]);
    case WRITE: return write_contents(words[2]);
    case VERIFY: return verify();
    case SWITCH: return change(words[2]);
    case REMOVE: return remove_all();
    default: return restore();
    }
}
