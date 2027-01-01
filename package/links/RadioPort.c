// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

#include "links/RadioPort.h"

enum { PERST = 102, RADIO = MDR_PCIE_RADIO };
enum { IDENTITY = 0x111117cb, NOT_READY = 0xffff0001 };  // the second while the chip still boots
enum {  // configuration space
    COMMAND = 4, MEMORY = 1 << 1, MASTER = 1 << 2, NO_LINE = 1 << 10,
    REVISION = 8, BAR = 0x10, WIDE = 4, KIND = 15
};
enum { WINDOW = 0x40300000, WINDOW_END = 0x44000000, MIB = 1 << 20 };
enum {
    PHY_US = 10000,  // qcom,ep-latency of the vendor tree
    POWERED_US = 100000, RELEASED_US = 1000, TRAINED_US = 100000,  // as the PCIe specification asks
    TRIES = 100, RETRY_US = 10000,                                 // one second to boot
    SPEED = 3
};

static void wait(const struct MdrRadioPort *p, uint32_t us) { p->supply->sleep_us(p->supply->context, us); }

static bool get(const struct MdrRadioPort *p, uint32_t at, uint32_t *value)
{
    return art_pcie_read(&p->port, RADIO, at, value) == ART_PCIE_OK;
}

static bool put(const struct MdrRadioPort *p, uint32_t at, uint32_t value)
{
    return art_pcie_write(&p->port, RADIO, at, value) == ART_PCIE_OK;
}

static bool set(const struct MdrRadioPort *p, uint32_t at, uint32_t value)
{
    uint32_t now;
    return put(p, at, value) && get(p, at, &now) && now == value;
}

// The command half of the register. Writing zeros to the status half clears nothing.
static bool command(const struct MdrRadioPort *p, uint32_t bits)
{
    uint32_t now;
    return put(p, COMMAND, bits) && get(p, COMMAND, &now) && (now & 0xffff) == bits;
}

bool mdr_radio_open(struct MdrRadioPort *p, const struct MdrRadioPortOwner *o)
{
    // Opening again would forget what is still on.
    if (!p || p->held) return false;
    p->supply = NULL;
    if (!o || !o->supply || !o->supply->rsc || !o->smmu || !art_pcie_open(&p->port, &o->port)) return false;
    p->smmu = o->smmu;
    p->supply = o->supply;
    return true;
}

static bool identify(const struct MdrRadioPort *p)
{
    for (unsigned tries = 0; tries < TRIES; ++tries) {
        uint32_t identity;
        const enum ArtPcieStatus status = art_pcie_read(&p->port, RADIO, 0, &identity);
        if (status == ART_PCIE_OK && identity != (uint32_t)NOT_READY) return identity == IDENTITY;
        if (status != ART_PCIE_OK && status != ART_PCIE_ABSENT) return false;
        wait(p, RETRY_US);
    }
    return false;
}

// Ask for the size of the first BAR and place it at the next multiple of that.
static bool place(const struct MdrRadioPort *p, struct MdrRadioPortRadio *r)
{
    uint32_t mask, revision;
    if (!command(p, NO_LINE) || !get(p, REVISION, &revision) || !put(p, BAR, UINT32_MAX) || !get(p, BAR, &mask) ||
        (mask & KIND & ~8u) != WIDE) return false;
    const uint32_t bytes = -(mask & ~(uint32_t)KIND);
    // Every power of two up to 32 MiB fits behind its alignment.
    if (!bytes || bytes & (bytes - 1) || bytes > WINDOW_END - WINDOW) return false;
    const uint32_t at = (WINDOW + bytes - 1) & -bytes, whole = bytes < MIB ? MIB : bytes;
    if (!set(p, BAR, at | (mask & KIND)) || !set(p, BAR + 4, 0) ||
        !art_pcie_window(&p->port, at, whole) || !command(p, NO_LINE | MEMORY)) return false;
    r->revision = (uint8_t)revision;
    r->bar = at;
    r->bar_bytes = bytes;
    return true;
}

static bool start(struct MdrRadioPort *p, struct MdrRadioPortRadio *r)
{
    static const struct ArtPcieStream streams[] = {{0, 0}, {RADIO, 1}};
    if (!mdr_supply_on(p->supply, MDR_PCIE_BLOCK)) return false;
    p->runs = true;
    // The first half of the PHY gives the pipe clock to the second one.
    if (!art_pcie_prepare(&p->port) || !art_pcie_phy_load(&p->port) ||
        !mdr_supply_on(p->supply, MDR_PCIE_PIPE_BLOCK) || !art_pcie_phy_start(&p->port)) return false;
    wait(p, PHY_US);
    if (!art_pcie_port(&p->port) || !mdr_supply_on(p->supply, MDR_WLAN_BLOCK)) return false;
    wait(p, POWERED_US);
    if (!art_pin_write(&p->supply->tlmm, PERST, true)) return false;
    wait(p, RELEASED_US);
    if (!art_pcie_train(&p->port, SPEED, &r->link)) return false;
    wait(p, TRAINED_US);
    // The link may have changed its speed in the meantime.
    return art_pcie_link(&p->port, &r->link) && art_pcie_route(&p->port, streams, 2) && identify(p) &&
           place(p, r);
}

bool mdr_radio_on(struct MdrRadioPort *p, struct MdrRadioPortRadio *r)
{
    if (!p || !p->supply || p->held || !r || !mdr_supply_is_off(p->supply, MDR_PCIE_BLOCK) ||
        !mdr_supply_is_off(p->supply, MDR_WLAN_BLOCK)) return false;
    *r = (struct MdrRadioPortRadio){0};
    p->held = true;
    p->ready = start(p, r);
    if (!p->ready) mdr_radio_off(p);
    return p->ready;
}

bool mdr_radio_dma(struct MdrRadioPort *p)
{
    return p && p->ready && mdr_smmu_check(p->smmu, MDR_SMMU_PCIE) &&
           command(p, NO_LINE | MEMORY | MASTER) && art_pcie_dma(&p->port, true);
}

// A port that does not stop, even when asked again, is reset while the chip is in reset
// and the link has no clock. The kit starts over then and has nothing left to stop. Until
// all of that is done the registers may not answer, so nothing else is tried.
static bool halt(struct MdrRadioPort *p)
{
    if (!art_pin_write(&p->supply->tlmm, PERST, false)) return false;
    if (!p->resets && (art_pcie_stop(&p->port) || art_pcie_stop(&p->port))) return true;
    p->resets = !mdr_supply_off(p->supply, MDR_PCIE_PIPE_BLOCK) ||
                !mdr_supply_reset(p->supply, MDR_PCIE_BLOCK) || !art_pcie_open(&p->port, &p->port.on);
    return !p->resets;
}

bool mdr_radio_off(struct MdrRadioPort *p)
{
    if (!p || !p->supply) return false;
    p->ready = false;
    if (!p->held) return true;
    if (p->runs) {
        if (!halt(p)) return false;
        p->runs = false;
    }
    p->held = !mdr_supply_off(p->supply, MDR_WLAN_BLOCK) ||
              !mdr_supply_off(p->supply, MDR_PCIE_PIPE_BLOCK) ||
              !mdr_supply_off(p->supply, MDR_PCIE_BLOCK);
    return !p->held;
}
