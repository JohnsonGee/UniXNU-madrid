// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

#include "charging/SoccpLink.h"

enum { ENODEV = 19, EAGAIN = 11, EINVAL = 22, EIO = 5 };
enum {
    HOST = 19, CLIENT = 12,  // number in shared memory and for interrupts
    HEADER = 8, DATA_HEADER = 16,
    BUFFERS = 5              // that Linux lends to a channel without a list in the device tree
};

static void copy(void *to, const void *from, uint32_t bytes)
{
    uint8_t *out = to;
    for (const uint8_t *in = from; bytes--;) *out++ = *in++;
}

static void forget(struct MdrSoccp *s)
{
    for (unsigned i = 0; i < MDR_SOCCP_LENT; ++i) {
        s->lent[i].number = s->lent[i].bytes = 0;
        s->lent[i].busy = false;
    }
    s->current = s->filled = 0;
    s->asked = false;
}

bool mdr_soccp_open(struct MdrSoccp *s, const struct MdrSoccpOwner *o)
{
    if (!s || !o || !o->opened || !o->receive || s->receive) return false;
    if (!art_io_bind(&s->ipcc, &o->ipcc) || !art_ipcc_open(&s->ipcc) ||
        !art_smem_open(&s->smem, &o->memory, o->memory_bytes, &o->locks)) return false;
    s->channel.name = "PMIC_RTR_SOCCP_APPS";
    s->channel.bytes = MDR_SOCCP_RECEIVE;
    s->channel.buffers = BUFFERS;
    const struct ArtSignal signal = {CLIENT, 0};
    if (!art_glink_open(&s->glink, &s->smem, &s->ipcc, HOST, signal, true, &s->channel, 1) ||
        !art_glink_start(&s->glink)) return false;
    forget(s);
    s->opened = o->opened;
    s->context = o->context;
    s->receive = o->receive;
    return true;
}

static void show(struct MdrSoccp *s)
{
    // The firmware has to confirm our number of the channel first.
    const bool up = !s->failed && s->channel.remote && !s->channel.unanswered;
    if (s->up == up) return;
    s->up = up;
    s->opened(s->context, up);
}

// The firmware lends one more buffer. Without a free place the buffer is not used.
static void lend(struct MdrSoccp *s, uint32_t number, uint32_t bytes)
{
    unsigned place = MDR_SOCCP_LENT;
    for (unsigned i = 0; i < MDR_SOCCP_LENT; ++i) {
        if (s->lent[i].bytes && s->lent[i].number == number) { place = i; break; }
        if (!s->lent[i].bytes && place == MDR_SOCCP_LENT) place = i;
    }
    if (place == MDR_SOCCP_LENT) return;
    s->lent[place].number = number;
    s->lent[place].bytes = bytes;
    s->lent[place].busy = false;
    s->asked = false;
}

static void used(struct MdrSoccp *s, uint32_t number, bool keep)
{
    for (unsigned i = 0; i < MDR_SOCCP_LENT; ++i)
        if (s->lent[i].bytes && s->lent[i].number == number) {
            s->lent[i].busy = false;
            if (!keep) s->lent[i].bytes = 0;
        }
}

// Take the first record. The bytes of a complete message are returned in message.
static bool take(struct MdrSoccp *s, uint32_t bytes, uint32_t *message)
{
    struct ArtPipe *const pipe = &s->glink.pipe;
    uint32_t head[4] = {0};
    if (!art_pipe_peek(pipe, 0, head, bytes < DATA_HEADER ? bytes : DATA_HEADER)) return false;
    const uint32_t command = head[0] & UINT16_MAX, word = head[1];
    uint32_t done = 0;
    *message = 0;
    if (command == ART_GLINK_BUFFERS) {
        for (uint32_t i = 0; i < word && HEADER * (i + 2) <= bytes; ++i) {
            uint32_t item[2];  // bytes and number
            if (!art_pipe_peek(pipe, HEADER * (i + 1), item, sizeof item)) return false;
            if (item[0]) lend(s, item[1], item[0]);
        }
    } else if (command == ART_GLINK_DONE || command == ART_GLINK_DONE_KEEP)
        used(s, word, command == ART_GLINK_DONE_KEEP);
    else if (command == ART_GLINK_GRANTED) {
        if (!word) s->asked = false;
    } else if (command == ART_GLINK_DATA || command == ART_GLINK_MORE) {
        const uint32_t size = head[2], left = head[3];
        if (bytes < DATA_HEADER || size > bytes - DATA_HEADER) return false;
        // The parts of one message follow each other. Any other order drops the message.
        if (command == ART_GLINK_DATA) {
            s->current = word;
            s->filled = 0;
        }
        const bool fits = word == s->current && s->filled <= sizeof s->in && size <= sizeof s->in - s->filled;
        if (fits && !art_pipe_peek(pipe, DATA_HEADER, (uint8_t *)s->in + s->filled, size)) return false;
        s->filled = fits ? s->filled + size : UINT32_MAX;
        if (!left) {
            done = word;
            *message = fits ? s->filled : 0;
            s->current = 0;
        }
    }
    return art_pipe_skip(pipe, bytes) && (!done || art_glink_return(&s->glink, 0, done));
}

bool mdr_soccp_run(struct MdrSoccp *s)
{
    if (!s || !s->receive) return false;
    while (!s->failed) {
        uint32_t channel, bytes, message = 0;
        const enum ArtGlinkEvent event = art_glink_next(&s->glink, &channel, &bytes);
        if (event == ART_GLINK_CLOSED) forget(s);
        s->failed = event == ART_GLINK_FAILED || (event == ART_GLINK_RECORD && !take(s, bytes, &message));
        show(s);
        // Its buffer was returned already, and the copy stays until the next round.
        if (message) s->receive(s->context, s->in, message);
        if (event == ART_GLINK_NOTHING) return true;
    }
    return false;
}

int mdr_soccp_send(struct MdrSoccp *s, const void *message, uint32_t bytes)
{
    if (!message || !bytes || bytes > MDR_SOCCP_SEND) return -EINVAL;
    if (!s || !s->up) return -ENODEV;
    unsigned best = MDR_SOCCP_LENT;
    for (unsigned i = 0; i < MDR_SOCCP_LENT; ++i)
        if (!s->lent[i].busy && s->lent[i].bytes >= bytes &&
            (best == MDR_SOCCP_LENT || s->lent[i].bytes < s->lent[best].bytes)) best = i;
    if (best == MDR_SOCCP_LENT) {
        if (!s->asked) s->asked = art_glink_request(&s->glink, 0, bytes);
        return -EAGAIN;
    }
    s->out[0] = bytes;  // in this part
    s->out[1] = 0;      // in later parts
    copy(s->out + 2, message, bytes);
    if (!art_pipe_send(&s->glink.pipe, ART_GLINK_DATA | 1 << 16, s->lent[best].number, s->out, HEADER + bytes))
        return art_pipe_writable(&s->glink.pipe) == ART_PIPE_DAMAGED ? -EIO : -EAGAIN;
    s->lent[best].busy = true;
    return 0;
}
