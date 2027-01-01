// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// The supply on top of the real encoders and bandwidth votes. Everything below
// them reports to tests/test_supply.py, which decides what happens.
#include "power/Supply.c"

#ifdef _WIN32
#define EXPORT __declspec(dllexport)
void *memset(void *at, int value, size_t bytes)
{
    for (volatile uint8_t *p = at; bytes--; ++p) *p = (uint8_t)value;
    return at;
}
void *memcpy(void *to, const void *from, size_t bytes)
{
    volatile uint8_t *p = to;
    for (const uint8_t *q = from; bytes--; ++p, ++q) *p = *q;
    return to;
}
#else
#define EXPORT __attribute__((visibility("default")))
#endif

typedef int Event(const char *what, uint32_t a, uint32_t b, uint32_t c);
static Event *event;
static struct MdrSupply supply;
static struct ArtRsc rsc;
static struct ArtSpmi spmi;

enum ArtRscStatus art_rsc_vote(struct ArtRsc *r, const struct ArtCommand *commands, unsigned count)
{
    if (r != &rsc) return ART_RSC_ARGUMENT;
    for (unsigned i = 0; i < count; ++i) event("command", commands[i].address, commands[i].value, i);
    return (enum ArtRscStatus)event("vote", count, 0, 0);
}
bool art_qup_open(struct ArtQup *q, const struct ArtIo *io) { return art_io_bind(&q->io, io); }
bool art_qup_on(struct ArtQup *q, unsigned engine) { return q == &supply.qup && event("engine", engine, 1, 0); }
bool art_qup_off(struct ArtQup *q, unsigned engine) { return q == &supply.qup && event("engine", engine, 0, 0); }
bool art_tlmm_open(struct ArtTlmm *t, const struct ArtIo *io, const uint8_t *list, unsigned count)
{
    t->pins = list;
    t->count = count;
    return art_io_bind(&t->io, io);
}
bool art_pin_set(const struct ArtTlmm *t, unsigned pin, const struct ArtPin *c)
{
    return t == &supply.tlmm && event("pin", pin, GPIO(c->function, c->milliamps, c->pull, (uint32_t)c->drive), 0);
}
bool art_ufs_device_reset(const struct ArtTlmm *t, bool asserted)
{
    return t == &supply.tlmm && event("device", 0, asserted, 0);
}
bool art_pmic_pin_drive(struct ArtSpmi *s, const struct ArtPmicPin *pin, bool high)
{
    return s == &spmi && event("pmic", (uint32_t)pin->slave << 8 | pin->pin, high,
                               (uint32_t)pin->supply << 8 | pin->strength);
}
static const struct ArtClocks *opened;
bool art_clocks_open(struct ArtClocks *c, const struct ArtIo io[ART_BLOCKS])
{
    if (c != &supply.clocks || !io[ART_GCC].read32 || opened) return false;
    opened = c;
    return true;
}
bool art_clocks_start(struct ArtClocks *c, unsigned block) { return c == opened && event("start", block, 1, 0); }
bool art_domain_on(struct ArtClocks *c, unsigned id) { return c == opened && event("domain", id, 1, 0); }
bool art_domain_off(struct ArtClocks *c, unsigned id) { return c == opened && event("domain", id, 0, 0); }
bool art_domain_idle(const struct ArtClocks *c, unsigned id) { return c == opened && event("idle", id, 1, 0); }
bool art_clock_idle(const struct ArtClocks *c, unsigned id) { return c == opened && event("idle", id, 0, 0); }
bool art_clock_rate(struct ArtClocks *c, unsigned clock, uint32_t hz, unsigned at)
{
    return c == opened && event("rate", clock, hz, at);
}
bool art_clock_forget(struct ArtClocks *c, unsigned clock)
{
    return c == opened && event("forget", clock, 0, 0);
}
bool art_clock_on(struct ArtClocks *c, unsigned clock) { return c == opened && event("clock", clock, 1, 0); }
bool art_clock_off(struct ArtClocks *c, unsigned clock) { return c == opened && event("clock", clock, 0, 0); }
bool art_clock_from_phy(struct ArtClocks *c, unsigned clock, bool phy)
{
    return c == opened && event("phy", clock, phy, 0);
}
bool art_reset(struct ArtClocks *c, unsigned id, bool asserted)
{
    return c == opened && event("reset", id, asserted, 0);
}

