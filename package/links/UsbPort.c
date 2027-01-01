// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

#include "links/UsbPort.h"
#include "board/BoardData.inc"

enum { ORIENTATION = 60 };                    // high when the plug is flipped
enum { REPEATER = 7 + ART_SPMI_BUS1 };     // PMIH0108
static const uint8_t tunes[ART_USB_TUNES] = MDR_USB_TUNES, eyes[ART_USB3_EYES] = MDR_USB_EYES;

bool mdr_usb_open(struct MdrUsb *u, const struct MdrUsbOwner *o)
{
    // Opening again would forget what is still on.
    if (!u || u->held) return false;
    u->supply = NULL;
    if (!o || !o->supply || !o->supply->rsc || !o->supply->spmi || !o->smmu ||
        !art_usb_open(&u->kit, o->io, o->sleep_us)) return false;
    u->smmu = o->smmu;
    u->supply = o->supply;
    return true;
}

static bool start(struct MdrUsb *u, bool super_speed)
{
    struct MdrSupply *s = u->supply;
    // The last step of the first block waits until the PHY has its reference clock. If
    // the supply fails before that, a debugger on the PHY loses it unasked.
    if (!mdr_supply_on(s, MDR_USB_BLOCK)) return false;
    u->runs = true;
    if (!art_usb2_phy_rails(&u->kit, true) || !art_usb_repeater_on(s->spmi, REPEATER, tunes, false) ||
        !art_usb2_phy_free(&u->kit) || !mdr_supply_on(s, MDR_USB_PHY_BLOCK) ||
        !art_usb2_phy_start(&u->kit)) return false;
    if (super_speed) {
        bool flipped;
        // The first half of the PHY gives the pipe clock to the second one.
        if (!mdr_supply_on(s, MDR_USB_SS_BLOCK) || !art_pin_read(&s->tlmm, ORIENTATION, &flipped) ||
            !art_usb3_phy_load(&u->kit, flipped) || !mdr_supply_on(s, MDR_USB_PIPE_BLOCK) ||
            !art_usb3_phy_start(&u->kit, eyes)) return false;
    }
    return art_usb_start(&u->kit, super_speed);
}

bool mdr_usb_on(struct MdrUsb *u, bool super_speed)
{
    if (!u || !u->supply || u->held || !mdr_supply_is_off(u->supply, MDR_USB_BLOCK) ||
        !mdr_smmu_check(u->smmu, MDR_SMMU_USB)) return false;
    u->held = true;
    u->ready = start(u, super_speed);
    if (!u->ready) mdr_usb_off(u);
    return u->ready;
}

bool mdr_usb_host(struct MdrUsb *u, bool present)
{
    return u && u->ready && art_usb_vbus(&u->kit, present);
}

// A controller or USB 3 PHY that does not stop, even when asked again, is reset. Both PHYs
// and the controller then start over together, and the kit has nothing left to stop.
// Until all of that is done their registers may not answer, so nothing else is tried.
static bool halt(struct MdrUsb *u)
{
    struct MdrSupply *s = u->supply;
    if (!u->resets && (art_usb_stop(&u->kit) || art_usb_stop(&u->kit))) {
        if (!mdr_supply_off(s, MDR_USB_PIPE_BLOCK)) return false;
        if (art_usb3_phy_stop(&u->kit) || art_usb3_phy_stop(&u->kit)) return true;
    }
    // The debugger may have taken the other PHY in the meantime.
    u->resets = !mdr_supply_reset(s, MDR_USB_BLOCK) || !mdr_supply_off(s, MDR_USB_PIPE_BLOCK) ||
                !mdr_supply_reset(s, MDR_USB_SS_BLOCK) || !art_usb2_phy_free(&u->kit) ||
                !mdr_supply_reset(s, MDR_USB_PHY_BLOCK) ||
                !art_usb_open(&u->kit, u->kit.io, u->kit.sleep_us);
    return !u->resets;
}

bool mdr_usb_off(struct MdrUsb *u)
{
    if (!u || !u->supply) return false;
    u->ready = false;
    if (!u->held) return true;
    if (u->runs) {
        if (!halt(u) || !mdr_supply_off(u->supply, MDR_USB_SS_BLOCK) ||
            !mdr_supply_off(u->supply, MDR_USB_PHY_BLOCK) ||
            !art_usb2_phy_rails(&u->kit, false)) return false;
        u->runs = false;
    }
    u->held = !mdr_supply_off(u->supply, MDR_USB_BLOCK);
    return !u->held;
}
