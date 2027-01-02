// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// What iOS 27.0.1 (24A446) hands over with a swap, for a screen that shows one picture and cannot combine or scale
// any. The offsets are those of IOMobileFramebufferLegacy in com.apple.iokit.IOMobileGraphicsFamily, see
// docs/virtual-display.md. Nothing here calls that class or IOSurface.
#pragma once
#include <stdbool.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

enum {
    MDR_LEGACY_BYTES = 0x1dd8,        // the class, and its fields below
    MDR_LEGACY_CURRENT = 0x1a40,      // the swap that is on its way
    MDR_LEGACY_QUEUE = 0x1a48,        // the first one that waits, then where the next one goes
    MDR_LEGACY_ROOT = 0x1b40,         // IOSurfaceRoot
    MDR_LEGACY_SURFACE = 0x1b58,      // the surface that clients get without making one
    MDR_LEGACY_SIZE = 0x1bf0,         // width and height
    MDR_SURFACE_BGRA = 0x42475241,    // the format of IOSurface
};

enum MdrSwapFault {
    MDR_SWAP_GOOD,
    MDR_SWAP_LAYERS,    // more than one layer, or a background that is not black
    MDR_SWAP_OPTIONS,   // turned, or something else that this screen cannot do
    MDR_SWAP_SIZE,      // a part of a surface or of the screen
};

// Whether the screen can show a swap. The surface is NULL if it asks for a black screen.
enum MdrSwapFault mdr_swap_check(const void *swap, uint32_t width, uint32_t height, void **surface);

// The first swap that waits, or NULL
const void *mdr_swap_first(const void *display);

// Move the first swap that waits to the place where the class finishes one. False if there is none, if another one is
// still there or if the queue is not as expected. Nothing changes then.
bool mdr_swap_take(void *display);

struct MdrPicture {
    void *pixels;
    uint64_t bytes, stride;
};

// Copy the pixels of a surface to the screen, or make the screen black without one. Each picture has width times height
// pixels of four bytes. False if one of them is too small, and nothing is drawn then.
bool mdr_picture_draw(const struct MdrPicture *screen, const struct MdrPicture *surface, uint32_t width,
                      uint32_t height);

#ifdef __cplusplus
}
#endif
