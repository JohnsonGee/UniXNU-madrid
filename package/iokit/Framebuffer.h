// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// The display that iOS opens: a subclass of IOMobileFramebufferLegacy in the stock IOMobileGraphicsFamily. It copies
// each picture to memory that something else brings to a screen. Only the virtual board uses it so far.
#pragma once
#include <IOKit/IOService.h>
#include <IOKit/IOMemoryDescriptor.h>

// Load the extension and register the class. Call it when extensions can be loaded. It may wait for a while.
bool mdr_framebuffer_register();

// Publish a display below the provider. The memory has height lines of stride bytes with pixels of four bytes, and
// stays with the display. NULL if it did not start.
IOService *mdr_framebuffer_open(IOService *provider, IOMemoryDescriptor *memory, uint32_t width, uint32_t height,
                                uint32_t stride);
