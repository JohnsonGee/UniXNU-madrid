// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// The USB controller in the device role with both PHYs and the repeater: power and
// start order. Nothing calls this yet and the device tree nodes stay disabled.
#pragma once
#include "power/SmmuOwner.h"
#include "power/Supply.h"
#include "ArtLinks/Usb.h"

#ifdef __cplusplus
extern "C" {
#endif

// The owner serializes every call that uses the supply, its SPMI or the SMMU. All
// of them must outlive the MdrUsb.
struct MdrUsbOwner {
    struct MdrSupply *supply;  // with the SPMI, which also reaches the repeater
    struct MdrSmmu *smmu;
    struct ArtIo io[ART_USB_WINDOWS];
    void (*sleep_us)(void *context, uint32_t us);  // gets the context of the controller
};

// Start with zeroed storage. Private.
struct MdrUsb {
    struct ArtUsb kit;
    struct MdrSupply *supply;  // NULL while closed
    struct MdrSmmu *smmu;
    bool held, runs, ready;       // something may be on, its parts may run, and the controller is prepared
    bool resets;                  // the controller and its PHYs are being reset
};

// No register is accessed.
bool mdr_usb_open(struct MdrUsb *usb, const struct MdrUsbOwner *owner);

// Power and prepare the controller, with SuperSpeed for the side of the plug that
// is in use now, or with high speed only. Needs mdr_smmu_map_memory first and the
// four USB blocks of the supply for itself. The driver of the controller then sets up
// its endpoints. It is refused while the embedded debugger uses the PHY. Turn it off
// and on again when the plug was turned. A failure is undone before returning as far
// as the hardware confirms it. After false turn it off until that succeeds, then it
// can be turned on again.
bool mdr_usb_on(struct MdrUsb *usb, bool super_speed);

// Tell the controller whether a host is on the cable. Nothing else senses it.
bool mdr_usb_host(struct MdrUsb *usb, bool present);

// Halt the controller after its driver has stopped and turn everything off. If it or
// the USB 3 PHY does not stop, the controller and both PHYs are reset. The first step
// that is not confirmed stops the sequence.
// False means that the controller may still reach memory or that something may still
// be on, so call again. The PHY also stays on while the debugger uses it. True if it
// was off.
bool mdr_usb_off(struct MdrUsb *usb);

#ifdef __cplusplus
}
#endif