static uint32_t none_read(void *c, uint32_t at) { (void)c; (void)at; return 0; }
static void none_write(void *c, uint32_t at, uint32_t value) { (void)c; (void)at; (void)value; }
static void none_pause(void *c) { (void)c; }
static void sleep_us(void *c, uint32_t us) { event("sleep", us, c != &supply, 0); }

enum { NO_RSC = 1, NO_SLEEP = 2, NO_GCC = 4, NO_TLMM = 8, NO_SPMI = 16, AGAIN = 32, NO_OWNER = 64 };
EXPORT bool test_open(Event *to, const uint8_t *db, size_t bytes, unsigned flags)
{
    static const struct MdrSupply closed;
    event = to;
    if (!(flags & AGAIN)) {
        supply = closed;
        opened = NULL;
    }
    const struct ArtIo io = {&rsc, none_read, none_write, none_pause, 1};
    static struct MdrSupplyOwner owner;
    static const struct MdrSupplyOwner nobody;
    owner = nobody;
    if (!(flags & NO_RSC)) owner.rsc = &rsc;
    if (!(flags & NO_SPMI)) owner.spmi = &spmi;
    if (!(flags & NO_GCC)) owner.clocks[ART_GCC] = io;
    if (!(flags & NO_TLMM)) owner.tlmm = io;
    if (!(flags & NO_SLEEP)) owner.sleep_us = sleep_us;
    owner.cmd_db = db;
    owner.cmd_db_bytes = bytes;
    owner.context = &supply;
    return mdr_supply_open(&supply, flags & NO_OWNER ? NULL : &owner);
}
EXPORT bool test_on(unsigned block) { return mdr_supply_on(&supply, block); }
EXPORT bool test_off(unsigned block) { return mdr_supply_off(&supply, block); }
EXPORT bool test_is_on(unsigned block) { return mdr_supply_is_on(&supply, block); }
EXPORT bool test_is_off(unsigned block) { return mdr_supply_is_off(&supply, block); }
EXPORT bool test_reset(unsigned block) { return mdr_supply_reset(&supply, block); }
EXPORT bool test_release(uint32_t mx, uint32_t cx) { return mdr_supply_release(&supply, mx, cx); }
EXPORT unsigned test_done(unsigned block) { return supply.done[block]; }
EXPORT bool test_null(void)
{
    return mdr_supply_open(NULL, NULL) || mdr_supply_on(NULL, 0) || mdr_supply_off(NULL, 0) ||
           mdr_supply_is_on(NULL, 0) || mdr_supply_is_off(NULL, 0) || mdr_supply_reset(NULL, 0) ||
           mdr_supply_release(NULL, 64, 64);
}

// The tables
EXPORT unsigned test_count(unsigned block) { return blocks[block].count; }
EXPORT unsigned test_parent(unsigned block) { return blocks[block].parent; }
EXPORT const struct Step *test_step(unsigned block, unsigned i) { return &blocks[block].steps[i]; }
EXPORT const char *test_rail(unsigned id) { return id < RAILS ? rails[id].name : NULL; }
EXPORT const char *test_level(unsigned id) { return id < LEVELS ? levels[id].name : NULL; }
EXPORT const struct ArtPmicPin *test_switch(unsigned id)
{
    return id < sizeof(switches) / sizeof(*switches) ? &switches[id] : NULL;
}
EXPORT unsigned test_pin(unsigned i) { return i < sizeof(pins) ? pins[i] : 255; }
EXPORT uint64_t test_path(unsigned id)
{
    return (uint64_t)supply.bandwidth.paths[id].average << 32 | supply.bandwidth.paths[id].peak;
}
