// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

#include "touch/TouchService.h"
#include "board/BoardData.inc"

enum {
    ABSENT,    // left out, or closed
    WAITING,   // off, to be started
    RUNNING,
    BLOCKED,   // the consumer has not taken the last report
    STOPPING,  // maybe still on
    GIVEN_UP   // off
};
enum { UNROUTED, WANTED, TRIED };  // the DMA route of both engines
enum {
    POLL_MS = 4, RETRY_MS = 1000,
    FAILURES = 5,   // starts and sessions in a row
    STABLE = 1000   // reports that end such a row
};

static const struct MdrTouchCapture captures[] = MDR_TOUCH_CAPTURES;
_Static_assert(sizeof(captures) / sizeof(*captures) == MDR_TOUCH_SIDES, "touch captures");

const struct MdrTouchCapture *mdr_touch_captures(void) { return captures; }

bool mdr_touch_service_open(struct MdrTouchService *s, const struct MdrTouchServiceOwner *o)
{
    if (!s || s->owner.power || !o || !o->power || !o->captures || !o->consumer.open || !o->consumer.report ||
        !o->consumer.retry || !o->consumer.close || !o->now) return false;
    struct MdrTouchOwner touch = {.supply = &o->power->supply, .dma = &s->dma};
    for (unsigned side = 0; side < MDR_TOUCH_SIDES; ++side)
        if (o->captures[side].mailbox && (!side || o->power->supply.spmi)) touch.spi[side] = o->spi[side];
    if (!mdr_touch_power_open(&s->power, &touch)) return false;
    for (unsigned side = 0; side < MDR_TOUCH_SIDES; ++side) {
        s->sides[side].state = touch.spi[side] ? WAITING : ABSENT;
        s->sides[side].failures = s->sides[side].reports = 0;
    }
    s->owner = *o;
    return true;
}

static bool off(const struct MdrTouchService *s, unsigned side)
{
    const unsigned state = s->sides[side].state;
    return state == ABSENT || state == WAITING || state == GIVEN_UP;
}

// The consumer releases its contacts first and needs the engine for nothing else.
static bool stop(struct MdrTouchService *s, unsigned side)
{
    const struct MdrTouchServiceOwner *o = &s->owner;
    uint64_t *generation = &s->sides[side].generation;
    s->sides[side].state = STOPPING;
    if (*generation) {
        if (!o->consumer.close(o->consumer.context, MDR_MAIN_SCREEN + side, *generation, o->now(o->context)))
            return false;
        *generation = 0;
    }
    if (!mdr_touch_power_off(&s->power, MDR_MAIN_SCREEN + side)) return false;
    s->sides[side].state = s->sides[side].failures < FAILURES ? WAITING : GIVEN_UP;
    return true;
}

static uint32_t halt(struct MdrTouchService *s, unsigned side)
{
    if (!stop(s, side)) return RETRY_MS;
    return s->sides[side].state == WAITING ? POLL_MS : MDR_TOUCH_IDLE;
}

static uint32_t fail(struct MdrTouchService *s, unsigned side)
{
    ++s->sides[side].failures;
    s->sides[side].reports = 0;
    return halt(s, side);
}

static uint32_t start(struct MdrTouchService *s, unsigned side)
{
    const struct MdrTouchServiceOwner *o = &s->owner;
    struct geni_spi *spi = o->spi[side];
    if (s->route == WANTED) {
        // The stream belongs to both engines, so none may run now. There is one attempt,
        // because the SMMU may keep using the memory after a failure.
        if (!off(s, !side)) return halt(s, !side) == RETRY_MS ? RETRY_MS : POLL_MS;
        struct MdrTouchDmaOwner memory = o->memory;
        memory.smmu = &o->power->smmu;
        if (o->smmu && mdr_power_smmu(o->power, o->smmu)) mdr_touch_dma_open(&s->dma, &memory);
        s->route = TRIED;
    }
    const struct MdrTouchProfile profile = {++s->generation, MDR_MAIN_SCREEN + side, o->captures[side]};
    spi->info.fifo_disabled = 0;
    if (!mdr_touch_power_on(&s->power, &profile)) {
        if (!spi->info.fifo_disabled || s->route != UNROUTED) return fail(s, side);
        // This is how the firmware set the engine up and no failure.
        s->route = WANTED;
        return halt(s, side);
    }
    if (!o->consumer.open(o->consumer.context, &profile, spi)) return fail(s, side);
    s->sides[side].generation = profile.generation;
    s->sides[side].state = RUNNING;
    return POLL_MS;
}

static uint32_t serve(struct MdrTouchService *s, unsigned side)
{
    const struct MdrTouchServiceOwner *o = &s->owner;
    const unsigned connector = MDR_MAIN_SCREEN + side;
    const uint64_t generation = s->sides[side].generation;
    enum MdrTouchResult result;
    if (s->sides[side].state == BLOCKED) {
        result = o->consumer.retry(o->consumer.context, connector, generation);
    } else {
        bool event;
        if (!mdr_touch_power_event(&s->power, connector, &event)) return fail(s, side);
        if (!event) return POLL_MS;
        result = o->consumer.report(o->consumer.context, connector, generation, o->now(o->context));
    }
    s->sides[side].state = result == MDR_TOUCH_BACKPRESSURE ? BLOCKED : RUNNING;
    if (result == MDR_TOUCH_BACKPRESSURE) return POLL_MS;
    // The latch is clear and the report lost, so only a new start brings the line back.
    if (result != MDR_TOUCH_HANDLED) return fail(s, side);
    if (++s->sides[side].reports >= STABLE) s->sides[side].failures = s->sides[side].reports = 0;
    return POLL_MS;
}

uint32_t mdr_touch_service_run(struct MdrTouchService *s)
{
    if (!s || !s->owner.power) return MDR_TOUCH_IDLE;
    uint32_t next = MDR_TOUCH_IDLE;
    for (unsigned side = 0; side < MDR_TOUCH_SIDES; ++side) {
        uint32_t due = MDR_TOUCH_IDLE;
        switch (s->sides[side].state) {
        case WAITING: due = start(s, side); break;
        case RUNNING:
        case BLOCKED: due = serve(s, side); break;
        case STOPPING: due = halt(s, side); break;
        default: break;
        }
        if (due < next) next = due;
    }
    return next;
}

bool mdr_touch_service_close(struct MdrTouchService *s)
{
    if (!s) return false;
    if (!s->owner.power) return true;
    bool done = true;
    for (unsigned side = 0; side < MDR_TOUCH_SIDES; ++side) {
        if (off(s, side) || stop(s, side)) s->sides[side].state = ABSENT;
        else done = false;
    }
    if (done) s->owner.power = NULL;
    return done;
}

bool mdr_touch_service_running(const struct MdrTouchService *s, unsigned connector)
{
    const unsigned side = connector - MDR_MAIN_SCREEN;
    return s && side < MDR_TOUCH_SIDES && (s->sides[side].state == RUNNING || s->sides[side].state == BLOCKED);
}
