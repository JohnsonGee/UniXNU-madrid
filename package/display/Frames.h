// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Which memory the two screens may read, and when it is free again. The driver of the display asks here before it
// passes a frame on and reports what the hardware confirmed. Nothing here maps memory or touches a register.
//
// Each screen is on its own: what goes wrong with one leaves the frames, the mode and the tickets of the other alone.
// The caller has one lock for both.
#pragma once
#include "board/Board.h"

#ifdef __cplusplus
extern "C" {
#endif

// Both have four bytes for a pixel. The boot loader of the phone draws the first one.
enum MdrPixels {
    MDR_BGRX8888 = 1,
    MDR_BGRX1010102 = 2,
};

struct MdrFrame {
    uint64_t address, bytes;  // in the address space of the display
    uint32_t width, height;   // pixels
    uint32_t stride;          // bytes from one line to the next
    enum MdrPixels pixels;
};

enum MdrFrameFault {
    MDR_FRAME_GOOD,
    MDR_FRAME_PIXELS,     // another format
    MDR_FRAME_SIZE,       // not the size of this screen
    MDR_FRAME_STRIDE,     // shorter than a line, not whole pixels, or more than the field of the hardware holds
    MDR_FRAME_MEMORY,     // the last line is past the end of the memory
    MDR_FRAME_RANGE,      // not on a page, or not in the memory of the display
};

enum {
    MDR_FRAME_ALIGN = 4096,       // the smallest page of the SMMU
    MDR_FRAME_STRIDE_MAX = 65535,
    MDR_FRAMES = 3,               // one on the panel, one on its way and one that waits
};

// Whether a screen can show a frame, or the first thing that is wrong with it. Any other connector has no size.
enum MdrFrameFault mdr_frame_check(unsigned connector, const struct MdrFrame *frame);

enum MdrDisplayResult {
    MDR_DISPLAY_OK,
    MDR_DISPLAY_INVALID,  // no such screen or mode, or a frame with a fault
    MDR_DISPLAY_OFF,      // the screen is off or has failed
    MDR_DISPLAY_BUSY,     // MDR_FRAMES frames are held, or a screen still reads this memory
    MDR_DISPLAY_STALE,    // the ticket is no longer held, or belongs to the other screen
};

// Names one frame of one screen. Zero is none, and no ticket comes twice.
typedef uint64_t MdrTicket;

enum MdrScreenState { MDR_SCREEN_OFF, MDR_SCREEN_ON, MDR_SCREEN_FAILED };

// Private. mdr_display_init sets it up.
struct MdrDisplay {
    uint64_t start, end;        // memory that the display may read
    uint64_t serial;
    struct MdrScreenFrames {
        enum MdrScreenState state;
        uint8_t mode;
        struct {
            uint64_t address, bytes;
            MdrTicket ticket;   // zero if free
        } held[MDR_FRAMES];     // the oldest first
    } screens[MDR_REAR_SCREEN];
};

// The display may read from start up to end.
bool mdr_display_init(struct MdrDisplay *display, uint64_t start, uint64_t end);

// Turn a screen on with one of the modes of mdr_panel. If it is already on, only its rate changes, and with a mode that
// does not exist it keeps the one it has.
enum MdrDisplayResult mdr_display_on(struct MdrDisplay *display, unsigned connector, unsigned mode);
enum MdrScreenState mdr_display_state(const struct MdrDisplay *display, unsigned connector);
unsigned mdr_display_hz(const struct MdrDisplay *display, unsigned connector);  // zero unless the screen is on

// Hold the memory of a frame for a screen. From here on nobody may write to it or give it away. The same memory may
// wait twice for one screen, but never for both.
enum MdrDisplayResult mdr_display_send(struct MdrDisplay *display, unsigned connector, const struct MdrFrame *frame,
                                       MdrTicket *ticket);

// The hardware confirmed that the panel has this frame. Older frames of the screen are free. This one stays held,
// because the hardware may send it again.
enum MdrDisplayResult mdr_display_shown(struct MdrDisplay *display, unsigned connector, MdrTicket ticket);

// The frame did not reach the hardware and never will.
enum MdrDisplayResult mdr_display_dropped(struct MdrDisplay *display, unsigned connector, MdrTicket ticket);

// A screen stopped answering. It takes no more frames, but may still read those that it has.
void mdr_display_failed(struct MdrDisplay *display, unsigned connector);

// The hardware confirmed that it reads nothing for this screen any more. Every frame of the screen is free.
void mdr_display_off(struct MdrDisplay *display, unsigned connector);

// Whether any screen may still read a part of this memory
bool mdr_display_holds(const struct MdrDisplay *display, uint64_t address, uint64_t bytes);

#ifdef __cplusplus
}
#endif
