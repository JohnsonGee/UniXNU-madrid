// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

#include "display/Swap.h"
#include <stddef.h>

// Fields of a swap. They are packed, so none is aligned.
enum {
    FROM = 17,              // four rectangles in the surfaces
    TO = 81,                // four rectangles on the screen
    UPDATED = 984,          // one bit for each layer that the swap changes
    HIDDEN = 988,           // and for each of them that shows nothing from now on
    BACKGROUND = 992,       // the color
    OPTIONS = 996,          // three words
    SIZE = 1008,            // width and height of the screen
    SURFACES = 2944,        // four pointers
    NEXT = 3384,
    LINK = 3392,            // address of the pointer to this swap
};

enum { LAYERS = 4, PIXEL = 4 };
static const uint32_t COLOR = 1u << 31, BLACK = 0xff000000u;

struct Rectangle {
    uint32_t x, y, width, height;
};

static uint32_t word(const uint8_t *from, size_t at)
{
    uint32_t value;
    __builtin_memcpy(&value, from + at, sizeof(value));
    return value;
}

static void *pointer(const uint8_t *from, size_t at)
{
    void *value;
    __builtin_memcpy(&value, from + at, sizeof(value));
    return value;
}

static void store(void *to, size_t at, const void *value)
{
    __builtin_memcpy((uint8_t *)to + at, &value, sizeof(value));
}

// Whether a rectangle is the whole screen
static bool whole(const uint8_t *swap, size_t at, uint32_t width, uint32_t height)
{
    struct Rectangle r;
    __builtin_memcpy(&r, swap + at, sizeof(r));
    return !r.x && !r.y && r.width == width && r.height == height;
}

enum MdrSwapFault mdr_swap_check(const void *swap, uint32_t width, uint32_t height, void **surface)
{
    const uint8_t *s = swap;
    const uint32_t updated = word(s, UPDATED), hidden = word(s, HIDDEN), shown = updated & ~hidden;
    const uint32_t known = COLOR | ((1u << LAYERS) - 1);
    *surface = NULL;
    if ((updated | hidden) & ~known || hidden & ~updated || shown > 1 || !updated) return MDR_SWAP_LAYERS;
    if (word(s, BACKGROUND) != (updated & COLOR ? BLACK : 0)) return MDR_SWAP_LAYERS;
    for (unsigned i = 0; i < LAYERS; i++) {
        if (!pointer(s, SURFACES + i * sizeof(void *)) != (i || !shown)) return MDR_SWAP_LAYERS;
    }
    if (word(s, OPTIONS) | word(s, OPTIONS + 4) | word(s, OPTIONS + 8)) return MDR_SWAP_OPTIONS;
    if (word(s, SIZE) != width || word(s, SIZE + 4) != height) return MDR_SWAP_SIZE;
    if (shown && (!whole(s, FROM, width, height) || !whole(s, TO, width, height))) return MDR_SWAP_SIZE;
    *surface = pointer(s, SURFACES);
    return MDR_SWAP_GOOD;
}

const void *mdr_swap_first(const void *display)
{
    return pointer(display, MDR_LEGACY_QUEUE);
}

bool mdr_swap_take(void *display)
{
    uint8_t *d = display, *queue = d + MDR_LEGACY_QUEUE, *swap = pointer(d, MDR_LEGACY_QUEUE);
    if (!swap || pointer(d, MDR_LEGACY_CURRENT) || pointer(swap, LINK) != queue) return false;
    uint8_t *next = pointer(swap, NEXT);
    if (!next && pointer(queue, sizeof(void *)) != swap + NEXT) return false;
    store(d, MDR_LEGACY_CURRENT, swap);
    store(queue, 0, next);
    if (next) store(next, LINK, queue);
    else store(queue, sizeof(void *), queue);
    return true;
}

static bool holds(const struct MdrPicture *picture, uint32_t width, uint32_t height)
{
    const uint64_t line = (uint64_t)width * PIXEL;
    return picture->pixels && line && height && picture->stride >= line && picture->bytes >= line &&
           (picture->bytes - line) / picture->stride >= height - 1;
}

bool mdr_picture_draw(const struct MdrPicture *screen, const struct MdrPicture *surface, uint32_t width,
                      uint32_t height)
{
    if (!holds(screen, width, height) || (surface && !holds(surface, width, height))) return false;
    const size_t length = (size_t)width * PIXEL;
    for (uint32_t y = 0; y < height; y++) {
        uint8_t *line = (uint8_t *)screen->pixels + y * screen->stride;
        if (surface) __builtin_memcpy(line, (const uint8_t *)surface->pixels + y * surface->stride, length);
        else __builtin_memset(line, 0, length);
    }
    return true;
}
