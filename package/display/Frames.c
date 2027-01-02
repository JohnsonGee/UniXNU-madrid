// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

#include "display/Frames.h"

enum { PIXEL = 4 };  // bytes in both formats

// What the hardware reads: every line but the last one with its stride
static uint64_t used(const struct MdrFrame *frame)
{
    return (uint64_t)frame->stride * (frame->height - 1) + (uint64_t)frame->width * PIXEL;
}

enum MdrFrameFault mdr_frame_check(unsigned connector, const struct MdrFrame *frame)
{
    const struct MdrScreen *screen = mdr_screen(connector);
    if (frame->pixels != MDR_BGRX8888 && frame->pixels != MDR_BGRX1010102) return MDR_FRAME_PIXELS;
    if (!screen || frame->width != screen->width || frame->height != screen->height) return MDR_FRAME_SIZE;
    if (frame->stride < frame->width * PIXEL || frame->stride % PIXEL || frame->stride > MDR_FRAME_STRIDE_MAX)
        return MDR_FRAME_STRIDE;
    if (frame->bytes < used(frame)) return MDR_FRAME_MEMORY;
    if (frame->address % MDR_FRAME_ALIGN || frame->bytes > UINT64_MAX - frame->address) return MDR_FRAME_RANGE;
    return MDR_FRAME_GOOD;
}

static struct MdrScreenFrames *frames(struct MdrDisplay *display, unsigned connector)
{
    return connector - 1 < MDR_REAR_SCREEN ? &display->screens[connector - 1] : NULL;
}

static bool overlaps(const struct MdrScreenFrames *screen, uint64_t address, uint64_t bytes)
{
    for (unsigned i = 0; i < MDR_FRAMES; i++) {
        if (screen->held[i].ticket && address < screen->held[i].address + screen->held[i].bytes &&
            screen->held[i].address < address + bytes)
            return true;
    }
    return false;
}

// Free a number of frames of a screen and move the later ones up.
static void release(struct MdrScreenFrames *screen, unsigned first, unsigned count)
{
    for (unsigned i = first; i < MDR_FRAMES; i++) {
        if (i + count < MDR_FRAMES) screen->held[i] = screen->held[i + count];
        else screen->held[i].ticket = 0;
    }
}

// Place of a ticket, or MDR_FRAMES. A ticket of the other screen is never found, because no two are the same.
static unsigned find(const struct MdrScreenFrames *screen, MdrTicket ticket)
{
    unsigned i = 0;
    while (i < MDR_FRAMES && (!ticket || screen->held[i].ticket != ticket)) i++;
    return i;
}

bool mdr_display_init(struct MdrDisplay *display, uint64_t start, uint64_t end)
{
    *display = (struct MdrDisplay){.start = start, .end = end};
    return start < end;
}

enum MdrDisplayResult mdr_display_on(struct MdrDisplay *display, unsigned connector, unsigned mode)
{
    struct MdrScreenFrames *screen = frames(display, connector);
    if (!screen || mode >= MDR_MODES) return MDR_DISPLAY_INVALID;
    if (screen->state == MDR_SCREEN_FAILED) return MDR_DISPLAY_OFF;
    screen->state = MDR_SCREEN_ON;
    screen->mode = (uint8_t)mode;
    return MDR_DISPLAY_OK;
}

enum MdrScreenState mdr_display_state(const struct MdrDisplay *display, unsigned connector)
{
    return connector - 1 < MDR_REAR_SCREEN ? display->screens[connector - 1].state : MDR_SCREEN_OFF;
}

unsigned mdr_display_hz(const struct MdrDisplay *display, unsigned connector)
{
    if (mdr_display_state(display, connector) != MDR_SCREEN_ON) return 0;
    return mdr_panel(connector)->hz[display->screens[connector - 1].mode];
}

enum MdrDisplayResult mdr_display_send(struct MdrDisplay *display, unsigned connector, const struct MdrFrame *frame,
                                       MdrTicket *ticket)
{
    struct MdrScreenFrames *screen = frames(display, connector);
    *ticket = 0;
    if (!screen || mdr_frame_check(connector, frame) != MDR_FRAME_GOOD) return MDR_DISPLAY_INVALID;
    // The sum did not wrap in the check.
    if (frame->address < display->start || frame->address + frame->bytes > display->end) return MDR_DISPLAY_INVALID;
    if (screen->state != MDR_SCREEN_ON) return MDR_DISPLAY_OFF;
    unsigned free = 0;
    while (free < MDR_FRAMES && screen->held[free].ticket) free++;
    if (free == MDR_FRAMES) return MDR_DISPLAY_BUSY;
    for (unsigned i = 0; i < MDR_REAR_SCREEN; i++) {
        if (&display->screens[i] != screen && overlaps(&display->screens[i], frame->address, frame->bytes))
            return MDR_DISPLAY_BUSY;
    }
    screen->held[free].address = frame->address;
    screen->held[free].bytes = frame->bytes;
    screen->held[free].ticket = *ticket = ++display->serial;
    return MDR_DISPLAY_OK;
}

enum MdrDisplayResult mdr_display_shown(struct MdrDisplay *display, unsigned connector, MdrTicket ticket)
{
    struct MdrScreenFrames *screen = frames(display, connector);
    if (!screen) return MDR_DISPLAY_INVALID;
    unsigned at = find(screen, ticket);
    if (at == MDR_FRAMES) return MDR_DISPLAY_STALE;
    release(screen, 0, at);
    return MDR_DISPLAY_OK;
}

enum MdrDisplayResult mdr_display_dropped(struct MdrDisplay *display, unsigned connector, MdrTicket ticket)
{
    struct MdrScreenFrames *screen = frames(display, connector);
    if (!screen) return MDR_DISPLAY_INVALID;
    unsigned at = find(screen, ticket);
    if (at == MDR_FRAMES) return MDR_DISPLAY_STALE;
    release(screen, at, 1);
    return MDR_DISPLAY_OK;
}

void mdr_display_failed(struct MdrDisplay *display, unsigned connector)
{
    struct MdrScreenFrames *screen = frames(display, connector);
    if (screen && screen->state == MDR_SCREEN_ON) screen->state = MDR_SCREEN_FAILED;
}

void mdr_display_off(struct MdrDisplay *display, unsigned connector)
{
    struct MdrScreenFrames *screen = frames(display, connector);
    if (!screen) return;
    screen->state = MDR_SCREEN_OFF;
    release(screen, 0, MDR_FRAMES);
}

bool mdr_display_holds(const struct MdrDisplay *display, uint64_t address, uint64_t bytes)
{
    if (!bytes) return false;
    // A range that wraps cannot be given away.
    if (bytes > UINT64_MAX - address) return true;
    for (unsigned i = 0; i < MDR_REAR_SCREEN; i++) {
        if (overlaps(&display->screens[i], address, bytes)) return true;
    }
    return false;
}
