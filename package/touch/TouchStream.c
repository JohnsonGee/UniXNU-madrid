// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

#include "touch/TouchStream.h"

size_t mdr_stream_descriptor(const struct MdrScreen *screen, uint8_t *out, size_t capacity)
{
    if (!screen || !screen->width || !screen->height) return 0;
    static const uint8_t start[] = {
        0x05, 0x0d, 0x09, 0x04, 0xa1, 0x01,  // Digitizers / Touch Screen (Application)
        0x85, MDR_TOUCH_INPUT, 0x15, 0, 0x95, 1
    };
    // Logical coordinates are pixels. The board gives physical lengths in 0.01 cm.
    const uint8_t finger[] = {
        0x09, 0x22, 0xa1, 0x02,                          // Finger (Logical)
        0x09, 0x42, 0x25, 1, 0x75, 1, 0x81, 2,           // Tip Switch
        0x75, 7, 0x81, 3,                                // padding
        0x09, 0x51, 0x25, MDR_CONTACTS - 1, 0x75, 8, 0x81, 2,
        0xa4, 0x05, 1, 0x75, 16, 0x55, 0x0e, 0x65, 0x11, // save globals, Desktop, cm × 10^-2
        0x09, 0x30, 0x26, (uint8_t)(screen->width - 1), (uint8_t)((screen->width - 1) >> 8),
        0x46, (uint8_t)screen->width_100um, (uint8_t)(screen->width_100um >> 8), 0x81, 2,
        0x09, 0x31, 0x26, (uint8_t)(screen->height - 1), (uint8_t)((screen->height - 1) >> 8),
        0x46, (uint8_t)screen->height_100um, (uint8_t)(screen->height_100um >> 8), 0x81, 2,
        0xb4, 0xc0                                       // restore Digitizers, end Finger
    };
    static const uint8_t end[] = {
        0x09, 0x54, 0x25, MDR_CONTACTS, 0x81, 2,         // Contact Count
        0x85, MDR_TOUCH_MAXIMUM, 0x09, 0x55, 0xb1, 2,    // Contact Count Maximum
        0xc0
    };
    const size_t length = sizeof(start) + MDR_CONTACTS * sizeof(finger) + sizeof(end);
    if (!out) return length;
    if (capacity < length) return 0;
    __builtin_memcpy(out, start, sizeof(start));
    for (unsigned i = 0; i < MDR_CONTACTS; ++i)
        __builtin_memcpy(out + sizeof(start) + i * sizeof(finger), finger, sizeof(finger));
    __builtin_memcpy(out + length - sizeof(end), end, sizeof(end));
    return length;
}

// Describe the step from one state to the next and return the number of contacts in it. A
// contact that ended keeps its last position.
static unsigned encode(const struct MdrContacts *from, const struct MdrContacts *to,
                       uint8_t report[MDR_TOUCH_REPORT_BYTES])
{
    unsigned count = 0;
    for (unsigned i = 0; i < MDR_TOUCH_REPORT_BYTES; ++i) report[i] = 0;
    report[0] = MDR_TOUCH_INPUT;
    for (unsigned id = 0; id < MDR_CONTACTS; ++id) {
        if (!((from->down | to->down) >> id & 1)) continue;
        const bool down = to->down >> id & 1;
        const struct MdrPoint at = (down ? to : from)->at[id];
        uint8_t *contact = report + 1 + 6 * count++;
        contact[0] = down;
        contact[1] = (uint8_t)id;
        contact[2] = (uint8_t)at.x;
        contact[3] = (uint8_t)(at.x >> 8);
        contact[4] = (uint8_t)at.y;
        contact[5] = (uint8_t)(at.y >> 8);
    }
    report[MDR_TOUCH_REPORT_BYTES - 1] = (uint8_t)count;
    return count;
}

// A refused report is made again from the same two states, so nothing is lost or sent twice.
static bool deliver(struct MdrTouchStream *s)
{
    uint8_t report[MDR_TOUCH_REPORT_BYTES];
    s->waiting = encode(&s->told, &s->now, report) &&
                 !s->receive(s->context, s->profile.connector, s->ticks, report, sizeof(report));
    if (!s->waiting) s->told = s->now;
    return !s->waiting;
}

static bool track(const struct MdrTouchProfile *profile, const struct MdrTouchFrame *frame, struct MdrContacts *now)
{
    *now = (struct MdrContacts){0};
    for (unsigned i = 0; i < frame->count; ++i) {
        const unsigned id = frame->contacts[i].id;
        if (!mdr_touch_pixel(mdr_screen(profile->connector), profile->capture.rotation, frame->contacts[i].raw,
                             &now->at[id])) return false;
        now->down |= (uint16_t)(1u << id);
    }
    return true;
}

static bool current(const struct MdrTouchStream *s, uint64_t generation)
{
    return s && generation && s->profile.generation == generation;
}

bool mdr_stream_open(struct MdrTouchStream *s, const struct MdrTouchProfile *profile, struct geni_spi *spi,
                     bool (*receive)(void *context, unsigned connector, uint64_t ticks, const uint8_t *report,
                                     size_t bytes), void *context)
{
    // Opening again would forget contacts that the consumer knows.
    if (!s || s->profile.generation || !mdr_touch_screen(profile) || !spi || !receive) return false;
    *s = (struct MdrTouchStream){.profile = *profile, .spi = spi, .receive = receive, .context = context};
    return true;
}

enum MdrTouchResult mdr_stream_report(struct MdrTouchStream *s, uint64_t generation, uint64_t ticks)
{
    if (!current(s, generation)) return MDR_TOUCH_STALE;
    if (s->waiting && !deliver(s)) return MDR_TOUCH_BACKPRESSURE;
    const uint32_t mailbox = s->profile.capture.mailbox;
    uint8_t reply[MDR_GOODIX_REPLY];
    struct MdrTouchFrame frame;
    struct MdrContacts now;
    if (!mdr_goodix_read(s->spi, mailbox, reply)) return MDR_TOUCH_REPROBE;
    const enum MdrFrameKind kind = mdr_goodix_decode(reply, &frame);
    if (kind == MDR_FRAME_NONE) return MDR_TOUCH_HANDLED;
    if (kind == MDR_FRAME_BROKEN || (kind == MDR_FRAME_CONTACTS && !track(&s->profile, &frame, &now)) ||
        !mdr_goodix_release(s->spi, mailbox)) return MDR_TOUCH_REPROBE;
    if (kind == MDR_FRAME_OTHER) return MDR_TOUCH_HANDLED;
    s->now = now;
    s->ticks = ticks;
    return deliver(s) ? MDR_TOUCH_HANDLED : MDR_TOUCH_BACKPRESSURE;
}

enum MdrTouchResult mdr_stream_retry(struct MdrTouchStream *s, uint64_t generation)
{
    if (!current(s, generation)) return MDR_TOUCH_STALE;
    return !s->waiting || deliver(s) ? MDR_TOUCH_HANDLED : MDR_TOUCH_BACKPRESSURE;
}

bool mdr_stream_close(struct MdrTouchStream *s, uint64_t generation, uint64_t ticks)
{
    if (!current(s, generation)) return false;
    // A contact that only a refused report had is unknown to the consumer and needs no release.
    s->now.down = 0;
    s->ticks = ticks;
    if (!deliver(s)) return false;
    s->profile.generation = 0;
    return true;
}
