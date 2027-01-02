// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

#include "remote/AdspService.h"

enum {
    WAITING,   // off, to be started
    RUNNING,
    STOPPING,  // maybe still on
    DONE       // off for good
};
enum {
    POLL_MS = 10, BUSY_POLL_MS = 2, RETRY_MS = 1000,
    FAILURES = 3,       // in a row
    STABLE_MS = 60000,  // a run that ends such a row
    RECORDS = 256,      // that are handled in one go
    // That the public device trees of other Qualcomm phones lend to the channels
    BUFFERS = 10, SOUND_BUFFERS = 20,
    FILE_BUFFERS = 16,  // instead of 64, because no more than two answers are on their way
    PAGE = 0x4000,      // of the kernel
    SMALL_PAGE = 0x1000
};

static bool overlap(uint64_t a, uint64_t a_bytes, uint64_t b, uint64_t b_bytes)
{
    return a < b + b_bytes && b < a + a_bytes;
}

// A place that exists, does not wrap around and touches nothing that all processors or
// the other drivers use.
static bool apart(uint64_t start, uint64_t bytes, uint32_t unit)
{
    if (!start || !bytes || start % unit || bytes % unit || start + bytes < start) return false;
    for (unsigned i = 0; i < MDR_WINDOWS; ++i) {
        const struct MdrWindow *const w = mdr_power_window(i);
        if (overlap(start, bytes, w->address, w->bytes)) return false;
    }
    return true;
}

static bool complete(const struct ArtImage *image, const struct MdrAdspPart *p)
{
    struct ArtSegment segment;
    for (uint32_t i = 0; image->split && i < image->segments; ++i) {
        if (!art_image_segment(image, i, &segment) || !segment.bytes) continue;
        if (!p->segments || i >= p->count || !p->segments[i].data || p->segments[i].bytes != segment.bytes)
            return false;
    }
    return true;
}

static bool fits(struct ArtImage *image, const struct MdrAdspPart *p)
{
    return apart(p->memory, p->memory_bytes, SMALL_PAGE) && apart(p->pages, p->page_bytes, PAGE) && p->metadata &&
           art_image_open(image, p->image.data, p->image.bytes, p->memory, p->memory_bytes) &&
           image->metadata <= p->page_bytes && complete(image, p);
}

static bool separate(const struct MdrAdspPart parts[ART_ADSP_PARTS])
{
    const struct MdrAdspPart *const a = &parts[ART_ADSP_DTB], *const b = &parts[ART_ADSP_CODE];
    return !overlap(a->memory, a->memory_bytes, b->memory, b->memory_bytes) &&
           !overlap(a->pages, a->page_bytes, b->pages, b->page_bytes) &&
           !overlap(a->memory, a->memory_bytes, a->pages, a->page_bytes) &&
           !overlap(a->memory, a->memory_bytes, b->pages, b->page_bytes) &&
           !overlap(b->memory, b->memory_bytes, a->pages, a->page_bytes) &&
           !overlap(b->memory, b->memory_bytes, b->pages, b->page_bytes);
}

static bool valid(const struct MdrAdspUser *users, uint32_t count)
{
    if (count > MDR_ADSP_USERS || (count && !users)) return false;
    for (uint32_t i = 0; i < count; ++i) {
        const struct MdrAdspUser *const u = &users[i];
        if (!u->service || !u->port || u->port == ART_QRTR_CONTROL || !u->connected || !u->receive) return false;
        for (uint32_t j = 0; j < i; ++j) if (users[j].port == u->port) return false;
    }
    return true;
}

