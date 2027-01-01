// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

#include "touch/Goodix.h"
#include "board/BoardData.inc"

enum {
    WRITE = 0xf0, READ = 0xf1, IDLE = 0xff,
    HEAD = 8,            // command, address and three idle bytes before the reply
    VERSION = 0x10014, VERSION_BYTES = 28,
    INFO = 0x10070,
    INFO_LIMIT = 512,    // to spare the stack. The vendor drivers have room for 1023.
    POINT_BYTES = 8
};

static const struct {
    char product[8];
    uint8_t version[4];
} identities[] = MDR_GOODIX_IDENTITIES;
_Static_assert(sizeof(identities) / sizeof(*identities) == MDR_REAR_SCREEN, "identities");

static unsigned u16(const uint8_t *p) { return p[0] | (unsigned)p[1] << 8; }
static uint32_t u32(const uint8_t *p) { return u16(p) | (uint32_t)u16(p + 2) << 16; }

// The last two bytes of a block hold the sum of the others.
static bool intact(const uint8_t *block, unsigned bytes)
{
    unsigned sum = 0;
    for (unsigned i = 0; i < bytes - 2; ++i) sum += block[i];
    return (uint16_t)sum == u16(block + bytes - 2);
}

static bool fetch(struct geni_spi *spi, uint32_t address, uint8_t *to, unsigned bytes)
{
    const uint8_t out[HEAD + INFO_LIMIT] = {READ, (uint8_t)(address >> 24), (uint8_t)(address >> 16),
                                            (uint8_t)(address >> 8), (uint8_t)address, IDLE, IDLE, IDLE};
    uint8_t in[HEAD + INFO_LIMIT];
    if (geni_spi_transfer(spi, out, in, HEAD + bytes, 0)) return false;
    for (unsigned i = 0; i < bytes; ++i) to[i] = in[HEAD + i];
    return true;
}

// The address of the touch frames, followed by the lengths of a frame header and of a contact.
// end is the first byte that is not part of a field.
static const uint8_t *touch_fields(const uint8_t *info, unsigned end)
{
    enum { FIELDS = 8 };
    if (info[3] == 2) {
        // Records that start with their length. The type is in the upper 12 bits of the first word.
        enum { FIRST = 12, WORD = 4, TOUCH = 160, INSIDE = 7 };
        for (unsigned at = FIRST; at + WORD <= end; at += info[at]) {
            if (info[at] < WORD || at + info[at] > end) return NULL;
            if (u32(info + at) >> 20 != TOUCH) continue;
            return info[at] >= WORD + INSIDE + FIELDS ? info + at + WORD + INSIDE : NULL;
        }
        return NULL;
    }
    // Five lists of rates and frequencies lie before the block with the addresses.
    enum { LISTS = 32, INSIDE = 44 };
    unsigned at = LISTS;
    for (unsigned list = 0; list < 5; ++list) {
        if (at >= end) return NULL;
        at += 1 + 2u * info[at];
    }
    return at + INSIDE + FIELDS <= end ? info + at + INSIDE : NULL;
}

bool mdr_goodix_identify(struct geni_spi *spi, unsigned connector, uint32_t *mailbox, uint8_t *sensor)
{
    enum { PRODUCT = 10, SENSOR = 23, SHORTEST = 14 };
    const unsigned side = connector - MDR_MAIN_SCREEN;
    uint8_t version[VERSION_BYTES], info[INFO_LIMIT];
    if (side >= MDR_REAR_SCREEN || !fetch(spi, VERSION, version, VERSION_BYTES) || !intact(version, VERSION_BYTES))
        return false;
    const uint8_t *want = (const uint8_t *)&identities[side];
    for (unsigned i = 0; i < sizeof(identities[side]); ++i)
        if (version[PRODUCT + i] != want[i]) return false;

    if (!fetch(spi, INFO, info, 2)) return false;
    const unsigned bytes = u16(info);
    if (bytes < SHORTEST || bytes > INFO_LIMIT || !fetch(spi, INFO, info, bytes) || u16(info) != bytes ||
        !intact(info, bytes)) return false;
    const uint8_t *touch = touch_fields(info, bytes - 2);
    // The decoder knows no other lengths.
    if (!touch || !u32(touch) || u16(touch + 4) != HEAD || u16(touch + 6) != POINT_BYTES) return false;
    *mailbox = u32(touch);
    *sensor = version[SENSOR];
    return true;
}

