// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

#include <stddef.h>
#include "remote/AudioService.h"

// From the official package, see docs/audio-hardware.md. The speaker would be the same as the
// earpiece with three channels in the slots 0x7.
void mdr_audio_endpoints(struct ArtEndpoint endpoints[MDR_AUDIO_ROUTES])
{
    static const struct ArtEndpoint known[MDR_AUDIO_ROUTES] = {
        [MDR_AUDIO_EARPIECE] = {.kind = ART_ENDPOINT_SLOTS, .index = 4, .lines = 0x2, .format = {48000, 32, 1},
                                .clock = 0x508, .hertz = 48000*4*32, .slots = 0x1, .count = 4, .width = 32, .delay = 1,
                                .shared = true},
        // The main microphone at the bottom and the one at the top
        [MDR_AUDIO_MICROPHONES] = {.kind = ART_ENDPOINT_CODEC, .group = 10, .index = 1, .lines = 0x6,
                                   .format = {48000, 24, 2}}
    };
    for (unsigned i = 0; i < MDR_AUDIO_ROUTES; ++i) endpoints[i] = known[i];
}

bool mdr_audio_open(struct MdrAudioService *s, const struct MdrAudioOwner *owner)
{
    if (!s || !owner || mdr_audio_busy(s)) return false;
    s->owner = *owner;
    return true;
}

bool mdr_audio_ready(const struct MdrAudioService *s)
{
    return s && s->audio.ready;
}

bool mdr_audio_busy(const struct MdrAudioService *s)
{
    for (unsigned i = 0; i < MDR_AUDIO_ROUTES; ++i) if (s->sounds[i].samples) return true;
    return false;
}

static bool known(enum MdrAudioRoute route)
{
    return (unsigned)route < MDR_AUDIO_ROUTES;
}

// The ADSP maps whole pages, so the memory has to have them.
static bool fits(const struct MdrSound *sound, uint32_t bytes)
{
    if (sound->frames > UINT16_MAX || sound->periods > ART_AUDIO_PERIODS) return false;
    const uint64_t sample = sound->format.bits == 16 ? 2 : 4;
    const uint64_t all = sound->frames*sound->periods*sample*sound->format.channels;
    return (all + ART_AUDIO_PAGE - 1) / ART_AUDIO_PAGE*ART_AUDIO_PAGE <= bytes;
}

bool mdr_audio_start(struct MdrAudioService *s, enum MdrAudioRoute route, const struct MdrSound *sound)
{
    if (!s || !known(route) || !sound || !sound->samples || !sound->ended || s->sounds[route].samples ||
        !fits(sound, s->owner.memory[route].bytes)) return false;
    s->plans[route] = (struct ArtStream){route == MDR_AUDIO_MICROPHONES, sound->format, s->owner.endpoints[route],
                                            s->owner.memory[route].samples, s->owner.memory[route].address,
                                            sound->frames, sound->periods};
    if (!art_audio_start(&s->audio, route, &s->plans[route])) return false;
    s->sounds[route] = *sound;
    return true;
}

void mdr_audio_stop(struct MdrAudioService *s, enum MdrAudioRoute route)
{
    if (s && known(route)) art_audio_stop(&s->audio, route);
}

bool mdr_audio_listen(struct MdrAudioService *s, struct ArtGlink *link, uint32_t channel)
{
    return art_audio_open(&s->audio, link, channel, s->message, sizeof(s->message));
}

bool mdr_audio_feed(struct MdrAudioService *s, enum ArtGlinkEvent event, uint32_t bytes)
{
    return art_audio_feed(&s->audio, event, bytes);
}

static void move(struct MdrAudioService *s, const struct ArtAudioItem *item)
{
    const struct MdrSound *const sound = &s->sounds[item->stream];
    const uint32_t frames = item->frames ? sound->samples(sound->context, item->samples, item->frames) : 0;
    (void)art_audio_give(&s->audio, item->stream, frames);  // refused after a stop
}

// The next sound may start from within ended.
static void finish(struct MdrAudioService *s, const struct ArtAudioItem *item)
{
    const struct MdrSound sound = s->sounds[item->stream];
    s->sounds[item->stream].samples = NULL;
    sound.ended(sound.context, item->failed);
}

bool mdr_audio_run(struct MdrAudioService *s, uint64_t now)
{
    struct ArtAudioItem item;
    for (;;) {
        switch (art_audio_next(&s->audio, now, &item)) {
        case ART_AUDIO_PERIOD: move(s, &item); break;
        case ART_AUDIO_ENDED: finish(s, &item); break;
        case ART_AUDIO_BROKEN: return false;
        case ART_AUDIO_NOTHING: return true;
        default: break;
        }
    }
}

void mdr_audio_off(struct MdrAudioService *s)
{
    art_audio_off(&s->audio);
    (void)mdr_audio_run(s, 0);
}
