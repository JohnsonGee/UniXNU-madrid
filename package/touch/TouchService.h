// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Turns both touch controllers on, hands their reports to a HID consumer and restarts a
// controller that fails. One thread of the owner makes every call, because the supply
// and the engines are not shared with anyone else.
#pragma once
#include "touch/TouchStream.h"
#include "power/PowerState.h"
#include "touch/TouchPower.h"

#ifdef __cplusplus
extern "C" {
#endif

enum { MDR_TOUCH_SIDES = 2 };      // main and rear
#define MDR_TOUCH_IDLE UINT32_MAX  // there is nothing left to do

// What is confirmed for the main and the rear controller of this board
const struct MdrTouchCapture *mdr_touch_captures(void);

// The functions of iokit/Digitizer.h for a consumer in the kernel
struct MdrTouchConsumer {
    void *context;
    // The controller runs and its interrupt latch is armed.
    bool (*open)(void *context, const struct MdrTouchProfile *profile, struct geni_spi *spi);
    enum MdrTouchResult (*report)(void *context, unsigned connector, uint64_t generation, uint64_t ticks);
    enum MdrTouchResult (*retry)(void *context, unsigned connector, uint64_t generation);
    // False is repeated with a later time. The controller stays on until this succeeds.
    bool (*close)(void *context, unsigned connector, uint64_t generation, uint64_t ticks);
};

// Everything must outlive the service.
struct MdrTouchServiceOwner {
    struct MdrPower *power;                 // open
    struct geni_spi *spi[MDR_TOUCH_SIDES];  // as in MdrTouchOwner
    const struct MdrTouchCapture *captures;
    // Both are used once an engine turns out to have no FIFO. The SMMU of the memory is
    // filled in here.
    const ArmSmmu4KIo *smmu;
    struct MdrTouchDmaOwner memory;
    struct MdrTouchConsumer consumer;
    uint64_t (*now)(void *context);  // later after every report
    void *context;
};

// Private. Start with zeroed storage and never move it.
struct MdrTouchService {
    struct MdrTouchServiceOwner owner;
    struct MdrTouchPower power;
    struct MdrTouchDma dma;
    uint64_t generation;
    unsigned route;
    struct {
        unsigned state, failures, reports;
        uint64_t generation;  // of the open consumer, or 0
    } sides[MDR_TOUCH_SIDES];
};

// No register is accessed. False if no controller is confirmed.
bool mdr_touch_service_open(struct MdrTouchService *service, const struct MdrTouchServiceOwner *owner);

// Do what is due and return the milliseconds until the next call. Starting a controller
// takes a quarter of a second. One that keeps failing is turned off for good.
uint32_t mdr_touch_service_run(struct MdrTouchService *service);

// Turn both controllers off. Repeat after false. Then the service may be opened again.
bool mdr_touch_service_close(struct MdrTouchService *service);

// Reports reach the consumer.
bool mdr_touch_service_running(const struct MdrTouchService *service, unsigned connector);

#ifdef __cplusplus
}
#endif
