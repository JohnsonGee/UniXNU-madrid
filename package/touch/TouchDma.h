// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Memory that the serial engines of both touch controllers can reach. The
// firmware may reserve these engines for DMA, which leaves them without a FIFO.
// The apps SMMU then confines them to four pages, so a wrong or late transfer
// cannot touch anything else. touch/TouchService.h opens it once such an engine is found.
#pragma once
#include "GeniSpi.h"
#include "power/SmmuOwner.h"

#ifdef __cplusplus
extern "C" {
#endif

enum { MDR_TOUCH_DMA_BYTES = 7 * 4096 };  // a page per direction and side, then the tables

struct MdrTouchDmaOwner {
    struct MdrSmmu *smmu;  // open, with no fault pending
    // Contiguous, aligned to 4 KiB and used for nothing else until the next reboot
    uint8_t *memory;
    uint64_t physical;
    // Cache maintenance to the point of coherency. The engines and the table
    // walks bypass the CPU caches.
    void (*clean)(void *context, void *data, size_t bytes);
    void (*clean_inval)(void *context, void *data, size_t bytes);
    void (*inval)(void *context, void *data, size_t bytes);
    void *context;
};

// Private. Start with zeroed storage.
struct MdrTouchDma {
    struct MdrTouchDmaOwner owner;
};

// Route the stream of QUP wrapper 4 to the four pages. Call it once per boot
// while no engine of this wrapper runs. The stream belongs to the whole wrapper,
// so its other engines (NFC and the chargers) cannot use this kind of DMA. The
// rules for a failure are those of mdr_smmu_map.
bool mdr_touch_dma_open(struct MdrTouchDma *dma, const struct MdrTouchDmaOwner *owner);

// Check the route and give one side its buffers. Side 0 is the engine at
// 0x1a80000 and side 1 the one at 0x1a84000. Transfers are polled, but the engine
// only updates its status with its interrupts enabled, so keep the interrupts of
// both SPI nodes masked.
bool mdr_touch_dma_use(const struct MdrTouchDma *dma, unsigned side, struct geni_spi *spi);

#ifdef __cplusplus
}
#endif
