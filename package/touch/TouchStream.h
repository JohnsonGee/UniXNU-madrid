// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Turns the frames of one controller into HID reports. The consumer hears of every contact
// until it was told that the contact is gone.
#pragma once
#include "touch/Goodix.h"

#ifdef __cplusplus
extern "C" {
#endif

// The report number 1, then a byte that is 1 while the contact lasts, its id, x and y in pixels
// for each contact, and at the end how many of them are used
enum {
    MDR_TOUCH_INPUT = 1,
    MDR_TOUCH_MAXIMUM = 2,  // feature report: ID, maximum number of simultaneous contacts
    MDR_TOUCH_REPORT_BYTES = 1 + 6 * MDR_CONTACTS + 1
};

// HID descriptor for the screen's upright coordinates. Pass NULL for the required size.
// A short buffer is left untouched and returns zero.
size_t mdr_stream_descriptor(const struct MdrScreen *screen, uint8_t *out, size_t capacity);

enum MdrTouchResult {
    MDR_TOUCH_HANDLED,
    MDR_TOUCH_BACKPRESSURE,  // The consumer took no report. It gets the same one from mdr_stream_retry.
    MDR_TOUCH_REPROBE,       // The controller did not send what it should. Close, then start it again.
    MDR_TOUCH_STALE          // The caller belongs to another session.
};

struct MdrContacts {
    uint16_t down;  // a bit for each id
    struct MdrPoint at[MDR_CONTACTS];
};

// Private. Start with zeroed storage.
struct MdrTouchStream {
    struct MdrTouchProfile profile;  // generation 0 while closed
    struct geni_spi *spi;
    bool (*receive)(void *context, unsigned connector, uint64_t ticks, const uint8_t *report, size_t bytes);
    void *context;
    struct MdrContacts told, now;  // what the consumer knows, and the last frame
    uint64_t ticks;                // of the last frame
    bool waiting;                  // the consumer refused the last report
};

// The controller runs after mdr_touch_power_on with the same profile. receive returns false to
// refuse a report. No register is accessed.
bool mdr_stream_open(struct MdrTouchStream *stream, const struct MdrTouchProfile *profile, struct geni_spi *spi,
                     bool (*receive)(void *context, unsigned connector, uint64_t ticks, const uint8_t *report,
                                     size_t bytes), void *context);

// Read one frame after an interrupt. While a report waits it goes first, and the frame stays in
// the controller if that is refused again. ticks goes to the consumer with the report.
enum MdrTouchResult mdr_stream_report(struct MdrTouchStream *stream, uint64_t generation, uint64_t ticks);
enum MdrTouchResult mdr_stream_retry(struct MdrTouchStream *stream, uint64_t generation);

// Release every contact that the consumer knows. The stream stays open after false, so repeat it.
bool mdr_stream_close(struct MdrTouchStream *stream, uint64_t generation, uint64_t ticks);

#ifdef __cplusplus
}
#endif
