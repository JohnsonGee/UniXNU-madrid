// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Storage, USB, the radio chip behind PCIe and the cameras: the order in which the
// board drives the supply and the SoC kit. Both are replaced by models of their documented rules.
// The kit has its own tests on simulated registers.
#include "board/Board.h"
#include "links/CameraCapture.h"
#include "links/RadioPort.h"
#include "links/StoragePort.h"
#include "links/UsbPort.h"
#include "board/BoardData.inc"
#include "CameraWires.inc"   // written by test_links.py from the device tree

extern "C" void *memset(void *to, int value, size_t n) {
    for (size_t i = 0; i < n; ++i) static_cast<volatile unsigned char *>(to)[i] = static_cast<unsigned char>(value);
    return to;
}
extern "C" void *memcpy(void *to, const void *from, size_t n) {
    for (size_t i = 0; i < n; ++i)
        static_cast<volatile unsigned char *>(to)[i] = static_cast<const unsigned char *>(from)[i];
    return to;
}
#define EXPECT(x) do { if (!(x)) return __LINE__; } while (0)
#define RULE(x) do { if (!(x) && !s.broken) s.broken = __LINE__; } while (0)

// IGNORED: the call fails without an effect. UNSURE: it works and still reports a
// failure. DEAD: this call and all later ones fail.
enum Fault { NONE, IGNORED, UNSURE, DEAD };
enum { OFF, PARTIAL, ON };
enum : uint64_t { LIST = 0x890000000, DATA = 0x890004000 };
enum { PAGE = MDR_STORAGE_PAGE, RADIO = MDR_PCIE_RADIO };
enum Step : uint8_t { CLOSED, OPEN, PREPARED, LOADED, RUNS, PORT, TRAINED, ROUTED };
enum UfsStep : uint8_t { UFS_CLOSED, UFS_OPEN, UFS_SAVED, UFS_PHY, UFS_LINKED, UFS_BROKEN };

struct Model {
    Fault fault;
    unsigned at, calls;
    bool hit, routed;
    int broken;
    uint64_t now;                       // microseconds
    uint8_t blocks[MDR_BLOCKS];
    uint64_t since[MDR_BLOCKS];      // when a block came on
    bool stuck, cleared;                // a controller stops only after a reset, which leaves the kit behind
    unsigned asked;                     // how often it did not stop
    bool dead;                          // the USB 3 PHY does not answer, not even after a reset
    unsigned pulsing;                   // blocks with a reset that may still be asserted
    bool leaving;                       // the owner turns it off, not a failed start
    // PCIe
    bool perst, fresh, failed, dma;     // fresh: reset and not used since
    uint8_t step;
    uint8_t speed;                      // that the link reaches after its training
    uint64_t phy, released, trained;
    unsigned booting;                   // reads until the radio answers
    uint32_t command, bar, bar_high, size, kind, window, window_bytes, identity;
    // USB
    uint8_t usb2, usb3, core;           // OFF, PARTIAL or ON
    bool notice, repeater, debugger, flipped, super_speed, host;
    // UFS
    uint8_t ufs, lanes, gear, limit;
    bool saved, left, host_runs, unstopped, halted, unfinished, device_reset, awake, initialized, changed[5];
    unsigned parked;                    // orders to power down
    unsigned busy;                      // polls until the device has initialized itself
    // Cameras
    uint8_t receiver, generator, phys[4];  // OFF, PARTIAL or ON
    bool source_asked, source_stuck;    // the PHY or generator was told to stop, and never does
    uint32_t aside[2];                  // parts of both shared cameras on the always-on path
    unsigned camera, settle;            // the one under test and its settle count if it is not the usual one
    uint8_t list[PAGE], data[PAGE];     // as the controller sees them
};
static Model s;
static uint8_t room[3*PAGE], *list, *data;  // Windows aligns no variable to a page
static uint8_t buffer[PAGE];
static MdrSupply supply;
static MdrSmmu smmu;
static ArtSpmi spmi;
static MdrRadioPort pcie;
static MdrUsb usb;
static MdrStoragePort ufs;
static MdrCapture capture;
static uint8_t usb_context, phy_context[4];   // the kit passes these on to the sleep functions

// Count a call that can fail. effect tells whether it changes the hardware.
static bool works(bool &effect) {
    const bool now = s.fault && s.calls == s.at, fails = now || (s.fault == DEAD && s.hit);
    ++s.calls;
    s.hit |= now;
    effect = !fails || s.fault == UNSURE;
    return !fails;
}
static bool on(unsigned block) { return s.blocks[block] == ON; }
// Registers may not answer behind a reset that was not confirmed.
static void answers() { RULE(!s.pulsing); }
static void pulsed(unsigned block, bool ok) { s.pulsing = ok ? s.pulsing & ~(1u << block) : s.pulsing | 1u << block; }
static uint64_t age(unsigned block) { return s.now - s.since[block]; }

static void sleep_us(void *context, uint32_t us) { RULE(context == &s); s.now += us; }
static void usb_sleep(void *context, uint32_t) { RULE(context == &usb_context); }
static void phy_sleep(void *context, uint32_t) { RULE(context == &phy_context[camera_phys[s.camera] - 1]); }
static uint32_t read32(void *, uint32_t) { return 0; }
static void write32(void *, uint32_t, uint32_t) {}
static void pause(void *) {}
static unsigned shared(unsigned camera) { return camera < 4 ? camera_paths[camera] : 2; }
static unsigned camera_block(unsigned camera) {
    const unsigned blocks[] = {MDR_CAMERA0_BLOCK, MDR_CAMERA1_BLOCK, MDR_CAMERA2_BLOCK, MDR_CAMERA3_BLOCK};
    return camera < 4 ? blocks[camera] : MDR_BLOCKS;
}
static const ArtIo io = {&s, read32, write32, pause, 7}, usb_io = {&usb_context, read32, write32, pause, 7};

// Supply

static uint8_t parent(unsigned block) {
    switch (block) {
    case MDR_UFS_RESET_BLOCK: case MDR_UFS_SYMBOLS_BLOCK: return MDR_UFS_BLOCK;
    case MDR_USB_PHY_BLOCK: case MDR_USB_SS_BLOCK: return MDR_USB_BLOCK;
    case MDR_USB_PIPE_BLOCK: return MDR_USB_SS_BLOCK;
    case MDR_PCIE_PIPE_BLOCK: return MDR_PCIE_BLOCK;
    case MDR_IFE_BLOCK: case MDR_TPG_BLOCK: case MDR_CSIPHY1_BLOCK: case MDR_CSIPHY2_BLOCK:
    case MDR_CSIPHY3_BLOCK: case MDR_CSIPHY4_BLOCK: return MDR_ISP_BLOCK;
    default: return MDR_BLOCKS;
    }
}