bool mdr_adsp_open(struct MdrAdspService *s, const struct MdrAdspOwner *o)
{
    if (!s || s->owner.scm || !o || !o->scm || !o->run || !o->load || !o->now_ms || !valid(o->users, o->count) ||
        !separate(o->parts)) return false;
    for (unsigned i = 0; i < ART_ADSP_PARTS; ++i) if (!fits(&s->images[i], &o->parts[i])) return false;
    for (unsigned i = 0; i < MDR_ADSP_USERS; ++i) s->users[i].session = 0;
    s->starts = s->failures = s->strays = 0;
    s->reason[0] = 0;
    s->attached = s->lit = s->closing = false;
    s->state = WAITING;
    s->owner = *o;
    return true;
}

// Supplies

struct vote { bool on, done, off; };

static void vote(void *context, struct MdrPower *power)
{
    struct vote *const v = context;
    struct MdrSupply *const supply = &power->supply;
    if (!v->on) v->done = mdr_supply_off(supply, MDR_ADSP_BLOCK);
    else if (mdr_supply_is_on(supply, MDR_ADSP_BLOCK)) v->done = true;
    else {
        // What is left of an earlier vote goes first, and nothing of a failed one stays.
        v->done = mdr_supply_off(supply, MDR_ADSP_BLOCK) && mdr_supply_on(supply, MDR_ADSP_BLOCK);
        if (!v->done) (void)mdr_supply_off(supply, MDR_ADSP_BLOCK);
    }
    v->off = mdr_supply_is_off(supply, MDR_ADSP_BLOCK);
}

static bool power(void *context, bool on)
{
    struct MdrAdspService *const s = context;
    struct vote v = {on, false, false};
    if (!s->owner.run(vote, &v)) return false;
    s->lit = !v.off;
    return v.done;
}

static bool load(void *context, uint32_t part, uint32_t index, const struct ArtSegment *segment)
{
    const struct MdrAdspService *const s = context;
    const struct MdrAdspPart *const p = &s->owner.parts[part];
    const uint8_t *from = NULL;
    if (segment->bytes) from = s->images[part].split ? p->segments[index].data : p->image.data;
    return s->owner.load(s->owner.context, p->memory + segment->to, from ? from + segment->from : NULL, segment->bytes,
                         segment->total);
}

// Services

static void leave(struct MdrAdspService *s, uint32_t user)
{
    if (!s->users[user].session) return;
    s->users[user].session = 0;
    const struct MdrAdspUser *const u = &s->owner.users[user];
    u->connected(u->context, 0);
}

// Connect everybody whose service is there.
static void join(struct MdrAdspService *s)
{
    for (uint32_t i = 0; i < s->owner.count; ++i) {
        const struct MdrAdspUser *const u = &s->owner.users[i];
        const struct ArtQrtrService *const found = art_qrtr_find(&s->qrtr, u->service, u->instance);
        if (s->users[i].session || !found) continue;
        if (!++s->sessions) ++s->sessions;
        s->users[i].session = s->sessions;
        s->users[i].node = found->node;
        s->users[i].port = found->port;
        u->connected(u->context, s->sessions);
    }
}

// Only the service that a user is connected with may answer.
static void deliver(struct MdrAdspService *s, const struct ArtQrtrItem *item)
{
    for (uint32_t i = 0; i < s->owner.count; ++i) {
        const struct MdrAdspUser *const u = &s->owner.users[i];
        if (u->port != item->to || !s->users[i].session || s->users[i].node != item->node ||
            s->users[i].port != item->port) continue;
        u->receive(u->context, s->users[i].session, item->data, item->bytes);
        return;
    }
    ++s->strays;
}

static void report(struct MdrAdspService *s)
{
    struct ArtQrtrItem item;
    for (;;) {
        const enum ArtQrtrEvent event = art_qrtr_next(&s->qrtr, &item);
        if (event == ART_QRTR_NOTHING) return;
        if (event == ART_QRTR_MESSAGE) {
            deliver(s, &item);
            (void)art_qrtr_done(&s->qrtr);
        } else if (event == ART_QRTR_LOST)
            for (uint32_t i = 0; i < s->owner.count; ++i)
                if (s->users[i].node == item.node && s->users[i].port == item.port) leave(s, i);
        if (event == ART_QRTR_LOST || event == ART_QRTR_FOUND) join(s);
    }
}

