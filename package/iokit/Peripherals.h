// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Shared access for drivers that are not part of iokit/Peripherals.cpp.
#pragma once
#include "power/PowerState.h"

#ifdef __cplusplus
extern "C" {
#endif

// Call the function on this thread while nobody else uses the power state. False while
// the peripherals have not started or the power state does not open. Do not call it with
// a lock that the function or a peripheral needs.
bool mdr_peripherals_run(void (*function)(void *context, struct MdrPower *power), void *context);

// Registers of a window. Each pause takes 10 us. False while the peripherals have not
// started.
bool mdr_peripherals_io(unsigned window, uint32_t polls, struct ArtIo *io);

#ifdef __cplusplus
}
#endif
