// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

#include "touch/TouchDma.h"

// The vendor tree gives wrapper 4 this address window.
enum { WINDOW = 0x40000000, PAGE = 4096, BUFFERS = 4, TABLES = 3 };
_Static_assert((BUFFERS + TABLES) * PAGE == MDR_TOUCH_DMA_BYTES, "pages");

bool mdr_touch_dma_open(struct MdrTouchDma *d, const struct MdrTouchDmaOwner *o)
{
    if (!d || !o || !o->memory || !o->clean_inval || !o->inval) return false;
    ArmSmmu4KRange ranges[BUFFERS];
    for (unsigned i = 0; i < BUFFERS; ++i)
        ranges[i] = (ArmSmmu4KRange){WINDOW + i*PAGE, o->physical + i*PAGE, PAGE,
                                     i & 1 ? ArmSmmu4KRead | ArmSmmu4KWrite : ArmSmmu4KRead, 0, 2};
    const struct MdrSmmuPages pages = {ranges, BUFFERS, (uint64_t *)(void *)(o->memory + BUFFERS*PAGE),
                                          o->physical + BUFFERS*PAGE, TABLES, o->clean, o->context};
    if (!mdr_smmu_map(o->smmu, MDR_SMMU_TOUCH, &pages)) return false;
    d->owner = *o;
    return true;
}

bool mdr_touch_dma_use(const struct MdrTouchDma *d, unsigned side, struct geni_spi *spi)
{
    // Without its route, for example after a reset of the SMMU, the engine could
    // reach other memory. This also fails until the stream is routed.
    if (!d || side > 1 || !spi || !mdr_smmu_check(d->owner.smmu, MDR_SMMU_TOUCH)) return false;
    const struct MdrTouchDmaOwner *o = &d->owner;
    const size_t out = 2 * (size_t)side * PAGE, in = out + PAGE;
    spi->use_dma = 1;
    spi->poll_only = 2;  // leaves the interrupts of the engine on
    spi->dma = (struct geni_dma){o->context, o->clean, o->clean_inval, o->inval, o->memory + out, o->memory + in,
                                 WINDOW + out, WINDOW + in, PAGE, NULL};
    return true;
}