extern "C" bool mdr_supply_on(MdrSupply *, unsigned block) {
    RULE(s.blocks[block] == OFF && (parent(block) == MDR_BLOCKS || on(parent(block))));
    bool effect;
    const bool ok = works(effect);
    if (effect) {
        s.since[block] = s.now;
        if (block == MDR_PCIE_BLOCK) s.fresh = true;
        if (block == MDR_PCIE_PIPE_BLOCK) RULE(s.step == LOADED);
        if (block == MDR_USB_PHY_BLOCK) RULE(s.repeater && !s.debugger);
        if (block == MDR_USB_PIPE_BLOCK) RULE(s.usb3 == PARTIAL);
        // The master clock of a shared camera has to come from the main path.
        if (block == camera_block(s.camera) && shared(s.camera) < 2) RULE(!(s.aside[shared(s.camera)] & 256));
        if (block == MDR_UFS_SYMBOLS_BLOCK) RULE(s.ufs == UFS_PHY || (s.ufs == UFS_OPEN && !s.saved));
        if (block == MDR_UFS_RESET_BLOCK) {
            RULE(s.saved && s.halted && s.blocks[MDR_UFS_SYMBOLS_BLOCK] == OFF);
            // Only a controller that does not stop is reset on the way out.
            RULE(!s.leaving || s.asked > 1 || s.unfinished);
            s.host_runs = s.left = s.awake = s.initialized = s.unstopped = s.stuck = false;
            s.asked = 0;
            s.device_reset = true;
            s.gear = 0;
            for (bool &c : s.changed) c = true;
        }
    }
    if (block == MDR_UFS_RESET_BLOCK) pulsed(block, ok);
    if (block == MDR_UFS_RESET_BLOCK) s.unfinished = !ok;
    if (block == MDR_UFS_BLOCK) s.halted = s.unfinished = false;
    s.blocks[block] = ok ? ON : s.hit && s.fault == IGNORED ? OFF : PARTIAL;
    return ok;
}

extern "C" bool mdr_supply_off(MdrSupply *, unsigned block) {
    for (unsigned i = 0; i < MDR_BLOCKS; ++i) RULE(parent(i) != block || s.blocks[i] == OFF);
    if (s.blocks[block] == OFF) return true;
    switch (block) {
    case MDR_PCIE_BLOCK: RULE(s.step <= OPEN && !s.perst && !s.pulsing); break;
    case MDR_PCIE_PIPE_BLOCK: RULE((s.step <= OPEN || s.asked > 1) && !s.perst); break;
    case MDR_WLAN_BLOCK: RULE(!s.perst); break;
    case MDR_IFE_BLOCK: case MDR_ISP_BLOCK: RULE(s.receiver == OFF); break;
    case MDR_TPG_BLOCK: RULE(s.generator == OFF); break;
    case MDR_CSIPHY1_BLOCK: case MDR_CSIPHY2_BLOCK: case MDR_CSIPHY3_BLOCK: case MDR_CSIPHY4_BLOCK:
        RULE(s.phys[block - MDR_CSIPHY1_BLOCK] == OFF);
        break;
    case MDR_USB_BLOCK: RULE(!s.notice && s.core == OFF && s.usb2 == OFF && !s.pulsing); break;
    case MDR_USB_PHY_BLOCK: case MDR_USB_PIPE_BLOCK: RULE(s.core == OFF); break;
    case MDR_USB_SS_BLOCK: RULE(s.core == OFF && s.usb3 == OFF); break;
    // The firmware leaves its link asleep without any transfer.
    case MDR_UFS_BLOCK: RULE((!s.host_runs || s.left) && s.ufs == UFS_OPEN && !s.pulsing); break;
    case MDR_UFS_SYMBOLS_BLOCK: RULE(!s.host_runs || s.left || s.unstopped); break;
    default: break;
    }
    bool effect;
    const bool ok = works(effect);
    if (block == MDR_UFS_BLOCK && effect) s.awake = s.initialized = s.host_runs = s.left = false;
    if (block == MDR_USB_BLOCK && effect) s.repeater = false;
    if (block == MDR_UFS_RESET_BLOCK) s.unfinished |= !ok;
    s.blocks[block] = ok ? OFF : PARTIAL;
    return ok;
}

extern "C" bool mdr_supply_is_on(const MdrSupply *, unsigned block) { return on(block); }
extern "C" bool mdr_supply_is_off(const MdrSupply *, unsigned block) { return s.blocks[block] == OFF; }
extern "C" bool mdr_supply_reset(MdrSupply *, unsigned block) {
    // The last resort. The pipe clocks stop before the port and after the USB controller.
    RULE(s.asked > 1 || s.cleared);
    if (s.blocks[block] == OFF) return true;
    bool effect;
    const bool ok = works(effect);
    if (effect) {
        s.cleared = true;
        switch (block) {
        case MDR_PCIE_BLOCK:
            RULE(!s.perst && s.blocks[MDR_PCIE_PIPE_BLOCK] == OFF);
            s.stuck = s.dma = false;
            break;
        case MDR_USB_BLOCK: s.stuck = s.host = false; s.core = OFF; break;
        case MDR_USB_SS_BLOCK: RULE(s.core == OFF && s.blocks[MDR_USB_PIPE_BLOCK] == OFF); s.usb3 = OFF; break;
        case MDR_USB_PHY_BLOCK: RULE(s.core == OFF && !s.debugger); s.usb2 = PARTIAL; break;
        default: RULE(false);
        }
    }
    pulsed(block, ok);
    return ok;
}
// Try to stop a controller or a PHY. After a reset its kit has to confirm that or to open again.
static bool stops(bool &effect, bool stuck) {
    answers();
    effect = false;
    const bool ok = !stuck && works(effect);
    s.asked = ok ? 0 : s.asked + 1;
    if (ok) s.cleared = false;
    return ok;
}
extern "C" bool mdr_smmu_check(const MdrSmmu *owner, unsigned client) {
    RULE(owner == &smmu && client != MDR_SMMU_TOUCH && client != MDR_SMMU_DISPLAY);
    bool effect;
    return works(effect) && s.routed;
}

extern "C" bool art_pin_write(const ArtTlmm *tlmm, unsigned pin, bool high) {
    RULE(tlmm == &supply.tlmm && pin == 102 && (on(MDR_PCIE_BLOCK) || !high));
    bool effect;
    const bool ok = works(effect);
    if (effect) {
        if (high) {
            RULE(s.step == PORT && on(MDR_WLAN_BLOCK) && age(MDR_WLAN_BLOCK) >= 100000);
            s.released = s.now;
        }
        s.perst = high;
    }
    return ok;
}
extern "C" bool art_pin_read(const ArtTlmm *tlmm, unsigned pin, bool *high) {
    RULE(tlmm == &supply.tlmm && pin == 60 && on(MDR_USB_BLOCK));
    bool effect;
    *high = s.flipped;
    return works(effect);
}

// PCIe

