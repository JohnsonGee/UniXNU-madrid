// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

#include "touch/TouchPower.h"
#include "board/BoardData.inc"

// In the order of their activation. Each depends on the ones before it.
enum { SUPPLY = 1, LINES = 2, RESET = 4 };
enum { MAIN, REAR, SPI_LINES = 4 };
enum {
    SOURCE_HZ = 75000000,  // allowed by the levels of both blocks
    // Published Goodix code waits 4 ms and 200 ms after reset. The first 4 ms
    // precede a write that is not needed here. The Madrid drivers wait 100 ms for
    // the main controller and 103 ms for the rear one, but retry the first read.
    BOOT_US = 204000,
    // The longer wait of both Madrid drivers
    RESET_OFF_US = 2000
};

static const struct {
    uint8_t lines[SPI_LINES];  // receive, transmit, clock and select. The SoC fixes these pins.
    uint8_t receive_milliamps;
    enum ArtPull irq;
} wires[] = {{{48, 49, 50, 51}, 4, ART_PULL_UP}, {{28, 29, 30, 31}, 6, ART_PULL_NONE}};
static const uint8_t gpios[] = {MDR_TOUCH_GPIOS};
enum { SYNC = 2 };   // its place in gpios. Only the main controller has one.

static const struct MdrScreen *panel_of(unsigned side) { return mdr_screen(MDR_MAIN_SCREEN + side); }

static bool gpio(const struct MdrTouchPower *p, unsigned pin, enum ArtPull pull, enum ArtDrive drive)
{
    const bool reset = pin == panel_of(MAIN)->reset || pin == panel_of(REAR)->reset;
    const struct ArtPin config = {0, reset ? 6 : 2, pull, drive};
    return art_pin_set(&p->supply->tlmm, pin, &config);
}

// No signal may feed an unpowered controller through its inputs.
static bool quiet(const struct MdrTouchPower *p, unsigned side)
{
    if (!gpio(p, panel_of(side)->irq, ART_PULL_DOWN, ART_PIN_INPUT) ||
        (side == MAIN && !gpio(p, gpios[SYNC], ART_PULL_DOWN, ART_PIN_INPUT))) return false;
    for (unsigned i = 0; i < SPI_LINES; ++i)
        if (!gpio(p, wires[side].lines[i], ART_PULL_DOWN, ART_PIN_INPUT)) return false;
    return true;
}

bool mdr_touch_power_open(struct MdrTouchPower *p, const struct MdrTouchOwner *o)
{
    // Opening again would forget what is still on.
    if (!p || p->sides[MAIN].held || p->sides[REAR].held) return false;
    p->supply = NULL;
    if (!o || !o->supply || !o->supply->rsc || (!o->spi[MAIN] && !o->spi[REAR]) ||
        (o->spi[REAR] && !o->supply->spmi)) return false;
    for (unsigned side = MAIN; side <= REAR; ++side) {
        const struct geni_spi *spi = o->spi[side];
        if (spi && (!spi->se.rd || !spi->se.wr || !spi->wrapper.rd)) return false;
        p->sides[side].spi = o->spi[side];
    }
    p->dma = o->dma;
    p->supply = o->supply;
    return true;
}

static void wait(const struct MdrTouchPower *p, uint32_t us) { p->supply->sleep_us(p->supply->context, us); }

static bool undo(const struct MdrTouchPower *p, unsigned side, unsigned stage)
{
    const struct MdrScreen *panel = panel_of(side);
    switch (stage) {
    case RESET:
        if (!art_pin_disarm(&p->supply->tlmm, panel->irq) ||
            !gpio(p, panel->reset, ART_PULL_NONE, ART_PIN_LOW)) return false;
        wait(p, RESET_OFF_US);
        return true;
    case LINES: return quiet(p, side);
    default: return mdr_supply_off(p->supply, MDR_TOUCH1_BLOCK + side);
    }
}

static bool configure_engine(const struct MdrTouchPower *p, unsigned side)
{
    struct geni_spi *spi = p->sides[side].spi;
    const uint32_t hz = panel_of(side)->spi_hz;
    struct ArtQupRate rate;
    spi->use_dma = spi->allow_fifo_disabled = 0;
    spi->poll_only = 1;
    // This also rejects an engine without SPI firmware.
    int status = geni_spi_init(spi);
    // The firmware disabled the FIFO, and nothing but its flags was read yet.
    if (status == GENI_ERR_NOTSUP && mdr_touch_dma_use(p->dma, side, spi)) status = geni_spi_init(spi);
    return !status && !geni_spi_setup(spi, 0, 0) &&
           art_qup_rate(&p->supply->qup, ART_QUP4_SE0 + side, hz, SOURCE_HZ, spi->oversampling, &rate) &&
           !geni_spi_set_clock(spi, hz, rate.source_hz, rate.level);
}

