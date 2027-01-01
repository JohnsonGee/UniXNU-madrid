// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Signals, reset and identity of both touch controllers. touch/TouchService.h calls this
// and the device tree nodes stay disabled.
#pragma once
#include "power/Supply.h"
#include "touch/Goodix.h"
#include "touch/TouchDma.h"

#ifdef __cplusplus
extern "C" {
#endif

// The owner serializes every call that uses the supply. All pointers must outlive
// the MdrTouchPower.
struct MdrTouchOwner {
    struct MdrSupply *supply;  // with SPMI for the rear controller
    // Register callbacks of 0x1a80000 and 0x1a84000 and their wrapper, and a poll
    // limit in microseconds. The longest transfer takes 278. NULL leaves that
    // controller out.
    struct geni_spi *spi[2];
    // For an engine that the firmware left without a FIFO. NULL refuses it.
    const struct MdrTouchDma *dma;
};

// Private. Start with zeroed storage.
struct MdrTouchPower {
    struct MdrSupply *supply;  // NULL while closed
    const struct MdrTouchDma *dma;
    struct {
        struct geni_spi *spi;
        unsigned held;  // stages that are on or may still turn on
        bool ready, due;
        uint32_t mailbox;  // what the controller said about itself at the last start,
        uint8_t sensor;    // for diagnostics
    } sides[2];
};

// No register is accessed.
bool mdr_touch_power_open(struct MdrTouchPower *power, const struct MdrTouchOwner *owner);

// Power the controller of a profile, boot it with an idle bus and check that it is the
// one that was confirmed. True means that owner->spi of this connector can be given to
// mdr_stream_open with the same profile. A failure is undone before returning as far as
// the hardware confirms it. Nothing is accessed for a profile that does not fit the board.
bool mdr_touch_power_on(struct MdrTouchPower *power, const struct MdrTouchProfile *profile);

// Close the HID stream first. Stages are undone in reverse order and the first
// one that is not confirmed stops the sequence, so a supply never drops before
// the signals that depend on it. False means that something may still be on. Call
// again to continue.
bool mdr_touch_power_off(struct MdrTouchPower *power, unsigned connector);

// Report and clear a request for service. Read the controller after every true
// event. The interrupt latch is polled because the route through the TLMM
// summary interrupt is unverified, so keep that interrupt masked.
bool mdr_touch_power_event(struct MdrTouchPower *power, unsigned connector, bool *event);

#ifdef __cplusplus
}
#endif
