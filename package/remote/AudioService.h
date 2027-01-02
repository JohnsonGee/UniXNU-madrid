// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Plays and records through the ADSP that remote/AdspService.h keeps running. This only
// moves samples to and from the interfaces of the chip. Amplifiers, their protection and
// the switch between speaker and earpiece are not turned on here.
//
// The thread that calls mdr_adsp_run makes all calls and gets all calls back. A function
// that is called back may use everything in the second part.
#pragma once
#include "ArtAudio/Audio.h"

#ifdef __cplusplus
extern "C" {
#endif

enum MdrAudioRoute { MDR_AUDIO_SPEAKER, MDR_AUDIO_EARPIECE, MDR_AUDIO_MICROPHONES, MDR_AUDIO_ROUTES };

struct MdrAudioOwner {
    // Where each route leaves the chip, as mdr_audio_endpoints gives it. While kind is zero,
    // the route cannot be used.
    struct ArtEndpoint endpoints[MDR_AUDIO_ROUTES];
    // Memory for the samples of each route as in struct ArtStream
    struct { void *samples; uint64_t address; uint32_t bytes; } memory[MDR_AUDIO_ROUTES];
};

struct MdrSound {
    struct ArtFormat format;    // of the samples in memory, whatever the interface has
    uint32_t frames, periods;   // 2 to ART_AUDIO_PERIODS, each up to a second and 65535 frames
    void *context;
    // Fill one period and return how many frames are in it, the rest is silence. Or use what
    // was recorded, and the result does not matter. The samples are only valid until return.
    uint32_t (*samples)(void *context, void *samples, uint32_t frames);
    // Called once. Its memory is free, and nothing else is called for this sound. failed is
    // false if it ended because of mdr_audio_stop.
    void (*ended)(void *context, bool failed);
};

// Start with zeroed storage and never move it. Everything is private.
struct MdrAudioService {
    struct MdrAudioOwner owner;
    struct ArtAudio audio;
    struct ArtStream plans[MDR_AUDIO_ROUTES];
    struct MdrSound sounds[MDR_AUDIO_ROUTES];
    uint32_t message[ART_GPR_RECEIVE / 4];
};

// The interfaces of this phone, without the one of the speaker: nothing in its chain protects
// it yet, and loud samples could damage it. A turned on amplifier plays the earpiece on the
// speaker at the top, so it has to be in its mode for the earpiece (docs/audio-hardware.md).
void mdr_audio_endpoints(struct ArtEndpoint endpoints[MDR_AUDIO_ROUTES]);

// Before mdr_adsp_open, and again only after mdr_adsp_close
bool mdr_audio_open(struct MdrAudioService *service, const struct MdrAudioOwner *owner);

// The ADSP can play and record. This ends with each crash and comes back after it.
bool mdr_audio_ready(const struct MdrAudioService *service);

// Start to play or record. False if the ADSP is not ready, the route is not known or in use,
// or its memory is too small. After true, ended is called in any case.
bool mdr_audio_start(struct MdrAudioService *service, enum MdrAudioRoute route, const struct MdrSound *sound);

// samples is not called again, not even if this is called from it. ended follows later.
void mdr_audio_stop(struct MdrAudioService *service, enum MdrAudioRoute route);

// The rest is for remote/AdspService.c. After run has returned false, the ADSP has to be
// turned off, and off is called when that is done.
bool mdr_audio_listen(struct MdrAudioService *service, struct ArtGlink *link, uint32_t channel);
bool mdr_audio_feed(struct MdrAudioService *service, enum ArtGlinkEvent event, uint32_t bytes);
bool mdr_audio_run(struct MdrAudioService *service, uint64_t now_ms);
void mdr_audio_off(struct MdrAudioService *service);
bool mdr_audio_busy(const struct MdrAudioService *service);

#ifdef __cplusplus
}
#endif