// Number of the channel for files, or zero without any
static uint32_t file_channel(const struct MdrAdspService *s)
{
    return !s->owner.file_count ? 0 : s->owner.audio ? 2 : 1;
}

// An event belongs to one channel, and the end of the link to all.
static bool follow(struct MdrAdspService *s)
{
    struct MdrAudioService *const audio = s->owner.audio;
    const uint32_t files = file_channel(s);
    const uint64_t now = s->owner.now_ms(s->owner.context);
    for (uint32_t i = 0; i < RECORDS; ++i) {
        uint32_t channel = 0, bytes = 0;
        report(s);
        if (audio && !mdr_audio_run(audio, now)) return false;
        if (files) art_files_run(&s->files, now);
        const enum ArtGlinkEvent event = art_glink_next(&s->link, &channel, &bytes);
        const bool all = event == ART_GLINK_NOTHING || event == ART_GLINK_FAILED;
        if ((all || channel == 0) && !art_qrtr_feed(&s->qrtr, event, bytes)) return false;
        if (audio && (all || channel == 1) && !mdr_audio_feed(audio, event, bytes)) return false;
        if (files && (all || channel == files) && !art_files_feed(&s->files, event, bytes)) return false;
        if (event == ART_GLINK_FAILED) return false;
        if (event == ART_GLINK_NOTHING) break;
    }
    report(s);
    if (files) art_files_run(&s->files, now);
    return !audio || mdr_audio_run(audio, now);
}

// Start and stop

// The items in shared memory stay until the next boot and are found again.
static bool attach(struct MdrAdspService *s)
{
    const struct MdrAdspOwner *const o = &s->owner;
    const struct ArtAdspOwner owner = {s, power, load};
    if (!s->attached)
        s->attached = art_io_bind(&s->ipcc, &o->ipcc) && art_ipcc_open(&s->ipcc) &&
                      art_smem_open(&s->smem, &o->memory, o->memory_bytes, &o->locks) &&
                      art_adsp_open(&s->adsp, o->scm, &s->aoss, &s->smem, &s->ipcc, &owner);
    return s->attached && art_aoss_open(&s->aoss, &o->aoss, &s->ipcc);
}

static void offer(struct MdrAdspService *s, uint32_t channel, const char *name, uint32_t bytes, uint32_t buffers)
{
    s->channels[channel].name = name;
    s->channels[channel].bytes = bytes;
    s->channels[channel].buffers = buffers;
}

// Forget everything of the last run. Both rings are emptied, which is only right while
// the ADSP is off.
static bool listen(struct MdrAdspService *s)
{
    const struct MdrAdspOwner *const o = &s->owner;
    const uint32_t files = file_channel(s);
    const struct ArtSignal signal = {ART_CLIENT_ADSP, 0};
    const struct ArtQrtrMemory memory = {s->message, sizeof(s->message), s->services, MDR_ADSP_SERVICES, NULL, 0};
    offer(s, 0, "IPCRTR", ART_QRTR_RECEIVE, BUFFERS);
    if (o->audio) offer(s, 1, "adsp_apps", ART_GPR_RECEIVE, SOUND_BUFFERS);
    if (files) offer(s, files, "fastrpcglink-apps-dsp", ART_RPC_RECEIVE, FILE_BUFFERS);
    return art_glink_open(&s->link, &s->smem, &s->ipcc, ART_HOST_ADSP, signal, false, s->channels,
                             1 + (o->audio != NULL) + (files != 0)) &&
           art_qrtr_open(&s->qrtr, &s->link, 0, &memory) &&
           (!o->audio || mdr_audio_listen(o->audio, &s->link, 1)) &&
           (!files || art_files_open(&s->files, &s->link, files, ART_RPC_SENSORS, o->file_memory, o->files,
                                        o->file_count, o->folder));
}

