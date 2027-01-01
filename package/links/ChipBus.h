// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Signals, reset and identity of the chips on the I2C buses of the speaker
// amplifiers and of the haptic motor. Nothing calls this yet and the device tree nodes stay
// disabled.
#pragma once
#include "ArtLinks/I2c.h"
#include "board/Board.h"
#include "power/Supply.h"

#ifdef __cplusplus
extern "C" {
#endif

enum { MDR_CHIPS_AMPS, MDR_CHIPS_HAPTIC, MDR_CHIPS_BUSES };
enum { MDR_CHIPS_PER_BUS = 3 };  // the most on one bus

// The owner serializes every call that uses the supply, which must outlive the
// MdrChipBus.
struct MdrChipBusOwner {
    struct MdrSupply *supply;
    struct ArtIo engine;  // the serial engine of this bus
};

// Start with zeroed storage and do not move it while open.
struct MdrChipBus {
    // Outcome of the last start, for diagnostics
    enum ArtI2cStatus engine;
    struct {
        enum ArtI2cStatus status;
        uint8_t reg;     // the last register read
        uint16_t value;  // and its content after a successful read
    } chips[MDR_CHIPS_PER_BUS];

    // Private
    unsigned bus;
    struct MdrSupply *supply;  // NULL while closed
    struct ArtIo io;
    struct ArtI2c i2c;
    unsigned held;  // stages that are on or may still turn on
    bool ready;     // every chip has identified itself
};

// No register is accessed.
bool mdr_chips_open(struct MdrChipBus *bus, unsigned which, const struct MdrChipBusOwner *owner);

// Power the chips, release them from reset and read their identities. True means
// that each one is the expected part. A failure is undone before returning as
// far as the hardware confirms it. A chip that does not answer is asked again for
// about 100 ms.
//
// ART_I2C_NO_FIFO in engine means that the firmware reserves this bus for DMA.
// Its access table for this release does not do so.
bool mdr_chips_on(struct MdrChipBus *bus);

// Write, then read registers of one chip after a successful start. The chips
// follow the order of mdr_chip: three amplifiers, or the haptic driver.
enum ArtI2cStatus mdr_chips_transfer(struct MdrChipBus *bus, unsigned chip, const uint8_t *out,
                                         unsigned out_bytes, uint8_t *in, unsigned in_bytes);

// Mute the amplifiers or stop the motor first. This puts the chips into reset,
// disconnects them and withdraws the votes. The first step that is not confirmed
// stops the sequence. False means that something may still be on, so call again.
bool mdr_chips_off(struct MdrChipBus *bus);

#ifdef __cplusplus
}
#endif
