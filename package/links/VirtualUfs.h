// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// The UFS host controller of QEMU for links/StorageQueue.h. It follows the standard, but has no PHY, supply or clock,
// so the port of the phone (links/StoragePort.h) cannot drive it. Only the virtual board has one. Its media are files
// that were made for it, so the queue allows writes.
#pragma once
#include "ArtCore/Io.h"
#include "links/StorageQueue.h"

#ifdef __cplusplus
extern "C" {
#endif

// Start with zeroed storage and never move it. Use queue while the controller is on. The rest is private.
struct MdrVirtualUfs {
    struct MdrStorageQueue queue;
    struct ArtIo io;
    void (*sleep_ms)(void *context, uint32_t ms);
    void *context;
    uint64_t generation;   // starts so far
};

// Two pages of MDR_STORAGE_PAGE bytes, aligned to that, and their physical addresses. The controller sees the caches
// of the CPU. polls of the registers also limits each request.
struct MdrVirtualUfsPages {
    uint8_t *descriptors, *data;
    uint64_t descriptors_physical, data_physical;
};

// Start the controller, the link and the device. Everything is off after false.
bool mdr_virtual_ufs_on(struct MdrVirtualUfs *ufs, const struct ArtIo *io, const struct MdrVirtualUfsPages *pages,
                        void (*sleep_ms)(void *context, uint32_t ms), void *context);

// The queue refuses further requests. False if the controller may still use the pages.
bool mdr_virtual_ufs_off(struct MdrVirtualUfs *ufs);

#ifdef __cplusplus
}
#endif
