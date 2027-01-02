// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Facts of the Xiaomi 18 Pro Max that several drivers need. tools/board.py writes them
// to BoardData.inc from the device tree of the board.
#pragma once
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

// The numbers of the DSI connectors
enum { MDR_MAIN_SCREEN = 1, MDR_REAR_SCREEN = 2 };

// A screen and its touch controller
struct MdrScreen {
    uint32_t spi, spi_hz;      // address and highest clock of the serial engine
    uint16_t chip;             // Goodix model
    uint16_t width, height;    // pixels as the user holds the phone
    uint16_t columns, rows;    // range of the raw coordinates
    uint16_t irq, reset;       // TLMM pins
    uint16_t width_100um, height_100um;
};
const struct MdrScreen *mdr_screen(unsigned connector);  // NULL for any other number

// Link and timing of a panel. Both keep the picture themselves and take whole frames in compressed form, one byte for
// each pixel. The modes of a panel differ in nothing but their rate.
enum { MDR_MODES = 5 };
struct MdrSync {
    uint16_t front, back, pulse;
};
struct MdrPanel {
    uint8_t link, lanes;        // number of the DSI controller, lanes in use
    uint32_t lane_hz;           // bits in a second on one lane
    uint32_t transfer_us;       // time in which a frame is sent
    uint8_t dsc_version;        // 0x11 is 1.1
    uint16_t slice_width, slice_height;
    uint8_t slices;             // in a packet, which holds one line
    struct MdrSync across, down;
    uint8_t hz[MDR_MODES];      // the highest first
};
const struct MdrPanel *mdr_panel(unsigned connector);  // NULL for any other number

// The chips behind ChipBus.h: three speaker amplifiers, then the driver of the haptic motor
enum { MDR_CHIPS = 4 };
struct MdrChip {
    uint8_t address, reset;
    uint8_t speaker_switch;    // pin that connects the speaker, or zero
};
const struct MdrChip *mdr_chip(unsigned index);  // NULL past the last one

// Whether the compatible property of the root node names this phone
bool mdr_board_matches(const void *compatible, size_t bytes);

#ifdef __cplusplus
}
#endif
