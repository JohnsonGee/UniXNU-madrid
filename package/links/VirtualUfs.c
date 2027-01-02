// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// JESD223 (UFSHCI)
#include "links/VirtualUfs.h"

enum {
    EVENTS = 0x20, INTERRUPTS = 0x24, STATUS = 0x30, ENABLE = 0x34, REQUESTS = 0x50, REQUESTS_HIGH = 0x54,
    REQUEST_BELL = 0x58, REQUEST_RUN = 0x60, COMMAND = 0x90, ATTRIBUTE = 0x94, RESULT = 0x98,
    REQUEST_DONE = 1 << 0, COMMAND_DONE = 1 << 10, FATAL = 0x30800,
    CONNECTED = 1 << 0, REQUESTS_READY = 1 << 1, COMMANDS_READY = 1 << 3,
    LINK_STARTUP = 0x16
};

static bool submit(void *context, uint64_t generation, unsigned tag, uint32_t bytes)
{
    (void)bytes;
    struct MdrVirtualUfs *u = context;
    if (!generation || generation != u->generation || tag >= 32) return false;
    const uint32_t bit = 1u << tag;
    art_put(&u->io, EVENTS, REQUEST_DONE);   // written ones clear
    art_put(&u->io, REQUEST_BELL, bit);
    if (art_reaches(&u->io, REQUEST_BELL, bit, 0) && !(art_get(&u->io, EVENTS) & FATAL)) return true;
    u->queue.generation = 0;                 // the controller may still answer
    return false;
}

static void rest(void *context, uint32_t ms)
{
    const struct MdrVirtualUfs *u = context;
    u->sleep_ms(u->context, ms);
}

static bool link(const struct ArtIo *io, uint64_t requests)
{
    if (!art_set(io, ENABLE, 1) || !art_reaches(io, STATUS, COMMANDS_READY, COMMANDS_READY)) return false;
    art_put(io, INTERRUPTS, 0);
    art_put(io, EVENTS, COMMAND_DONE);
    art_put(io, ATTRIBUTE, 0);
    art_put(io, RESULT, 0);
    art_put(io, COMMAND, LINK_STARTUP);
    return art_reaches(io, EVENTS, COMMAND_DONE, COMMAND_DONE) && !(art_get(io, RESULT) & 0xff) &&
           art_reaches(io, STATUS, CONNECTED | REQUESTS_READY, CONNECTED | REQUESTS_READY) &&
           art_set(io, REQUESTS, (uint32_t)requests) && art_set(io, REQUESTS_HIGH, (uint32_t)(requests >> 32)) &&
           art_set(io, REQUEST_RUN, 1);
}

bool mdr_virtual_ufs_on(struct MdrVirtualUfs *u, const struct ArtIo *io, const struct MdrVirtualUfsPages *m,
                        void (*sleep_ms)(void *context, uint32_t ms), void *context)
{
    if (!u || u->queue.generation || !m || !m->descriptors || !m->data || !sleep_ms ||
        (m->descriptors_physical | m->data_physical) & (MDR_STORAGE_PAGE - 1) || !art_io_bind(&u->io, io)) return false;
    u->sleep_ms = sleep_ms;
    u->context = context;
    if (link(&u->io, m->descriptors_physical)) {
        u->queue = (struct MdrStorageQueue){
            .generation = ++u->generation, .descriptors_iova = m->descriptors_physical, .data_iova = m->data_physical,
            .descriptors = m->descriptors, .data = m->data, .submit = submit, .sleep_ms = rest, .context = u,
            .writable = true};
        if (mdr_queue_start(&u->queue, true)) return true;
    }
    mdr_virtual_ufs_off(u);
    return false;
}

bool mdr_virtual_ufs_off(struct MdrVirtualUfs *u)
{
    if (!u) return false;
    u->queue.generation = 0;
    if (!u->io.read32) return true;
    art_put(&u->io, REQUEST_RUN, 0);
    art_put(&u->io, ENABLE, 0);
    return art_reaches(&u->io, ENABLE, 1, 0);
}
