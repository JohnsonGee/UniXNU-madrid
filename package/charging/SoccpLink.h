// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Messages to the firmware that owns the USB port and the buck charger. It runs on the
// SoCCP, which the boot firmware starts before any kernel. Nothing here starts, stops or
// wakes that processor. The vendor's driver sends without a vote for it as well.
#pragma once
#include <stddef.h>
#include "ArtRemote/Glink.h"

#ifdef __cplusplus
extern "C" {
#endif

enum { MDR_SOCCP_SEND = 512, MDR_SOCCP_RECEIVE = 1024, MDR_SOCCP_LENT = 16 };

struct MdrSoccpOwner {
    struct ArtIo memory, locks, ipcc;  // windows of power/PowerState.h
    uint32_t memory_bytes;
    // Both are called from mdr_soccp_run only and may send.
    void (*opened)(void *context, bool open);
    void (*receive)(void *context, const void *message, uint32_t bytes);
    void *context;
};

// Start with zeroed storage and do not move it. Everything is private. The owner
// serializes the calls, but other calls may come while one of its functions runs.
struct MdrSoccp {
    void (*opened)(void *context, bool open);
    void (*receive)(void *context, const void *message, uint32_t bytes);
    void *context;
    struct ArtIo ipcc;
    struct ArtSmem smem;
    struct ArtGlink glink;
    struct ArtChannel channel;
    struct { uint32_t number, bytes; bool busy; } lent[MDR_SOCCP_LENT];  // buffers of the firmware
    uint32_t current, filled;  // the message that arrives in parts
    bool asked, up, failed;
    uint32_t in[MDR_SOCCP_RECEIVE / 4], out[2 + MDR_SOCCP_SEND / 4];
};

// Connect to the running firmware. False if it has no shared memory. Call it once.
bool mdr_soccp_open(struct MdrSoccp *soccp, const struct MdrSoccpOwner *owner);

// Handle everything that has arrived. False once the connection has failed, which lasts
// until the next boot. Call it often while an answer is expected.
bool mdr_soccp_run(struct MdrSoccp *soccp);

// Zero or a negative Linux error. EAGAIN asks to repeat it after mdr_soccp_run,
// because the firmware has no free buffer yet.
int mdr_soccp_send(struct MdrSoccp *soccp, const void *message, uint32_t bytes);

#ifdef __cplusplus
}
#endif