extern "C" bool art_pcie_open(ArtPcie *kit, const ArtPcieAccess *access) {
    RULE((s.step <= OPEN || s.cleared) && !s.stuck && !s.pulsing);
    s.step = OPEN;
    s.failed = s.cleared = false;
    s.asked = 0;
    s.command = s.bar = s.bar_high = s.window_bytes = 0;
    kit->on = *access;
    return access->sleep_us != nullptr;
}
// Every step is accepted once, after the one before it. A failure leaves only stop.
static bool advance(Step from, Step to) {
    RULE(s.step == from && !s.failed && on(MDR_PCIE_BLOCK));
    bool effect;
    const bool ok = works(effect);
    s.step = to;
    s.failed = !ok;
    return ok;
}
extern "C" bool art_pcie_prepare(ArtPcie *) {
    RULE(s.fresh && !s.perst);
    s.fresh = false;
    return advance(OPEN, PREPARED);
}
extern "C" bool art_pcie_phy_load(ArtPcie *) { return advance(PREPARED, LOADED); }
extern "C" bool art_pcie_phy_start(ArtPcie *) {
    RULE(on(MDR_PCIE_PIPE_BLOCK));
    s.phy = s.now;
    return advance(LOADED, RUNS);
}
extern "C" bool art_pcie_port(ArtPcie *) {
    RULE(s.now - s.phy >= 10000);
    return advance(RUNS, PORT);
}
extern "C" bool art_pcie_train(ArtPcie *, uint8_t speed, ArtPcieLink *link) {
    RULE(speed == 3 && s.perst && s.now - s.released >= 1000);
    const bool ok = advance(PORT, TRAINED);
    *link = {uint8_t(ok), uint8_t(ok ? 2 : 0), 0x11};   // the lowest speed at first
    s.trained = s.now;
    return ok;
}
extern "C" bool art_pcie_link(const ArtPcie *, ArtPcieLink *link) {
    RULE(s.step == TRAINED && s.now - s.trained >= 100000);
    bool effect;
    const bool ok = works(effect) && s.speed;
    *link = {s.speed, uint8_t(s.speed ? 2 : 0), 0x11};
    return ok;
}
extern "C" bool art_pcie_route(ArtPcie *, const ArtPcieStream *streams, unsigned count) {
    RULE(count == 2 && !streams[0].device && !streams[0].stream && streams[1].device == RADIO &&
         streams[1].stream == 1 && s.now - s.trained >= 100000);
    return advance(TRAINED, ROUTED);
}
extern "C" ArtPcieStatus art_pcie_read(const ArtPcie *, uint16_t device, uint32_t at, uint32_t *value) {
    RULE(s.step == ROUTED && device == RADIO);
    bool effect;
    if (!works(effect)) return ART_PCIE_LINK;
    if (s.booting) {
        RULE(!at);
        *value = 0xffff0001;
        return --s.booting % 2 ? ART_PCIE_ABSENT : ART_PCIE_OK;
    }
    switch (at) {
    case 0: *value = s.identity; break;
    case 4: *value = 0x00100000 | s.command; break;
    case 8: *value = 0x02800001; break;
    case 0x10: *value = (s.bar & -s.size) | s.kind; break;
    case 0x14: *value = s.bar_high; break;
    default: RULE(false);
    }
    return ART_PCIE_OK;
}
extern "C" ArtPcieStatus art_pcie_write(const ArtPcie *, uint16_t device, uint32_t at, uint32_t value) {
    RULE(s.step == ROUTED && device == RADIO && !s.booting);
    bool effect;
    const bool ok = works(effect);
    if (effect) switch (at) {
    case 4:
        // Registers must not answer before they have a place, and no DMA without a route.
        RULE(!(value & 2) || (s.window_bytes && !s.bar_high && (s.bar & -s.size) >= s.window &&
                              (s.bar & -s.size) + s.size <= s.window + s.window_bytes));
        RULE(!(value & 4) || s.routed);
        s.command = value & 0x546;
        break;
    case 0x10: RULE(!(s.command & 2)); s.bar = value; break;
    case 0x14: RULE(!(s.command & 2)); s.bar_high = value; break;
    default: RULE(false);
    }
    return ok ? ART_PCIE_OK : ART_PCIE_LINK;
}
extern "C" bool art_pcie_window(const ArtPcie *, uint32_t address, uint32_t bytes) {
    RULE(s.step == ROUTED && bytes && !((address | bytes) & 0xfffff) && address >= 0x40300000 &&
         bytes <= 0x44000000 - address);
    bool effect;
    const bool ok = works(effect);
    s.window = address;
    s.window_bytes = effect ? bytes : 0;
    return ok;
}
extern "C" bool art_pcie_dma(const ArtPcie *, bool enable) {
    RULE(s.step == ROUTED && enable && s.routed);
    bool effect;
    const bool ok = works(effect);
    s.dma |= effect;
    return ok;
}
extern "C" bool art_pcie_stop(ArtPcie *) {
    RULE(!s.perst && on(MDR_PCIE_BLOCK) && (s.step < RUNS || on(MDR_PCIE_PIPE_BLOCK)));
    bool effect;
    const bool ok = stops(effect, s.stuck);
    if (effect) s.dma = false;
    if (ok) {
        s.step = OPEN;
        s.failed = false;
        s.command = s.bar = s.bar_high = s.window_bytes = 0;
    }
    return ok;
}

// USB

static void (*usb_wait)(void *, uint32_t);
extern "C" bool art_usb_open(ArtUsb *kit, const ArtIo *windows, void (*wait)(void *, uint32_t)) {
    RULE(s.core == OFF && s.usb2 != ON && s.usb3 == OFF && !s.pulsing);
    s.cleared = false;
    s.asked = 0;
    for (unsigned i = 0; windows && i < ART_USB_WINDOWS; ++i) {
        RULE(windows[i].read32);
        kit->io[i] = windows[i];
    }
    usb_wait = kit->sleep_us = wait;
    return windows && wait;
}
extern "C" bool art_usb2_phy_rails(ArtUsb *, bool enable) {
    RULE(on(MDR_USB_BLOCK) && s.core == OFF && !s.cleared && !s.pulsing);
    bool effect;
    const bool ok = works(effect);
    if (!enable && s.debugger) return false;
    s.usb2 = enable && ok ? PARTIAL : OFF;
    if (effect) s.notice = enable;
    return ok;
}
extern "C" bool art_usb_repeater_on(ArtSpmi *bus, uint8_t slave, const uint8_t *tune, bool host) {
    static const uint8_t vendor[] = {0x00, 0x0e, 0x01, 0x07, 0x03, 0x03, 0x00, 0x06, 0x02, 0x03, 0x01, 0x02};
    RULE(bus == &spmi && slave == 39 && !host && s.notice && on(MDR_USB_BLOCK));
    for (unsigned i = 0; i < sizeof(vendor); ++i) RULE(tune[i] == vendor[i]);
    bool effect;
    const bool ok = works(effect);
    s.repeater = effect;
    return ok;
}
extern "C" bool art_usb2_phy_free(const ArtUsb *) {
    RULE(on(MDR_USB_BLOCK));
    bool effect;
    return works(effect) && !s.debugger;
}
extern "C" bool art_usb2_phy_start(ArtUsb *) {
    RULE(on(MDR_USB_PHY_BLOCK) && s.repeater && s.usb2 == PARTIAL && s.core == OFF);
    bool effect;
    const bool ok = works(effect) && !s.debugger;
    if (ok) s.usb2 = ON;
    return ok;
}
extern "C" bool art_usb3_phy_load(ArtUsb *, bool flipped) {
    RULE(on(MDR_USB_SS_BLOCK) && s.usb3 == OFF && flipped == s.flipped);
    bool effect;
    s.usb3 = PARTIAL;
    return works(effect) && !s.dead;
}
extern "C" bool art_usb3_phy_start(ArtUsb *, const uint8_t *eye) {
    RULE(on(MDR_USB_PIPE_BLOCK) && s.usb3 == PARTIAL && eye[0] == 0x1f && eye[1] == 0x17);
    bool effect;
    const bool ok = works(effect);
    if (ok) s.usb3 = ON;
    return ok;
}
extern "C" bool art_usb3_phy_stop(ArtUsb *) {
    RULE(s.core == OFF && s.blocks[MDR_USB_PIPE_BLOCK] == OFF && !s.cleared);
    if (s.usb3 == OFF) return true;
    RULE(on(MDR_USB_SS_BLOCK));
    bool effect;
    const bool ok = stops(effect, s.dead);
    if (ok) s.usb3 = OFF;
    return ok;
}
extern "C" bool art_usb_start(ArtUsb *, bool super_speed) {
    RULE(on(MDR_USB_BLOCK) && s.usb2 == ON && s.core == OFF && (!super_speed || s.usb3 == ON) && s.routed);
    usb_wait(&usb_context, 5);
    bool effect;
    const bool ok = works(effect);
    s.core = ok ? ON : PARTIAL;
    s.super_speed = super_speed;
    return ok;
}
extern "C" bool art_usb_vbus(ArtUsb *, bool present) {
    RULE(s.core == ON);
    bool effect;
    const bool ok = works(effect);
    if (effect) s.host = present;
    return ok;
}
extern "C" bool art_usb_stop(ArtUsb *) {
    if (s.core == OFF && !s.cleared) return true;
    RULE(on(MDR_USB_BLOCK) && on(MDR_USB_PHY_BLOCK) && (!s.super_speed || on(MDR_USB_PIPE_BLOCK)));
    bool effect;
    const bool ok = stops(effect, s.stuck);
    if (ok) { s.core = OFF; s.host = false; }
    return ok;
}

