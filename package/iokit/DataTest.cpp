// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Runs links/DataTest.h on the data volume of the virtual board, after XNU has mounted it and before launchd starts.
//
//   mdr-data-rounds=N  look whether the rounds of the start before are there, then do rounds until N are done
//   mdr-data-fill=1    after them fill the volume, look again, and give the space back. With 2 the volume stays full.
//
// UniXNU only gets here with gpu-addon=1. The test needs a partition for the mark, which only VirtualStorage.cpp can
// offer, so nothing happens on a phone.
#include <IOKit/IOLib.h>
#include <pexpert/pexpert.h>
#include <sys/errno.h>
#include <sys/fcntl.h>
#include <sys/vnode.h>
#include "iokit/VirtualStorage.h"
#include "links/DataTest.h"

extern "C" vfs_context_t vfs_context_current(void);

static const char *const kinds[] = {"log", "new", "pages", "fill"};

// Call with the file open. It is made if that is allowed.
template <typename Work>
static int with(MdrDataKind kind, uint32_t number, int flags, Work work)
{
    char path[64];
    snprintf(path, sizeof(path), "/private/var/mdr-data.%s.%u", kinds[kind], number);
    vfs_context_t context = vfs_context_current();
    vnode_t file = nullptr;
    int error = vnode_open(path, flags | O_NOFOLLOW, 0600, 0, &file, context);
    if (error) return error;
    error = work(file, context);
    const int closed = vnode_close(file, flags & FWRITE, context);
    return error ? error : closed;
}

static int transfer(enum uio_rw way, vnode_t file, vfs_context_t context, void *data, uint64_t offset, uint32_t bytes)
{
    int left = 0;
    const int error = vn_rdwr(way, file, static_cast<caddr_t>(data), int(bytes), off_t(offset), UIO_SYSSPACE,
                              IO_NOAUTH | (way == UIO_WRITE ? IO_UNIT : 0), vfs_context_ucred(context), &left,
                              vfs_context_proc(context));
    return error ? error : left ? EIO : 0;
}

static int size(void *, MdrDataKind kind, uint32_t number, uint64_t *bytes)
{
    return with(kind, number, FREAD, [=](vnode_t file, vfs_context_t context) {
        vnode_attr attributes;
        VATTR_INIT(&attributes);
        VATTR_WANTED(&attributes, va_data_size);
        const int error = vnode_getattr(file, &attributes, context);
        *bytes = attributes.va_data_size;
        return error;
    });
}

static int read(void *, MdrDataKind kind, uint32_t number, uint64_t offset, void *data, uint32_t bytes)
{
    return with(kind, number, FREAD, [=](vnode_t file, vfs_context_t context) {
        return transfer(UIO_READ, file, context, data, offset, bytes);
    });
}

static int write(void *, MdrDataKind kind, uint32_t number, uint64_t offset, const void *data, uint32_t bytes)
{
    return with(kind, number, FREAD | FWRITE | O_CREAT, [=](vnode_t file, vfs_context_t context) {
        return transfer(UIO_WRITE, file, context, const_cast<void *>(data), offset, bytes);
    });
}

static int resize(void *, MdrDataKind kind, uint32_t number, uint64_t bytes)
{
    return with(kind, number, FREAD | FWRITE | O_CREAT, [=](vnode_t file, vfs_context_t context) {
        vnode_attr attributes;
        VATTR_INIT(&attributes);
        VATTR_SET(&attributes, va_data_size, bytes);
        return vnode_setattr(file, &attributes, context);
    });
}

// What fcntl(F_FULLFSYNC) does for a program
static int sync(void *, MdrDataKind kind, uint32_t number)
{
    return with(kind, number, FREAD | FWRITE, [](vnode_t file, vfs_context_t context) {
        return VNOP_IOCTL(file, F_FULLFSYNC, nullptr, 0, context);
    });
}

static int mark(void *, uint32_t round) { return mdr_virtual_mark(&round, true) ? 0 : EIO; }

static bool check(const MdrDataFiles *files, uint32_t done)
{
    MdrDataFault fault{};
    if (mdr_data_check(files, done, &fault)) {
        IOLog("MdrDataTest: everything up to round %u is there\n", done);
        return true;
    }
    IOLog("MdrDataTest: LOST %s %u at byte %llu, error %d, after round %u\n", kinds[fault.kind], fault.number,
          fault.offset, fault.error, done);
    return false;
}

static int rounds(const MdrDataFiles *files, uint32_t *done, uint32_t last)
{
    int error = 0;
    while (*done < last && !(error = mdr_data_round(files, *done + 1))) ++*done;
    IOLog("MdrDataTest: %u rounds are done, error %d\n", *done, error);
    return error;
}

static bool fill(const MdrDataFiles *files, uint32_t *done, bool release)
{
    uint64_t bytes = 0;
    int error = mdr_data_fill(files, &bytes);
    IOLog("MdrDataTest: the volume took %llu more bytes, error %d\n", bytes, error);
    if (!check(files, *done)) return false;
    rounds(files, done, *done + 1);     // it may or may not fit, and must not do harm
    if (!check(files, *done)) return false;
    if (!release) return true;
    error = mdr_data_release(files);
    IOLog("MdrDataTest: the space is free again, error %d\n", error);
    return !error && !rounds(files, done, *done + 1) && check(files, *done);
}

// A disk in memory with the driver of a GPU, which UniXNU mounts after the data. There is none, but this is the time
// for the test.
extern "C" int native_ram_block_gpu_addon(const uint8_t **, uint64_t *)
{
    uint32_t last = 0, filling = 0, done = 0;
    if (!PE_parse_boot_argn("mdr-data-rounds", &last, sizeof(last))) return 0;
    PE_parse_boot_argn("mdr-data-fill", &filling, sizeof(filling));
    auto *buffer = static_cast<uint8_t *>(IOMallocData(MDR_DATA_BUFFER));
    const MdrDataFiles files{nullptr, size, read, write, resize, sync, mark, buffer};
    const bool begun = mdr_virtual_mark(&done, false);
    const int error = !buffer ? ENOMEM : begun ? 0 : mdr_data_prepare(&files);
    const bool good = !error && (!begun || check(&files, done)) && !rounds(&files, &done, last) &&
                      (!filling || fill(&files, &done, filling == 1));
    if (buffer) IOFreeData(buffer, MDR_DATA_BUFFER);
    IOLog("MdrDataTest: %s, error %d\n", good ? "finished" : "FAILED", error);
    return 0;
}
