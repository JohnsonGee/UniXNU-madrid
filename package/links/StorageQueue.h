// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Requests to the storage device, one at a time and polled. Those that write to the media are refused unless the owner
// of the queue allows them. Only the one of the virtual board does (links/VirtualUfs.h).
#pragma once
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

enum {
    MDR_STORAGE_PAGE = 16384,  // size and alignment of both shared pages, and the most that one read returns
    // Offsets in the page of descriptors. The list of the controller starts it.
    MDR_QUEUE_COMMAND = 1024,
    MDR_QUEUE_RESPONSE = MDR_QUEUE_COMMAND + 512,
    MDR_QUEUE_SEGMENTS = MDR_QUEUE_RESPONSE + 512
};

// Why the device refused the last command: SCSI status, sense key, and additional sense code and qualifier
struct MdrStorageSense {
    uint8_t status, key, code, qualifier;
};

// The owner fills in everything but sense and cached. submit makes the descriptors and the first bytes of the data
// page visible to the controller, runs the request in slot tag to its end and makes the answer visible
// to the CPU. It refuses a generation that is not the current one.
struct MdrStorageQueue {
    uint64_t generation;                     // zero while the device may not be asked
    uint64_t descriptors_iova, data_iova;    // as the controller sees them
    uint8_t *descriptors, *data;
    bool (*submit)(void *context, uint64_t generation, unsigned tag, uint32_t bytes);
    void (*sleep_ms)(void *context, uint32_t ms);
    void *context;
    bool writable;                           // the media hold nothing that matters
    uint32_t cached;                         // one bit for each unit that may have writes only in its cache
    struct MdrStorageSense sense;
};

// A logical unit. It is valid until the link starts again.
struct MdrStorageUnit {
    uint64_t generation, blocks;
    uint32_t block_bytes;
    uint8_t number;
};

// Wake the device and wait until it takes commands. cold also lets it initialize itself, which it
// needs after a reset. Calls that are not cold may be repeated.
bool mdr_queue_start(struct MdrStorageQueue *queue, bool cold);

// Let the device save its state before it loses power.
bool mdr_queue_power_down(struct MdrStorageQueue *queue);

// Ask for the size of a logical unit, 0 to 31.
bool mdr_queue_unit(struct MdrStorageQueue *queue, unsigned number, struct MdrStorageUnit *unit);

// Read blocks of a unit, at most MDR_STORAGE_PAGE bytes. out is unchanged after false.
bool mdr_queue_read(struct MdrStorageQueue *queue, const struct MdrStorageUnit *unit, uint64_t first, uint32_t blocks,
                    void *out);

// Write blocks of a unit, at most MDR_STORAGE_PAGE bytes. The device may keep them in its cache unless they are to be
// durable. After false they may be written or not, also in part.
bool mdr_queue_write(struct MdrStorageQueue *queue, const struct MdrStorageUnit *unit, uint64_t first, uint32_t blocks,
                     const void *data, bool durable);

// Move everything that was written to the unit from the cache of the device to the media. After false the blocks that
// were written since the last flush may be lost. If the device was reset before that, the queue ends.
bool mdr_queue_flush(struct MdrStorageQueue *queue, const struct MdrStorageUnit *unit);

#ifdef __cplusplus
}
#endif