// Cameras

enum { WIDTH = 4096, HEIGHT = 3072, STRIDE = 5120 };

// A link that fits the wiring of the camera under test, or the test generator
static bool fits(const ArtCsiLink &link) {
    if (s.camera == MDR_CAPTURE_PATTERN)
        return link.source == ART_CSI_GENERATOR && !link.cphy && link.lanes == 4 && link.order == 0x3210;
    // The same kind of link and lane order as in CameraCapture.c. The device tree only confirms the PHY.
    const bool cphy = s.camera == 0 || s.camera == 3;
    return link.source == camera_phys[s.camera] && link.cphy == cphy && link.lanes == (cphy ? 3 : 4) &&
           link.order == (cphy ? 0x210 : 0x3210);
}
extern "C" bool art_capture_open(ArtCapture *, const ArtIo *at) { return at->read32; }
extern "C" bool art_capture_start(ArtCapture *, const ArtCsiStream *stream, const uint64_t *buffers,
                                     unsigned count) {
    RULE(on(MDR_IFE_BLOCK) && s.receiver == OFF && s.routed && count == 2 && buffers[1] == 0x20000000);
    RULE(stream->width == WIDTH && stream->height == HEIGHT && stream->bits == 10 && stream->type == 0x2b &&
         stream->stride == STRIDE && stream->channel == 1 && stream->epd == !s.camera && fits(stream->link));
    s.source_asked = false;
    bool effect;
    const bool ok = works(effect);
    s.receiver = ok ? ON : effect ? PARTIAL : OFF;
    return ok;
}
extern "C" bool art_capture_stop(ArtCapture *) {
    if (s.receiver == OFF) return true;
    const bool fed = s.generator != OFF || (s.camera < 4 && s.phys[camera_phys[s.camera] - 1] != OFF);
    RULE(on(MDR_IFE_BLOCK) && (!fed || s.source_asked));
    bool effect;
    const bool ok = works(effect);
    if (ok) s.receiver = OFF;
    return ok;
}
extern "C" bool art_generator_start(const ArtIo *, const ArtCsiStream *stream, uint16_t frames,
                                       uint16_t clocks, uint16_t lines) {
    RULE(on(MDR_TPG_BLOCK) && s.receiver == ON && !frames && clocks >= 10 && lines && fits(stream->link));
    bool effect;
    const bool ok = works(effect);
    s.generator = ok ? ON : PARTIAL;
    return ok;
}
extern "C" bool art_generator_stop(const ArtIo *) {
    RULE(on(MDR_TPG_BLOCK));
    s.source_asked = true;
    bool effect;
    const bool ok = works(effect) && !s.source_stuck;
    if (ok) s.generator = OFF;
    return ok;
}
static uint8_t &phy_of(const ArtIo *at, void (*wait)(void *, uint32_t)) {
    const unsigned index = unsigned(static_cast<uint8_t *>(at->context) - phy_context);
    RULE(s.camera < 4 && index + 1 == camera_phys[s.camera] && on(MDR_CSIPHY1_BLOCK + index));
    wait(at->context, 1);
    return s.phys[index];
}
extern "C" bool art_csiphy_start(const ArtIo *at, const ArtCsiLink *link, uint32_t kbps, uint16_t settle,
                                    void (*wait)(void *, uint32_t)) {
    static const struct { uint32_t kbps; uint16_t settle; } vendor[] = {
        {7880000, 20}, {2395200, 42}, {2395200, 42}, {6785000, 40}};
    uint8_t &phy = phy_of(at, wait);
    const unsigned path = shared(s.camera);
    RULE(s.receiver == ON && phy == OFF && fits(*link) && kbps == vendor[s.camera].kbps &&
         settle == (s.settle ? s.settle : vendor[s.camera].settle) && (path > 1 || !(s.aside[path] & 1)));
    bool effect;
    const bool ok = works(effect);
    phy = ok ? ON : PARTIAL;
    return ok;
}
extern "C" bool art_csiphy_stop(const ArtIo *at, void (*wait)(void *, uint32_t)) {
    uint8_t &phy = phy_of(at, wait);
    RULE(shared(s.camera) > 1 || !(s.aside[shared(s.camera)] & 1));
    s.source_asked = true;
    bool effect;
    const bool ok = works(effect) && !s.source_stuck;
    if (ok) phy = OFF;
    return ok;
}
extern "C" bool art_camera_path(const ArtIo *, unsigned camera, uint32_t part, bool always_on) {
    RULE(on(MDR_ISP_BLOCK) && camera < 2 && camera == shared(s.camera));
    if (part == 256) RULE(s.blocks[camera_block(s.camera)] == OFF);
    else RULE(part == 1 && s.phys[camera_phys[s.camera] - 1] == OFF);
    bool effect;
    const bool ok = works(effect);
    if (effect) s.aside[camera] = always_on ? s.aside[camera] | part : s.aside[camera] & ~part;
    return ok;
}

// Storage

