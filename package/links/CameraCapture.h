// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// RAW images of one camera or of the test generator in memory: power and start
// order. Nothing calls this yet and the device tree nodes stay disabled.
#pragma once
#include "ArtCamera/Csid.h"
#include "ArtCamera/Csiphy.h"
#include "power/SmmuOwner.h"
#include "power/Supply.h"
#include "ArtCamera/Tpg.h"

#ifdef __cplusplus
extern "C" {
#endif

// The cameras are 0 to 3 as in mdr_camera: wide, front, ultrawide and tele.
enum { MDR_CAPTURE_PATTERN = 4, MDR_CAPTURE_SOURCES };

// The owner serializes every call that uses the supply or the SMMU. Both must
// outlive the capture.
struct MdrCaptureOwner {
    struct MdrSupply *supply;
    struct MdrSmmu *smmu;
    // The limits have to cover 100 ms, a whole image with its blanking, and 10 ms for
    // each PHY. A limit that is too short keeps a part from stopping.
    struct ArtIo receiver;   // 0x92d3000
    struct ArtIo generator;  // 0x93fd000
    struct ArtIo path;       // 0x900b000
    struct ArtIo phys[4];    // 0x9525000, 0x9527000, 0x9529000 and 0x952b000
    void (*sleep_us)(void *context, uint32_t us);  // gets the context of a PHY
};

struct MdrCaptureMode {
    uint16_t width, height;
    uint8_t type, bits;  // CSI-2 data type and its bits per pixel
    uint8_t channel;
    uint16_t settle;     // settle count of the PHY for this mode, or zero for the usual one of the camera
};

// Start with zeroed storage. While it runs give receiver to art_capture_next and
// art_capture_give. Everything else is private.
struct MdrCapture {
    struct ArtCapture receiver;
    struct MdrSupply *supply;  // NULL while closed
    struct MdrSmmu *smmu;
    struct ArtIo generator, path, phys[4];
    void (*sleep_us)(void *context, uint32_t us);
    uint8_t source;
    bool held, ready, runs, fed;  // something may be on, all of it is on, and the receiver and its source may run
};

// No register is accessed.
bool mdr_capture_open(struct MdrCapture *capture, const struct MdrCaptureOwner *owner);

// Power the receiver and a source. The owner then loads the settings of a camera
// over its I2C bus and can also read its EEPROM. It needs the blocks ISP, IFE, TPG and
// CSIPHY1 to 4 of the supply and that of the camera for itself, so only one capture can
// be on. A failure is undone before returning as far as the hardware confirms it. After
// false turn it off until that succeeds, then it can be turned on again.
bool mdr_capture_on(struct MdrCapture *capture, unsigned source);

// Start the receiver, then the PHY or the test generator. A camera starts last,
// through its own registers. The buffers are device addresses above 1 MiB of the
// pages that mdr_smmu_map gave to MDR_SMMU_CAMERA, with a gap after each. That
// mapping stays, so never use their pages for anything else. Map them as writeback and
// inner shareable, as the vendor tree does, or clean them before and invalidate them
// after the use by the receiver. Three buffers or more keep images from getting lost.
// After false stop is needed before the next start.
bool mdr_capture_start(struct MdrCapture *capture, const struct MdrCaptureMode *mode,
                          const uint64_t *buffers, unsigned count);

// Stop the camera through its registers first. True means that the receiver and its
// source have stopped and that no new write begins. Nothing tells when the last writes
// have arrived in memory, and MdrSmmu cannot wait for them. So do not trust the
// buffer that was in use, and wait before using the buffers again. After false call it
// again.
bool mdr_capture_stop(struct MdrCapture *capture);

// Also stops what runs. Turn off the stabilizer of the camera first, because it is
// refused before that. The first step that is not confirmed stops the sequence. False
// means that something may still be on, so call again. Nothing here can reset a receiver
// or PHY that does not stop, so its supply then stays on. True if it was off.
bool mdr_capture_off(struct MdrCapture *capture);

#ifdef __cplusplus
}
#endif
