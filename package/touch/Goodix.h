// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// The protocol of the GT9926 behind the main screen and the GT9615 behind the rear one. Both
// send the same touch frames. The layouts come from the vendor drivers of OS4.0.37.0.
#pragma once
#include "GeniSpi.h"
#include "board/Board.h"

#ifdef __cplusplus
extern "C" {
#endif

// Degrees from the touch grid to the screen as the user holds the phone
enum { MDR_NATIVE = 0, MDR_CW = 90, MDR_CCW = 270 };
enum {
    MDR_CONTACTS = 10,
    MDR_GOODIX_REPLY = 8 + 8 * MDR_CONTACTS + 2  // a frame with all contacts
};

// What was confirmed on the phone. A controller whose mailbox is 0 is never turned on.
struct MdrTouchCapture {
    uint32_t mailbox;  // address of the touch frames
    uint16_t rotation;
    uint8_t sensor;
};

// One session with a controller. mdr_screen() knows the rest.
struct MdrTouchProfile {
    uint64_t generation;  // neither 0 nor used before
    unsigned connector;
    struct MdrTouchCapture capture;
};
// The screen of a profile that fits this board, or NULL
const struct MdrScreen *mdr_touch_screen(const struct MdrTouchProfile *profile);

struct MdrPoint {
    uint16_t x, y;
};
// The pixel for a position on the touch grid, whose far edges are the last pixels. False outside of the grid.
bool mdr_touch_pixel(const struct MdrScreen *screen, unsigned rotation, struct MdrPoint raw, struct MdrPoint *pixel);

// True if the controller of this connector runs the firmware of the board. It names its
// mailbox and its sensor.
bool mdr_goodix_identify(struct geni_spi *spi, unsigned connector, uint32_t *mailbox, uint8_t *sensor);

// Copy the current frame. The controller keeps it until the release, which lets it send the next one.
bool mdr_goodix_read(struct geni_spi *spi, uint32_t mailbox, uint8_t reply[MDR_GOODIX_REPLY]);
bool mdr_goodix_release(struct geni_spi *spi, uint32_t mailbox);

enum MdrFrameKind {
    MDR_FRAME_NONE,      // nothing new, so there is nothing to release
    MDR_FRAME_CONTACTS,  // every contact on the screen
    MDR_FRAME_OTHER,     // a request, a gesture or a pen, which have no consumer
    MDR_FRAME_BROKEN
};
struct MdrTouchFrame {
    unsigned count;
    struct {
        uint8_t id;  // below MDR_CONTACTS and different for each contact
        struct MdrPoint raw;
    } contacts[MDR_CONTACTS];
};
// The frame is only filled in for MDR_FRAME_CONTACTS.
enum MdrFrameKind mdr_goodix_decode(const uint8_t reply[MDR_GOODIX_REPLY], struct MdrTouchFrame *frame);

#ifdef __cplusplus
}
#endif