extern "C" bool art_ufs_open(ArtUfs *, const ArtIo *phy, const ArtIo *host,
                                void (*wait)(void *, uint32_t), void *) {
    RULE(s.ufs == UFS_CLOSED);
    s.ufs = UFS_OPEN;
    return phy->read32 && host->read32 && wait;
}
extern "C" bool art_ufs_adopt(ArtUfs *, uint64_t requests, ArtUfsLink *link) {
    RULE(s.ufs == UFS_OPEN && requests == LIST && on(MDR_UFS_BLOCK) && on(MDR_UFS_SYMBOLS_BLOCK) && s.routed);
    bool effect;
    const bool ok = works(effect) && s.left;
    if (s.left) s.ufs = ok ? UFS_LINKED : UFS_BROKEN;
    if (effect) s.left = s.halted = false;   // from here on it is up to the port to stop it
    *link = {0x70000000, 2, 5, 2};
    return ok;
}
extern "C" bool art_ufs_save(ArtUfs *) {
    RULE(on(MDR_UFS_BLOCK) && !(s.device_reset && !s.saved));
    if (!s.saved) answers();
    bool effect;
    if (!s.saved && !works(effect)) return false;
    s.saved = true;
    s.ufs = UFS_SAVED;
    return true;
}
extern "C" bool art_ufs_phy_start(ArtUfs *) {
    RULE(on(MDR_UFS_RESET_BLOCK) && !s.host_runs);
    if (s.ufs != UFS_SAVED) { RULE(false); return false; }
    bool effect;
    const bool ok = works(effect);
    s.ufs = ok ? UFS_PHY : UFS_BROKEN;
    return ok;
}
extern "C" bool art_ufs_link(ArtUfs *, uint64_t requests, ArtUfsLink *link) {
    RULE(s.ufs == UFS_PHY && requests == LIST && on(MDR_UFS_SYMBOLS_BLOCK) && s.routed);
    bool effect;
    const bool ok = works(effect);
    s.ufs = ok ? UFS_LINKED : UFS_BROKEN;
    s.host_runs |= effect;
    s.halted = false;
    *link = {0x70000000, 2, 0, 0};
    return ok;
}
extern "C" bool art_ufs_gear(ArtUfs *, unsigned gear) {
    RULE(gear && gear <= ART_UFS_GEARS);
    if (s.ufs != UFS_LINKED) return false;
    RULE(s.initialized);
    if (gear > s.limit) return false;
    bool effect;
    const bool ok = works(effect);
    if (ok) s.gear = uint8_t(gear);
    else s.ufs = UFS_BROKEN;
    return ok;
}
extern "C" bool art_ufs_stop(ArtUfs *) {
    RULE(s.ufs != UFS_CLOSED && on(MDR_UFS_BLOCK));
    bool effect;
    const bool ok = stops(effect, s.stuck);
    if (effect) s.host_runs = s.left = false;
    s.saved |= ok;
    s.halted = true;
    s.unstopped = !ok;
    s.ufs = ok ? UFS_OPEN : UFS_BROKEN;
    return ok;
}

// The storage device on the other side of the link
static void answer(unsigned tag) {
    uint8_t *tr = s.list + 32*tag, *cmd = s.list + MDR_QUEUE_COMMAND, *r = s.list + MDR_QUEUE_RESPONSE;
    RULE(tr[8] == 15 && tr[3] == (cmd[0] == 1 && cmd[1] & 0x40 ? 0x15 : 0x11));
    for (unsigned i = 0; i < 64; ++i) r[i] = 0;
    r[0] = uint8_t(cmd[0] | 0x20);
    r[2] = cmd[2];
    r[3] = cmd[3];
    tr[8] = 0;
    if (cmd[0] == 0x16) {
        r[12] = cmd[12];
        r[13] = cmd[13];
        RULE(cmd[13] == 1);
        if (cmd[12] == 6) s.busy = 3;
        else if (s.busy) { r[23] = 1; s.initialized = !--s.busy; }
    } else if (cmd[0] == 1) {
        const unsigned opcode = cmd[16], unit = cmd[2] == 0xd0 ? 3 : cmd[2];
        RULE(unit == 0 || unit == 3 || unit == 4);
        unsigned key = 0;
        if (!s.initialized) key = 2;
        else if (s.changed[unit]) { key = 6; s.changed[unit] = false; }
        else if (opcode == 0x1b) {
            s.awake = (cmd[20] & 0xf0) == 0x10;
            s.parked += cmd[20] == 0x30;
        }
        else if (!s.awake) key = 2;
        if (key) { r[7] = 2; r[11] = 20; r[33] = 18; r[34] = 0x70; r[36] = uint8_t(key); }
        else if (opcode == 0x9e) {
            for (unsigned i = 0; i < 32; ++i) s.data[i] = 0;
            s.data[6] = 3; s.data[7] = 231; s.data[10] = 16;
        }
        else if (opcode == 0x28) for (unsigned i = 0; i < 4096; ++i) s.data[i] = uint8_t(i * 7 + cmd[21]);
        else RULE(opcode == 0x1b || opcode == 0);
    } else RULE(!cmd[0] && !s.initialized);   // a device that is powered down may not answer this
}
extern "C" ArtUfsResult art_ufs_submit(ArtUfs *, unsigned slot, uint32_t polls) {
    RULE(on(MDR_UFS_BLOCK) && !slot && polls == 7 && s.routed);
    if (s.ufs == UFS_BROKEN) return ART_UFS_UNKNOWN;   // an earlier request or gear failed
    RULE(s.ufs == UFS_LINKED);
    bool effect;
    const bool ok = works(effect);
    if (effect) answer(slot);
    if (!ok) s.ufs = UFS_BROKEN;
    return ok ? ART_UFS_DONE : ART_UFS_UNKNOWN;
}

// The controller and the CPU only see each other's pages after cache maintenance.
static uint8_t *shared(void *memory, size_t bytes) {
    RULE(bytes == PAGE && (memory == list || memory == data));
    return memory == list ? s.list : s.data;
}
static void clean(void *context, void *memory, size_t bytes) {
    RULE(context == &s);
    memcpy(shared(memory, bytes), memory, PAGE);
}
static void invalidate(void *context, void *memory, size_t bytes) {
    RULE(context == &s);
    memcpy(memory, shared(memory, bytes), PAGE);
}

// Tests

// The link that the firmware left is not ours to stop before the first use.
static bool all_off() {
    for (uint8_t block : s.blocks) if (block != OFF) return false;
    for (uint8_t phy : s.phys) if (phy != OFF) return false;
    for (uint32_t parts : s.aside) if (parts != 257) return false;
    if (s.receiver != OFF || s.generator != OFF) return false;
    return !s.perst && s.step <= OPEN && !s.dma && s.usb2 == OFF && s.usb3 == OFF && s.core == OFF && !s.notice &&
           !s.host && (!s.host_runs || s.left);
}

static MdrCaptureOwner camera_owner() {
    MdrCaptureOwner owner = {&supply, &smmu, io, io, io, {io, io, io, io}, phy_sleep};
    for (unsigned i = 0; i < 4; ++i) owner.phys[i].context = &phy_context[i];
    return owner;
}

static void boot() {
    s = {};
    supply = {};
    pcie = {};
    usb = {};
    ufs = {};
    capture = {};
    supply.rsc = reinterpret_cast<ArtRsc *>(&s);   // only compared with NULL here
    supply.spmi = &spmi;
    supply.sleep_us = sleep_us;
    supply.context = &s;
    s.routed = s.left = s.host_runs = s.initialized = true;
    s.identity = 0x111117cb;
    s.size = 0x200000;
    s.kind = 4;
    s.booting = 5;
    s.limit = 5;
    s.speed = 3;
    s.aside[0] = s.aside[1] = 257;
    const MdrRadioPortOwner radio = {&supply, &smmu, {io, io, io, &s, sleep_us}};
    const MdrUsbOwner cable = {&supply, &smmu, {usb_io, io, io, io, io}, usb_sleep};
    const MdrStoragePortOwner storage = {&supply, &smmu, io, io, clean, invalidate, &s};
    const MdrCaptureOwner cameras = camera_owner();
    if (!mdr_radio_open(&pcie, &radio) || !mdr_usb_open(&usb, &cable) ||
        !mdr_capture_open(&capture, &cameras) ||
        !mdr_storage_open(&ufs, &storage)) s.broken = __LINE__;
}

