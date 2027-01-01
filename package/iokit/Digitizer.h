// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// One IOHIDDevice per screen. MdrDigitizer.cpp hands the reports of touch/TouchStream.h
// to the event system.
//
// The work loop of MdrPeripherals makes every call. The results are those of the stream.
#pragma once
#include "touch/TouchStream.h"

class IOService;
class MdrDigitizer;

// Register the class. IOHIDFamily is an extension, so this has to wait until it is loaded.
// Repeating it does nothing.
bool mdr_digitizer_register();

// Publish the device of profile->connector below the provider and open its stream. NULL after
// a failure. The engine must outlive the device.
MdrDigitizer *mdr_digitizer_open(IOService *provider, const MdrTouchProfile *profile, geni_spi *engine);

// Read and publish one frame. ticks is its time in units of mach_absolute_time. Both return
// MDR_TOUCH_REPROBE once IOKit has ended the device without mdr_digitizer_close.
MdrTouchResult mdr_digitizer_irq(MdrDigitizer *digitizer, uint64_t generation, uint64_t ticks);
MdrTouchResult mdr_digitizer_retry(MdrDigitizer *digitizer, uint64_t generation);

// Release the contacts, unless IOKit has ended the device already, then withdraw the device and
// clear the pointer. On failure repeat close with the same generation. No more input is accepted
// once shutdown has started.
bool mdr_digitizer_close(MdrDigitizer **digitizer, uint64_t generation, uint64_t ticks);