// Everybody hears of the end before anything is turned off. Only the memory of the sound
// has to wait for that.
static bool halt(struct MdrAdspService *s)
{
    s->state = STOPPING;
    for (uint32_t i = 0; i < s->owner.count; ++i) leave(s, i);
    if (s->attached && !art_adsp_stop(&s->adsp)) {
        // A mailbox that did not answer has to be opened again.
        (void)art_aoss_open(&s->aoss, &s->owner.aoss, &s->ipcc);
        return false;
    }
    if (s->owner.audio) mdr_audio_off(s->owner.audio);
    // What a failed start has left
    return !s->lit || power(s, false);
}

static uint32_t stop(struct MdrAdspService *s)
{
    if (!halt(s)) return RETRY_MS;
    s->state = s->closing || s->failures == FAILURES ? DONE : WAITING;
    return s->state == WAITING ? POLL_MS : MDR_ADSP_IDLE;
}

static uint32_t fail(struct MdrAdspService *s)
{
    if (s->owner.now_ms(s->owner.context) - s->since >= STABLE_MS) s->failures = 0;
    ++s->failures;
    if (s->attached) (void)art_adsp_reason(&s->adsp, s->reason, sizeof(s->reason));
    return stop(s);
}

static uint32_t start(struct MdrAdspService *s)
{
    struct ArtAdspPart parts[ART_ADSP_PARTS];
    ++s->starts;
    s->since = s->owner.now_ms(s->owner.context);
    bool done = attach(s) && listen(s);
    for (unsigned i = 0; i < ART_ADSP_PARTS; ++i) {
        const struct MdrAdspPart *const p = &s->owner.parts[i];
        done = done && art_image_metadata(&s->images[i], p->metadata, p->page_bytes);
        parts[i] = (struct ArtAdspPart){&s->images[i], p->pages, p->memory};
    }
    if (!done || !art_adsp_start(&s->adsp, parts) || !art_glink_start(&s->link)) return fail(s);
    s->since = s->owner.now_ms(s->owner.context);
    s->state = RUNNING;
    return 0;
}

uint32_t mdr_adsp_run(struct MdrAdspService *s)
{
    if (!s || !s->owner.scm) return MDR_ADSP_IDLE;
    const uint32_t requests = s->files.requests;
    switch (s->state) {
    case WAITING: return start(s);
    case RUNNING:
        if (art_adsp_poll(&s->adsp) != ART_ADSP_RUNNING || !follow(s)) return fail(s);
        // One who reads a file asks again at once.
        if (s->owner.audio && mdr_audio_busy(s->owner.audio)) return BUSY_POLL_MS;
        return s->files.requests != requests ? BUSY_POLL_MS : POLL_MS;
    case STOPPING: return stop(s);
    default: return MDR_ADSP_IDLE;
    }
}

void mdr_adsp_watchdog(struct MdrAdspService *s)
{
    if (mdr_adsp_running(s)) art_adsp_watchdog(&s->adsp);
}

bool mdr_adsp_close(struct MdrAdspService *s)
{
    if (!s) return false;
    if (!s->owner.scm) return true;
    s->closing = true;
    if ((s->state == RUNNING || s->state == STOPPING) && !halt(s)) return false;
    s->owner.scm = NULL;
    return true;
}

bool mdr_adsp_running(const struct MdrAdspService *s)
{
    return s && s->owner.scm && s->state == RUNNING;
}

enum ArtSent mdr_adsp_send(struct MdrAdspService *s, uint32_t user, uint32_t session, const void *message,
                              uint32_t bytes)
{
    if (!mdr_adsp_running(s) || user >= s->owner.count || !session || s->users[user].session != session)
        return ART_SENT_NEVER;
    return art_qrtr_send(&s->qrtr, s->owner.users[user].port, s->users[user].node, s->users[user].port, message, bytes);
}