static MdrRadioPortRadio radio;
static ArtUfsLink link;
static MdrStoragePages pages = {nullptr, nullptr, LIST, DATA};
static const uint64_t buffers[] = {0x10000000, 0x20000000};
static const MdrCaptureMode mode = {WIDTH, HEIGHT, 0x2b, 10, 1, 0};
enum { RADIO_CHIP, HIGH_SPEED, SUPER_SPEED, WIDE, FRONT, ULTRAWIDE, TELE, PATTERN, ADOPT, COLD, FLOWS };
static bool camera(unsigned flow) { return flow >= WIDE && flow <= PATTERN; }

static bool turn_on(unsigned flow) {
    s.leaving = false;
    if (camera(flow))
        return mdr_capture_on(&capture, s.camera = flow - WIDE) && mdr_capture_start(&capture, &mode, buffers, 2);
    if (flow == RADIO_CHIP) return mdr_radio_on(&pcie, &radio) && mdr_radio_dma(&pcie);
    if (flow == HIGH_SPEED || flow == SUPER_SPEED)
        return mdr_usb_on(&usb, flow == SUPER_SPEED) && mdr_usb_host(&usb, true);
    return mdr_storage_on(&ufs, &pages, &link);
}
static bool turn_off(unsigned flow) {
    s.leaving = true;
    if (camera(flow)) return mdr_capture_off(&capture);
    if (flow == RADIO_CHIP) return mdr_radio_off(&pcie);
    return flow == HIGH_SPEED || flow == SUPER_SPEED ? mdr_usb_off(&usb) : mdr_storage_off(&ufs);
}
static bool read_block() {
    MdrStorageUnit unit;
    if (!mdr_queue_unit(&ufs.queue, 0, &unit) || unit.blocks != 1000 ||
        !mdr_queue_read(&ufs.queue, &unit, 9, 1, buffer)) return false;
    // The storage of a phone is read-only.
    if (mdr_queue_write(&ufs.queue, &unit, 9, 1, buffer, true) || mdr_queue_flush(&ufs.queue, &unit)) return false;
    for (unsigned i = 0; i < 4096; ++i) if (buffer[i] != uint8_t(i * 7 + 9)) return false;
    return true;
}
static bool usable(unsigned flow) {
    if (camera(flow)) {
        if (s.receiver != ON || s.generator != (flow == PATTERN ? ON : OFF)) return false;
        for (unsigned i = 0; i < 4; ++i)
            if (s.phys[i] != (flow < PATTERN && i + 1 == camera_phys[flow - WIDE] ? ON : OFF)) return false;
        return flow == PATTERN || on(camera_block(flow - WIDE));
    }
    if (flow == RADIO_CHIP)
        return s.dma && s.command == 0x406 && radio.link.speed == 3 && radio.link.lanes == 2 && radio.revision == 1 &&
               radio.bar == (s.bar & -s.size) && radio.bar_bytes == s.size && !(radio.bar % s.size);
    if (flow == HIGH_SPEED || flow == SUPER_SPEED)
        return s.core == ON && s.host && s.super_speed == (flow == SUPER_SPEED) &&
               on(MDR_USB_PIPE_BLOCK) == (flow == SUPER_SPEED);
    return s.awake && s.ufs == UFS_LINKED && link.lanes == 2 && link.gear == 5 && link.rate == 2 && read_block();
}
static void prepare(unsigned flow) {
    boot();
    if (flow == COLD) s.left = s.host_runs = s.initialized = false;
    s.calls = 0;
}

static int healthy() {
    const unsigned calls[FLOWS] = {33, 9, 14, 7, 9, 9, 7, 6, 6, 23};
    for (unsigned flow = 0; flow < FLOWS; ++flow) {
        prepare(flow);
        for (unsigned round = 0; round < 3; ++round) {
            EXPECT(turn_on(flow) && usable(flow) && !s.broken);
            // Two more for the size and the block that usable asks for
            EXPECT(round || s.calls == calls[flow] + 2 * (flow >= ADOPT));
            EXPECT(!turn_on(flow) && usable(flow));       // already on
            EXPECT(turn_off(flow) && all_off() && !s.broken && turn_off(flow));
            EXPECT(s.parked == (flow >= ADOPT ? round + 1 : 0));
            EXPECT(!mdr_usb_host(&usb, true) && !mdr_radio_dma(&pcie));
            if (flow >= ADOPT) EXPECT(!read_block());
            s.booting = 3;
        }
    }
    return 0;
}

