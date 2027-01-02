// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Does to the file of package/install what nobody should, in the virtual machine of tools/install_test.py.
//   unpin FILE            let F2FS move the file
//   clean FOLDER FILE     let F2FS clean the places of the file
//   unlock FILE           take the flag back that forbids to delete it
//   copy-mark FROM TO     make one file look like the other
//   holes FOLDER          pin 2,000 files of one section and delete every second one
#define _GNU_SOURCE
#include <fcntl.h>
#include <linux/f2fs.h>
#include <linux/fiemap.h>
#include <linux/fs.h>
#include <stdio.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/xattr.h>
#include <unistd.h>

int main(int count, char **words)
{
    if (count < 3) return 2;
    const int file = open(words[count - 1], O_RDONLY), folder = open(words[2], O_RDONLY);
    if (file < 0 || folder < 0) return 1;
    if (!strcmp(words[1], "unpin")) {
        __u32 pin = 0;
        return ioctl(file, F2FS_IOC_SET_PIN_FILE, &pin) != 0;
    }
    if (!strcmp(words[1], "unlock")) {
        int flags = 0;
        return ioctl(file, FS_IOC_SETFLAGS, &flags) != 0;
    }
    if (!strcmp(words[1], "copy-mark")) {
        char mark[256];
        const ssize_t bytes = fgetxattr(folder, "trusted.unixnu", mark, sizeof(mark));
        return bytes <= 0 || fsetxattr(file, "trusted.unixnu", mark, (size_t)bytes, 0);
    }
    if (!strcmp(words[1], "holes")) {
        for (int i = 0; i < 4000; ++i) {                        // the second half deletes
            char name[16];
            __u32 pin = 1;
            snprintf(name, sizeof(name), "%d", i % 2000);
            if (i >= 2000) {
                if (i % 2 && unlinkat(folder, name, 0)) return 1;
                continue;
            }
            const int made = openat(folder, name, O_CREAT | O_EXCL | O_RDWR, 0600);
            if (made < 0 || ioctl(made, F2FS_IOC_SET_PIN_FILE, &pin) < 0 || fallocate(made, 0, 0, 2 << 20)) return 1;
            close(made);
        }
        return 0;
    }
    _Alignas(struct fiemap) char room[sizeof(struct fiemap) + sizeof(struct fiemap_extent)] = {0};
    struct fiemap *map = (struct fiemap *)room;
    map->fm_length = ~0ull;
    map->fm_extent_count = 1;
    if (ioctl(file, FS_IOC_FIEMAP, map) || !map->fm_mapped_extents) return 1;
    // 16 sections at the start of its first piece
    unsigned cleaned = 0;
    for (unsigned i = 0; i < 16; ++i) {
        struct f2fs_gc_range range = {1, map->fm_extents[0].fe_physical / 4096 + i * 512, 511};
        cleaned += !ioctl(folder, F2FS_IOC_GARBAGE_COLLECT_RANGE, &range);
    }
    printf("cleaned %u sections\n", cleaned);
    return 0;
}