bool mdr_goodix_read(struct geni_spi *spi, uint32_t mailbox, uint8_t reply[MDR_GOODIX_REPLY])
{
    return fetch(spi, mailbox, reply, MDR_GOODIX_REPLY);
}

bool mdr_goodix_release(struct geni_spi *spi, uint32_t mailbox)
{
    const uint8_t out[] = {WRITE, (uint8_t)(mailbox >> 24), (uint8_t)(mailbox >> 16), (uint8_t)(mailbox >> 8),
                           (uint8_t)mailbox, 0};
    return !geni_spi_transfer(spi, out, NULL, sizeof(out), 0);
}

enum MdrFrameKind mdr_goodix_decode(const uint8_t reply[MDR_GOODIX_REPLY], struct MdrTouchFrame *frame)
{
    enum { HEADER = 8, TOUCH = 0x80, PEN_BYTES = 16 };
    const uint8_t *points = reply + HEADER;
    if (!intact(reply, HEADER)) return MDR_FRAME_BROKEN;
    if (!reply[0]) return MDR_FRAME_NONE;
    if (!(reply[0] & TOUCH)) return MDR_FRAME_OTHER;
    const unsigned count = reply[2] & 15;
    if (count > MDR_CONTACTS) return MDR_FRAME_BROKEN;
    // A pen comes first and alone. Its record is longer.
    const bool pen = count && (points[0] & 13) == 1;
    if (count && !intact(points, (pen ? PEN_BYTES : POINT_BYTES * count) + 2)) return MDR_FRAME_BROKEN;
    if (pen) return MDR_FRAME_OTHER;
    unsigned seen = 0;
    for (unsigned i = 0; i < count; ++i) {
        const uint8_t *point = points + POINT_BYTES * i;
        const unsigned id = point[0] >> 4;
        if (id >= MDR_CONTACTS || seen >> id & 1) return MDR_FRAME_BROKEN;
        seen |= 1u << id;
        frame->contacts[i].id = (uint8_t)id;
        frame->contacts[i].raw = (struct MdrPoint){(uint16_t)u16(point + 2), (uint16_t)u16(point + 4)};
    }
    frame->count = count;
    return MDR_FRAME_CONTACTS;
}

const struct MdrScreen *mdr_touch_screen(const struct MdrTouchProfile *profile)
{
    if (!profile || !profile->generation || !profile->capture.mailbox) return NULL;
    const struct MdrScreen *screen = mdr_screen(profile->connector);
    if (!screen) return NULL;
    // The grid covers the screen, so its shape decides which turns are possible.
    const unsigned rotation = profile->capture.rotation;
    const bool upright = screen->columns == screen->width && screen->rows == screen->height,
               lying = screen->columns == screen->height && screen->rows == screen->width;
    if (rotation == MDR_NATIVE) return upright ? screen : NULL;
    return lying && (rotation == MDR_CW || rotation == MDR_CCW) ? screen : NULL;
}

bool mdr_touch_pixel(const struct MdrScreen *screen, unsigned rotation, struct MdrPoint raw, struct MdrPoint *pixel)
{
    if (raw.x > screen->columns || raw.y > screen->rows) return false;
    // Nobody has seen whether the far edge counts as the last position or as one more. Restarting the
    // controller for a finger at the edge would be worse than one pixel.
    raw.x -= raw.x == screen->columns;
    raw.y -= raw.y == screen->rows;
    *pixel = rotation == MDR_CW    ? (struct MdrPoint){(uint16_t)(screen->rows - 1 - raw.y), raw.x}
             : rotation == MDR_CCW ? (struct MdrPoint){raw.y, (uint16_t)(screen->columns - 1 - raw.x)}
                                   : raw;
    return true;
}