static int refused() {
    // Nothing starts without a route.
    for (unsigned flow = 0; flow < FLOWS; ++flow) {
        prepare(flow);
        s.routed = false;
        EXPECT(!turn_on(flow) && !s.broken && !s.dma);
        EXPECT(turn_off(flow) && all_off() && !s.broken);
    }
    prepare(RADIO_CHIP);
    radio.link.speed = radio.revision = 1;
    s.fault = IGNORED;
    EXPECT(!mdr_radio_on(&pcie, &radio) && !radio.link.speed && !radio.revision && all_off());
    s.fault = NONE;
    EXPECT(mdr_radio_on(&pcie, &radio) && s.command == 0x402 && !s.dma);   // no DMA unless asked
    // Another chip, a chip that never answers, and BARs that are broken or do not fit
    for (unsigned i = 0; i < 10; ++i) {
        prepare(RADIO_CHIP);
        if (i == 0) s.identity = 0x110717cb;
        if (i == 1) s.booting = 1000000;
        if (i == 2) s.size = 0x4000000;
        if (i == 3) s.size = 0x1000;
        if (i == 4) s.size = 0x1000000;
        if (i == 5) s.size = 0x2000000;   // ends with the window
        if (i == 6) s.kind = 12;          // prefetchable
        if (i == 7) s.kind = 0;
        if (i == 8) s.size = 0x300000;
        if (i == 9) s.kind = 5;           // not memory
        const bool fits = i > 2 && i < 7;
        EXPECT(turn_on(RADIO_CHIP) == fits && !s.broken && (fits ? usable(RADIO_CHIP) : all_off()));
        EXPECT(i != 1 || s.now > 1000000);
        EXPECT(fits || radio.link.speed == 3);
    }
    // A link that gets slower or goes down after its training
    for (unsigned speed = 0; speed < 4; ++speed) {
        prepare(RADIO_CHIP);
        s.speed = uint8_t(speed);
        EXPECT(turn_on(RADIO_CHIP) == !!speed && !s.broken && radio.link.speed == speed && (speed || all_off()));
    }
    // Somebody else uses a block. Nothing happens to it, whatever is asked.
    for (unsigned flow = 0; flow < FLOWS; ++flow) {
        const unsigned whole = camera(flow) ? MDR_ISP_BLOCK : flow == RADIO_CHIP ? MDR_PCIE_BLOCK
                             : flow >= ADOPT ? MDR_UFS_BLOCK : MDR_USB_BLOCK;
        const unsigned extra = flow == RADIO_CHIP ? MDR_WLAN_BLOCK : flow == PATTERN ? MDR_TPG_BLOCK
                             : camera(flow) ? camera_block(flow - WIDE) : whole;
        const unsigned used[] = {whole, extra};
        for (const unsigned block : used) {
            prepare(flow);
            s.blocks[block] = ON;
            EXPECT(!turn_on(flow) && turn_off(flow) && on(block) && !s.calls && !s.broken);
            s.blocks[block] = OFF;
            EXPECT(turn_on(flow) && usable(flow) && turn_off(flow) && all_off() && !s.broken);
        }
    }
    // Pages that do not fit are refused before the link of the firmware is lost.
    prepare(ADOPT);
    const MdrStoragePages good = pages;
    for (unsigned i = 0; i < 10; ++i) {
        pages = good;
        if (i == 0) pages.descriptors = nullptr;
        if (i == 1) pages.data = nullptr;
        if (i == 2) pages.data = pages.descriptors;
        if (i == 3) pages.descriptors_iova = 0;
        if (i == 4) pages.data_iova = 0;
        if (i == 5) pages.data_iova = pages.descriptors_iova;
        if (i == 6) pages.descriptors += 4096;
        if (i == 7) pages.data += 4096;
        if (i == 8) pages.descriptors_iova += 4096;
        if (i == 9) pages.data_iova += 4096;
        EXPECT(!turn_on(ADOPT) && !s.calls);
    }
    pages = good;
    EXPECT(turn_on(ADOPT) && usable(ADOPT) && s.gear == 0 && turn_off(ADOPT) && !s.broken);   // no new link
    // The debugger keeps the PHY. Its supply stays on until it lets go.
    prepare(SUPER_SPEED);
    s.debugger = true;
    EXPECT(!turn_on(SUPER_SPEED) && !s.broken && s.notice && on(MDR_USB_BLOCK) && !turn_off(SUPER_SPEED));
    EXPECT(!turn_on(SUPER_SPEED) && s.notice && on(MDR_USB_BLOCK));
    s.debugger = false;
    EXPECT(turn_off(SUPER_SPEED) && all_off());
    s.flipped = true;
    EXPECT(turn_on(SUPER_SPEED) && usable(SUPER_SPEED) && !s.broken);
    // A slower device gets the highest gear that both ends support.
    for (unsigned limit = 0; limit <= 5; ++limit) {
        prepare(COLD);
        s.limit = uint8_t(limit);
        EXPECT(turn_on(COLD) == !!limit && !s.broken && (limit ? link.gear == limit && read_block() : all_off()));
    }
    // Images can stop and start while the camera keeps its power and settings.
    prepare(FRONT);
    s.camera = 1;
    EXPECT(!mdr_capture_start(&capture, &mode, buffers, 2) && !mdr_capture_on(&capture, MDR_CAPTURE_SOURCES));
    EXPECT(mdr_capture_on(&capture, 1) && !mdr_capture_on(&capture, 1) && s.calls == 5);
    const uint64_t low[] = {0x10000000, 0xfffff}, first[] = {0, 0x20000000}, least[] = {0x100000, 0x20000000};
    EXPECT(!mdr_capture_start(&capture, nullptr, buffers, 2) && !mdr_capture_start(&capture, &mode, nullptr, 2));
    EXPECT(!mdr_capture_start(&capture, &mode, low, 2) &&
           !mdr_capture_start(&capture, &mode, first, 2) && s.receiver == OFF && !capture.runs);
    for (unsigned i = 0; i < 2; ++i) {
        EXPECT(mdr_capture_start(&capture, &mode, i ? least : buffers, 2) && usable(FRONT));
        EXPECT(!mdr_capture_start(&capture, &mode, buffers, 2) && usable(FRONT));
        EXPECT(mdr_capture_stop(&capture) && s.receiver == OFF && s.phys[3] == OFF && s.aside[0] == 1);
        EXPECT(on(MDR_CAMERA1_BLOCK) && mdr_capture_stop(&capture));
    }
    EXPECT(turn_off(FRONT) && !mdr_capture_start(&capture, &mode, buffers, 2) && all_off() && !s.broken);
    s.settle = 34;   // for a mode that differs from the others
    s.camera = 3;
    MdrCaptureMode other = mode;
    other.settle = 34;
    EXPECT(mdr_capture_on(&capture, 3) && mdr_capture_start(&capture, &other, buffers, 2) && usable(TELE));
    EXPECT(!mdr_capture_open(&capture, nullptr) && turn_off(TELE) && all_off() && !s.broken);
    // A read of an older generation never reaches the controller.
    prepare(ADOPT);
    EXPECT(turn_on(ADOPT));
    const uint64_t old = ufs.queue.generation;
    EXPECT(turn_off(ADOPT) && turn_on(ADOPT) && ufs.queue.generation != old && read_block() && link.gear == 5);
    const unsigned calls = s.calls;
    EXPECT(!ufs.queue.submit(&ufs, old, 0, 0) && !ufs.queue.submit(&ufs, 0, 0, 0) && s.calls == calls);
    s.fault = IGNORED;
    s.at = calls;
    EXPECT(!ufs.queue.submit(&ufs, ufs.queue.generation, 0, 0) && turn_off(ADOPT) && turn_on(ADOPT));
    s.fault = NONE;
    // Opening again would forget what is on.
    const MdrStoragePortOwner storage = {&supply, &smmu, io, io, clean, invalidate, &s};
    const MdrUsbOwner cable = {&supply, &smmu, {usb_io, io, io, io, io}, usb_sleep};
    const MdrRadioPortOwner chip = {&supply, &smmu, {io, io, io, &s, sleep_us}};
    EXPECT(!mdr_storage_open(&ufs, &storage) && usable(ADOPT));
    EXPECT(turn_on(HIGH_SPEED) && !mdr_usb_open(&usb, &cable) && usable(HIGH_SPEED));
    EXPECT(turn_on(RADIO_CHIP) && !mdr_radio_open(&pcie, &chip) && usable(RADIO_CHIP) && !s.broken);
    EXPECT(turn_off(HIGH_SPEED) && turn_off(RADIO_CHIP) && turn_off(ADOPT) && all_off());
    // Incomplete owners
    const MdrCaptureOwner cameras = camera_owner();
    for (unsigned i = 0; i < 14; ++i) {
        boot();
        pcie = {};
        usb = {};
        ufs = {};
        capture = {};
        s.step = s.ufs = 0;
        MdrStoragePortOwner a = storage;
        MdrUsbOwner b = cable;
        MdrRadioPortOwner c = chip;
        MdrCaptureOwner d = cameras;
        if (i == 0) supply.rsc = nullptr;
        if (i == 1) a.supply = b.supply = c.supply = d.supply = nullptr;
        if (i == 2) a.smmu = b.smmu = c.smmu = d.smmu = nullptr;
        if (i == 3) a.clean = nullptr;
        if (i == 4) a.invalidate = nullptr;
        if (i == 5) supply.spmi = nullptr;
        if (i == 6) supply.sleep_us = nullptr;
        if (i == 7) b.sleep_us = d.sleep_us = nullptr;
        if (i == 8) d.receiver.read32 = nullptr;
        if (i == 9) d.generator.read32 = nullptr;
        if (i == 10) d.path.read32 = nullptr;
        if (i == 11) d.phys[0].read32 = nullptr;
        if (i == 12) d.phys[3].read32 = nullptr;
        const bool common = i < 3;
        EXPECT(mdr_storage_open(&ufs, &a) == !(common || i == 3 || i == 4 || i == 6));
        EXPECT(mdr_usb_open(&usb, &b) == !(common || i == 5 || i == 7));
        EXPECT(mdr_radio_open(&pcie, &c) == !common);
        EXPECT(mdr_capture_open(&capture, &d) == !(common || (i >= 7 && i < 13)));
        if (!common) continue;
        for (unsigned flow = 0; flow < FLOWS; ++flow) EXPECT(!turn_on(flow) && !turn_off(flow) && !s.calls);
    }
    // A refused owner leaves it closed.
    boot();
    s.calls = 0;
    EXPECT(!mdr_usb_open(&usb, nullptr) && !turn_on(HIGH_SPEED) && !mdr_radio_open(&pcie, nullptr) &&
           !turn_on(RADIO_CHIP) && !mdr_capture_open(&capture, nullptr) && !turn_on(WIDE) && !s.calls);
    EXPECT(!mdr_capture_open(nullptr, &cameras) && !mdr_capture_on(nullptr, 0) && !mdr_capture_stop(nullptr) &&
           !mdr_capture_start(nullptr, &mode, buffers, 2) && !mdr_capture_off(nullptr));
    EXPECT(!mdr_storage_open(nullptr, &storage) && !mdr_storage_open(&ufs, nullptr));
    EXPECT(!mdr_usb_open(nullptr, &cable) && !mdr_radio_open(nullptr, &chip));
    EXPECT(!mdr_usb_on(nullptr, false) && !mdr_usb_off(nullptr) && !mdr_usb_host(nullptr, true));
    EXPECT(!mdr_radio_on(nullptr, &radio) && !mdr_radio_off(nullptr) && !mdr_radio_dma(nullptr));
    EXPECT(!mdr_storage_on(nullptr, &pages, &link) && !mdr_storage_off(nullptr));
    boot();
    s.calls = 0;
    EXPECT(!mdr_radio_on(&pcie, nullptr) && !mdr_storage_on(&ufs, nullptr, &link));
    EXPECT(!mdr_storage_on(&ufs, &pages, nullptr) && !s.calls);
    return 0;
}