static bool start(struct MdrTouchPower *p, unsigned side, const struct MdrTouchCapture *capture)
{
    const struct MdrScreen *panel = panel_of(side);
    unsigned *held = &p->sides[side].held;
    // The firmware may have left the controller running.
    if (!undo(p, side, RESET) || !undo(p, side, LINES)) return false;
    *held |= SUPPLY;
    // Leave reset with the bus idle and the chip deselected.
    if (!mdr_supply_on(p->supply, MDR_TOUCH1_BLOCK + side) || !configure_engine(p, side)) return false;
    *held |= LINES;
    for (unsigned i = 0; i < SPI_LINES; ++i) {
        const struct ArtPin line = {1, i ? 6 : wires[side].receive_milliamps, ART_PULL_DOWN,
                                       ART_PIN_INPUT};
        if (!art_pin_set(&p->supply->tlmm, wires[side].lines[i], &line)) return false;
    }
    // The vendor driver boots the main controller with its scan sync input high
    // and pulses it only in a mode that is not used here.
    if (!gpio(p, panel->irq, wires[side].irq, ART_PIN_INPUT) ||
        (side == MAIN && !gpio(p, gpios[SYNC], ART_PULL_UP, ART_PIN_HIGH))) return false;
    *held |= RESET;
    if (!art_pin_write(&p->supply->tlmm, panel->reset, true)) return false;
    wait(p, BOOT_US);

    if (!mdr_goodix_identify(p->sides[side].spi, MDR_MAIN_SCREEN + side, &p->sides[side].mailbox,
                             &p->sides[side].sensor) ||
        p->sides[side].mailbox != capture->mailbox || p->sides[side].sensor != capture->sensor) return false;
    // Arming discards older edges. A low line means that one of them was a report.
    bool high;
    if (!art_pin_arm(&p->supply->tlmm, panel->irq, true) ||
        !art_pin_read(&p->supply->tlmm, panel->irq, &high)) return false;
    p->sides[side].due = !high;
    return true;
}

// The index of a controller that the owner opened, or two.
static unsigned side_of(const struct MdrTouchPower *p, unsigned connector)
{
    const unsigned side = connector - MDR_MAIN_SCREEN;
    return p && p->supply && side <= REAR && p->sides[side].spi ? side : 2;
}

bool mdr_touch_power_on(struct MdrTouchPower *p, const struct MdrTouchProfile *profile)
{
    if (!mdr_touch_screen(profile)) return false;
    const unsigned side = side_of(p, profile->connector);
    if (side > REAR || p->sides[side].held || !mdr_supply_is_off(p->supply, MDR_TOUCH1_BLOCK + side)) return false;
    p->sides[side].mailbox = p->sides[side].sensor = 0;
    p->sides[side].ready = start(p, side, &profile->capture);
    if (!p->sides[side].ready) mdr_touch_power_off(p, profile->connector);
    return p->sides[side].ready;
}

bool mdr_touch_power_off(struct MdrTouchPower *p, unsigned connector)
{
    const unsigned side = side_of(p, connector);
    if (side > REAR) return false;
    p->sides[side].ready = false;
    for (unsigned stage = RESET; stage; stage >>= 1) {
        if (!(p->sides[side].held & stage)) continue;
        if (!undo(p, side, stage)) return false;
        p->sides[side].held &= ~stage;
    }
    return true;
}

bool mdr_touch_power_event(struct MdrTouchPower *p, unsigned connector, bool *event)
{
    const unsigned side = side_of(p, connector);
    if (side > REAR || !p->sides[side].ready || !event) return false;
    const unsigned irq = panel_of(side)->irq;
    bool pending;
    // Clear the latch before the controller is read. A report that arrives
    // meanwhile sets it again.
    if (!art_pin_pending(&p->supply->tlmm, irq, &pending) ||
        (pending && !art_pin_acknowledge(&p->supply->tlmm, irq))) return false;
    *event = pending || p->sides[side].due;
    p->sides[side].due = false;
    return true;
}
