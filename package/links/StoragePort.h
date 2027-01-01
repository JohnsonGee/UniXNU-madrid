// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// The storage controller: power, link and polled requests below links/StorageQueue.h. It
// takes over the link of the firmware or starts a new one. Nothing calls this yet
// and the device tree node stays disabled.
#pragma once
#include "power/SmmuOwner.h"
#include "power/Supply.h"
#include "links/StorageQueue.h"
#include "ArtLinks/Ufs.h"

#ifdef __cplusplus
extern "C" {
#endif

// The owner serializes every call that uses the supply or the SMMU. Both must
// outlive the port.
struct MdrStoragePortOwner {
    struct MdrSupply *supply;
    struct MdrSmmu *smmu;
    struct ArtIo phy, host;  // 0x1d80000 and 0x1d84000. polls of the host also limits each request.
    // Cache maintenance to the point of coherency. The vendor tree calls the controller
    // coherent, but that depends on the route, and nobody has read the attributes that
    // the firmware gave it.
    void (*clean)(void *context, void *data, size_t bytes);
    void (*invalidate)(void *context, void *data, size_t bytes);
    void *context;
};

// Two pages of 16 KiB for the port alone, aligned to their size, and their addresses
// through the route of MDR_SMMU_UFS. The physical ones are right if mdr_smmu_keep reported no tables.
struct MdrStoragePages {
    uint8_t *descriptors, *data;
    uint64_t descriptors_iova, data_iova;
};

// Start with zeroed storage and never move it. Give queue to mdr_queue_unit and
// mdr_queue_read while the port is on. Everything else is private.
struct MdrStoragePort {
    struct MdrStorageQueue queue;
    struct ArtUfs kit;
    struct MdrSupply *supply;  // NULL while closed
    struct MdrSmmu *smmu;
    void (*clean)(void *context, void *data, size_t bytes);
    void (*invalidate)(void *context, void *data, size_t bytes);
    void *context;
    uint32_t polls;
    uint64_t generation;          // starts so far
    bool tried, held, runs;       // to take over the link, something may be on, and the controller may run
    bool resets;                  // the controller and the device are being reset
};

// No register is accessed. Open it once per boot.
bool mdr_storage_open(struct MdrStoragePort *port, const struct MdrStoragePortOwner *owner);

// Power the controller and the storage device and wake both. The first call takes
// over the link of the firmware. If that does not work, and in every later call,
// the controller and the device are reset and linked again at the highest gear.
// Needs a route for MDR_SMMU_UFS and the three UFS blocks of the supply for
// itself. Pages that do not fit are refused before anything happens. A failure is
// undone before returning as far as the hardware confirms it. After false turn it off
// until that succeeds. Only then are the pages free and it can be turned on again. If
// the very first call fails at the supply, a PHY setting of the firmware (0x284c),
// which the vendor keeps across resets, is lost unnoticed.
bool mdr_storage_on(struct MdrStoragePort *port, const struct MdrStoragePages *pages, struct ArtUfsLink *link);

// Power down the device, stop the controller and turn everything off. The queue
// refuses further reads. A controller that does not stop is reset, but only after the
// PHY setting of the firmware could be read. The first step that is not confirmed
// stops the sequence. False means that the controller may still reach the pages or
// that something may still be on, so call again. True if it was off.
bool mdr_storage_off(struct MdrStoragePort *port);

#ifdef __cplusplus
}
#endif
