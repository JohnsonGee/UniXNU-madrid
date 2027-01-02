// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Starts the processor for audio and sensors (ADSP), connects programs of the kernel
// with its services and starts it again after a crash. One thread of the owner makes
// every call, and a start or a stop can take more than five seconds. Nothing in the
// kernel uses this yet.
#pragma once
#include "ArtRemote/Adsp.h"
#include "ArtRemote/Files.h"
#include "ArtRemote/Qrtr.h"
#include "power/PowerState.h"
#include "remote/AudioService.h"

#ifdef __cplusplus
extern "C" {
#endif

enum {
    MDR_ADSP_SERVICES = 64,  // that are remembered
    MDR_ADSP_USERS = 8,
    MDR_ADSP_REASON = 128
};
#define MDR_ADSP_IDLE UINT32_MAX  // there is nothing left to do

struct MdrFile {
    const void *data;
    uint64_t bytes;
};

// One part of the firmware and the memory that nothing else uses.
struct MdrAdspPart {
    struct MdrFile image;            // .mdt, or .mbn with everything in it
    const struct MdrFile *segments;  // the files next to an .mdt, from .b00 on
    uint32_t count;                  // of them. Those that are not loaded may be empty.
    uint64_t memory, memory_bytes;   // what the device tree reserves for the part
    // Contiguous memory for the headers and hashes in pages of 16 KiB. metadata is its
    // only mapping and not cacheable. The secure world locks it during a start.
    uint64_t pages, page_bytes;
    void *metadata;
};

// A program of the kernel that uses one service of the ADSP. Both functions are called
// from mdr_adsp_run and mdr_adsp_close only and may send.
struct MdrAdspUser {
    uint32_t service, instance;  // instance zero stands for any
    uint32_t port;               // of ours, another one for each user
    void *context;
    // Each time the service appears a new session begins. Zero ends it: what was asked
    // before is never answered, and the service knows nothing of it after a restart.
    void (*connected)(void *context, uint32_t session);
    void (*receive)(void *context, uint32_t session, const void *message, uint32_t bytes);
};

// All memory and everything that is pointed to stays in place until mdr_adsp_close has
// returned true.
struct MdrAdspOwner {
    struct ArtIo memory, locks, ipcc, aoss;  // windows of power/PowerState.h
    uint32_t memory_bytes;
    struct ArtScm *scm;  // open, one for the whole kernel
    struct MdrAdspPart parts[ART_ADSP_PARTS];
    const struct MdrAdspUser *users;
    uint32_t count;
    struct MdrAudioService *audio;  // open, or null without sound
    // What the program for the sensors can read, as remote/SensorFiles.h gives it, and the memory
    // for that (ArtRemote/Files.h). Without files it offers no sensor.
    const struct ArtFile *files;
    uint32_t file_count;
    struct ArtRpcMemory file_memory[ART_RPC_CALLS];
    // What it may change, in memory only (ArtRemote/Folder.h), or null. This stays as it is when the
    // ADSP starts again. Nobody else uses it while the service is open.
    struct ArtFolder *folder;
    // Call the function while nobody else uses the power state. False if there is none.
    bool (*run)(void (*function)(void *context, struct MdrPower *power), void *context);
    // Copy bytes to reserved memory and clear the rest up to total. The mapping for that
    // is not cacheable and is gone on return, because an access after the start of the
    // ADSP ends in a fault.
    bool (*load)(void *context, uint64_t address, const void *from, uint32_t bytes, uint32_t total);
    uint64_t (*now_ms)(void *context);
    void *context;
};

// Start with zeroed storage and never move it. The first lines are for a log.
struct MdrAdspService {
    uint32_t starts, failures;     // since it was opened, and in a row
    uint32_t strays;               // messages for nobody
    char reason[MDR_ADSP_REASON];  // the last text of a crashed ADSP, maybe of an earlier crash
    struct ArtFiles files;         // tells which files were opened or missing since the last start

    // Private
    struct MdrAdspOwner owner;
    struct ArtImage images[ART_ADSP_PARTS];
    struct ArtIo ipcc;
    struct ArtSmem smem;
    struct ArtAoss aoss;
    struct ArtAdsp adsp;
    struct ArtChannel channels[3];  // messages, then sound and files if the owner has them
    struct ArtGlink link;
    struct ArtQrtr qrtr;
    struct ArtQrtrService services[MDR_ADSP_SERVICES];
    struct { uint32_t session, node, port; } users[MDR_ADSP_USERS];
    uint32_t state, sessions;
    uint64_t since;
    bool attached, lit, closing;
    uint32_t message[ART_QRTR_RECEIVE / 4];
};

// Check the firmware and its memory. No register is accessed. False if a part does not
// fit, a file is missing or has another size, or two places overlap. Files for the sensors that
// make no sense show later: each start fails before anything is turned on.
bool mdr_adsp_open(struct MdrAdspService *service, const struct MdrAdspOwner *owner);

// Do what is due and return the milliseconds until the next call, which may come
// earlier. The first call starts the ADSP. One that keeps failing is turned off for good.
// The first call also takes the lock of the shared memory, as mdr_soccp_open does, so
// the two must not run at the same time.
uint32_t mdr_adsp_run(struct MdrAdspService *service);

// Pass on the watchdog interrupt. The next run turns the ADSP off and starts it again.
void mdr_adsp_watchdog(struct MdrAdspService *service);

// Turn the ADSP off for good. Until this returns true the secure world may keep all of
// its memory, and its supplies stay on. Repeat it then. After true everything is free
// and the service may be opened again.
bool mdr_adsp_close(struct MdrAdspService *service);

// The firmware runs. Its services may still be missing.
bool mdr_adsp_running(const struct MdrAdspService *service);

// Send for the user with this index. A message of an ended session is never sent. Try
// again after the next run if it is ART_SENT_LATER.
enum ArtSent mdr_adsp_send(struct MdrAdspService *service, uint32_t user, uint32_t session, const void *message,
                              uint32_t bytes);

#ifdef __cplusplus
}
#endif
