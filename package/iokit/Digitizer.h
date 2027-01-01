// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// The HID device behind a screen, a subclass of IOHIDDevice that hands the reports of
// touch/TouchStream.h to the event system. Its implementation is planned and not part of this
// repository yet, so iokit/Peripherals.cpp does not link.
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

// Read and publish one frame. ticks is its time in units of mach_absolute_time.
MdrTouchResult mdr_digitizer_irq(MdrDigitizer *digitizer, uint64_t generation, uint64_t ticks);
MdrTouchResult mdr_digitizer_retry(MdrDigitizer *digitizer, uint64_t generation);

// Release the contacts, then withdraw the device and clear the pointer. False changes nothing
// but what was already released, so repeat it.
bool mdr_digitizer_close(MdrDigitizer **digitizer, uint64_t generation, uint64_t ticks);
