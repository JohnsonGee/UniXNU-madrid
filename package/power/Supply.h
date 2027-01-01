// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Supplies, voltage levels, bandwidth, clocks, resets and fixed pins of every
// Madrid peripheral. In the kernel only iokit/Peripherals.cpp calls this, for touch, and
// the device tree nodes stay disabled.
//
// Each block lists its steps in the order of their activation. Turning it off
// undoes them in reverse. Blocks share many of these resources and a vote always
// replaces the previous one of the kernel, so one instance sends them all.
#pragma once
#include "ArtPower/Bandwidth.h"
#include "ArtPower/Clock.h"
#include "ArtPower/Qup.h"
#include "ArtPower/Spmi.h"
#include "ArtCore/Tlmm.h"

#ifdef __cplusplus
extern "C" {
#endif

enum MdrBlock {
    MDR_UFS_BLOCK,          // the host controller, its PHY and the storage device
    MDR_UFS_RESET_BLOCK,    // resets both and ends the link that the firmware left
    MDR_UFS_SYMBOLS_BLOCK,  // needs the running PHY
    MDR_USB_BLOCK,          // the controller, the high-speed PHY and its repeater
    MDR_USB_PHY_BLOCK,      // resets that PHY once its repeater runs
    MDR_USB_SS_BLOCK,
    MDR_USB_PIPE_BLOCK,     // needs the PLL settings of the SuperSpeed PHY
    MDR_PCIE_BLOCK,         // the root port of the radio chip. Its device stays in reset.
    MDR_PCIE_PIPE_BLOCK,    // needs the running PHY
    MDR_WLAN_BLOCK, MDR_BT_BLOCK,
    MDR_GMU_BLOCK, MDR_VIDEO_BLOCK, MDR_DISPLAY_BLOCK,
    MDR_PANEL1_BLOCK, MDR_PANEL2_BLOCK,    // both end with the panel in reset
    // Wide, front, ultrawide and tele with their EEPROM and lens motor, out of reset.
    // Load the sensor only after that. The stabilizer of the lens is separate. Early
    // boards, listed in data/camera-power.json, use L5M differently. Leave their
    // cameras off.
    MDR_CAMERA0_BLOCK, MDR_CAMERA0_OIS_BLOCK, MDR_CAMERA1_BLOCK, MDR_CAMERA2_BLOCK, MDR_CAMERA3_BLOCK,
    // The tele module has an SEM1218S (a) or a BU24631 (b), as its EEPROM tells. The
    // owner turns on the one that is there and never both.
    MDR_CAMERA3_OIS_A_BLOCK, MDR_CAMERA3_OIS_B_BLOCK,
    // The camera subsystem, its receiver with the write engine, the test generator, and
    // the PHYs of the tele, ultrawide, wide and front camera
    MDR_ISP_BLOCK, MDR_IFE_BLOCK, MDR_TPG_BLOCK,
    MDR_CSIPHY1_BLOCK, MDR_CSIPHY2_BLOCK, MDR_CSIPHY3_BLOCK, MDR_CSIPHY4_BLOCK,
    // Each processor needs these only until its firmware asks for the handover.
    MDR_MODEM_BLOCK, MDR_ADSP_BLOCK, MDR_CDSP_BLOCK, MDR_SOCCP_BLOCK,
    // Their drivers own the resets and bus pins.
    MDR_TOUCH1_BLOCK, MDR_TOUCH2_BLOCK, MDR_AMPS_BLOCK, MDR_HAPTIC_BLOCK,
    MDR_CHARGER_BLOCK,  // the bus of the charge pump and the fuel gauge with its pins
    MDR_BLOCKS
};

enum { MDR_SUPPLY_RAILS = 38, MDR_SUPPLY_LEVELS = 11 };

// The owner opens the RSC and SPMI once per boot and serializes every call that
// uses them, the supply or anything inside it. Both must outlive the supply.
struct MdrSupplyOwner {
    struct ArtRsc *rsc;
    struct ArtSpmi *spmi;                // NULL leaves out blocks that switch a PMIC pin
    struct ArtIo clocks[ART_BLOCKS];  // the GCC is required
    struct ArtIo tlmm;
    const uint8_t *cmd_db;                  // needed during open only
    size_t cmd_db_bytes;
    void (*sleep_us)(void *context, uint32_t us);  // at least us
    void *context;
};

// Start with zeroed storage. Drivers may use the pins and engines of their block
// through tlmm and qup. Everything else is private.
struct MdrSupply {
    struct ArtTlmm tlmm;
    struct ArtQup qup;
    struct ArtRsc *rsc;  // NULL while closed
    struct ArtSpmi *spmi;
    struct ArtClocks clocks;
    struct ArtBandwidth bandwidth;
    void (*sleep_us)(void *context, uint32_t us);
    void *context;
    bool released;
    uint32_t rails[MDR_SUPPLY_RAILS];  // addresses, or zero without one
    struct ArtResource levels[MDR_SUPPLY_LEVELS];
    // The confirmed vote plus one, or zero
    uint16_t rails_sent[MDR_SUPPLY_RAILS], levels_sent[MDR_SUPPLY_LEVELS];
    uint32_t mx_floor, cx_floor;
    uint8_t done[MDR_BLOCKS];  // steps that are on or may still turn on
    bool ready[MDR_BLOCKS];
};

// Look up every resource. No register is accessed. A rail or level that the
// database lacks only fails the blocks that need it. Open it once per boot
// because opening again would forget what is on.
bool mdr_supply_open(struct MdrSupply *supply, const struct MdrSupplyOwner *owner);

// Turn on a block that is off. Its parent, such as the controller of a pipe clock,
// must be on. A failure is undone before returning as far as the hardware confirms
// it. Clocks and domains that the firmware left on and that this start has not reached
// stay on, maybe at another rate, and may have lost their supply by then. Also false, without an
// effect, for a block that is not off, so the owner gives each block one user.
bool mdr_supply_on(struct MdrSupply *supply, unsigned block);

// Stop the user of the block first. The first step that is not confirmed stops the
// sequence, so a supply never drops before what depends on it. False means that
// something may still be on, so call again to continue. It is refused while a block
// that needs this one is not off. A block that is already off is accepted.
bool mdr_supply_off(struct MdrSupply *supply, unsigned block);

// Every step of the block is on, or none is. Both are false for a block that did not
// turn off completely.
bool mdr_supply_is_on(const struct MdrSupply *supply, unsigned block);
bool mdr_supply_is_off(const struct MdrSupply *supply, unsigned block);

// Pulse every reset of a block that is not off, for a controller that does not stop
// any other way. Until it succeeds do not touch the registers behind them, only repeat
// it. A block without resets is accepted. This leaves the storage device alone. Turn
// its block off and on to reset it together with the UFS controller.
bool mdr_supply_reset(struct MdrSupply *supply, unsigned block);

// The first vote of the kernel replaces that of the firmware, whose users are
// unknown. Until the release, a level with several users therefore stays at its
// highest and a rail with several users stays on. Call this when every running
// peripheral has its block on. The floors are the levels of MX and CX that the rest
// of the system needs. Repeat it after false.
bool mdr_supply_release(struct MdrSupply *supply, uint32_t mx_floor, uint32_t cx_floor);

#ifdef __cplusplus
}
#endif