static unsigned runs, failures;
// Let every call of a start and stop fail once, or all from there on. What is
// reported as working must work, and nothing may stay on unnoticed.
static int damaged() {
    for (unsigned flow = 0; flow < FLOWS; ++flow)
        for (unsigned fault = IGNORED; fault <= DEAD; ++fault)
            for (unsigned at = 0;; ++at) {
                prepare(flow);
                s.fault = Fault(fault);
                s.at = at;
                const bool started = turn_on(flow), during = s.hit;
                // All but storage have a last call that leaves the rest on.
                const bool half = !started && (usb.ready || pcie.ready || capture.ready);
                if (during && !started && !half && fault != DEAD) EXPECT(all_off());
                if (started) {
                    // Check a start that recovered without the fault getting in the way.
                    const Model kept = s;
                    s.fault = NONE;
                    EXPECT(usable(flow));
                    s.fault = kept.fault;
                    s.calls = kept.calls;
                }
                const bool stopped = turn_off(flow);
                EXPECT(!s.broken && stopped == all_off());
                if (!s.hit) {
                    EXPECT(started && stopped && at >= 10);
                    break;
                }
                ++runs;
                failures += !(started && stopped);
                s.fault = NONE;
                EXPECT(turn_off(flow) && all_off() && !s.broken);
                s.booting = 2;
                EXPECT(turn_on(flow) && usable(flow) && turn_off(flow) && all_off() && !s.broken);
            }
    return 0;
}

// A controller or PHY that only a reset can stop, also with a fault at every call on the
// way and while the debugger uses the other PHY
static int hanging() {
    static const struct { unsigned flow; bool controller, phy, debugger; } cases[] = {
        {RADIO_CHIP, true, false, false}, {HIGH_SPEED, true, false, false}, {SUPER_SPEED, true, false, false},
        {SUPER_SPEED, false, true, false}, {SUPER_SPEED, true, true, false}, {HIGH_SPEED, true, false, true},
        {SUPER_SPEED, true, false, true}, {SUPER_SPEED, false, true, true}, {SUPER_SPEED, false, false, true},
        {ADOPT, true, false, false}, {COLD, true, false, false}};
    for (const auto &c : cases)
        for (unsigned fault = NONE; fault <= DEAD; ++fault)
            for (unsigned at = 0;; ++at) {
                prepare(c.flow);
                EXPECT(turn_on(c.flow) && usable(c.flow));
                s.stuck = c.controller;
                s.dead = c.phy;
                s.debugger = c.debugger;
                s.calls = 0;
                s.fault = Fault(fault);
                s.at = at;
                const bool stopped = turn_off(c.flow);
                EXPECT(!s.broken && stopped == all_off() && (!stopped || !s.stuck));
                const bool hit = s.hit;
                if (hit) {
                    ++runs;
                    failures += !stopped;
                }
                s.fault = NONE;
                // The debugger keeps its PHY and the supply of that.
                if (c.debugger) EXPECT(!stopped && !turn_off(c.flow) && s.usb2 == ON && s.notice && s.core == OFF &&
                                       on(MDR_USB_BLOCK) && !s.broken);
                s.debugger = false;
                EXPECT((hit || stopped != c.debugger) && turn_off(c.flow) && all_off() && !s.stuck && !s.broken);
                s.booting = 2;
                s.dead = false;
                EXPECT(turn_on(c.flow) && usable(c.flow) && turn_off(c.flow) && all_off() && !s.broken);
                if (!hit) break;
            }
    // A USB 3 PHY that never answers leaves high speed.
    for (unsigned fault = NONE; fault <= DEAD; ++fault)
        for (unsigned at = 0;; ++at) {
            prepare(SUPER_SPEED);
            s.dead = true;
            s.fault = Fault(fault);
            s.at = at;
            EXPECT(!turn_on(SUPER_SPEED) && !s.broken && (s.hit || all_off()));
            const bool hit = s.hit;
            s.fault = NONE;
            EXPECT(turn_off(SUPER_SPEED) && all_off() && turn_on(HIGH_SPEED) && usable(HIGH_SPEED));
            EXPECT(turn_off(HIGH_SPEED) && all_off() && !s.broken);
            if (!hit) break;
        }
    // No reset helps a camera. Its source and the receiver stop without each other, and the supply stays.
    for (unsigned flow = WIDE; flow <= PATTERN; ++flow) {
        prepare(flow);
        EXPECT(turn_on(flow));
        s.source_stuck = true;
        EXPECT(!turn_off(flow) && !turn_off(flow) && s.receiver == OFF && on(MDR_IFE_BLOCK) && !s.broken);
        EXPECT(flow == PATTERN ? s.generator != OFF && on(MDR_TPG_BLOCK) : on(camera_block(flow - WIDE)));
        s.source_stuck = false;
        EXPECT(turn_off(flow) && all_off() && !s.broken);
    }
    return 0;
}

// Zero or the line of the first failed check. The counts cover the sweep.
extern "C" int mdr_power_test(unsigned counts[2]) {
    list = room + (-uintptr_t(room) & (PAGE - 1));
    data = list + PAGE;
    pages.descriptors = list;
    pages.data = data;
    int (*const parts[])() = {healthy, refused, damaged, hanging};
    for (auto part : parts)
        if (const int line = part()) return line;
    counts[0] = runs;
    counts[1] = failures;
    return 0;
}

#ifndef _WIN32
#include <stdio.h>
int main() {
    unsigned counts[2] = {};
    const int line = mdr_power_test(counts);
    printf("%d %d %u %u\n", line, s.broken, counts[0], counts[1]);
    return line != 0;
}
#endif
