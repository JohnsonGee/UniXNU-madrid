// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Jump thunks into the stock IOMobileGraphicsFamily and IOSurface of iOS 27.0.1 (24A446, V57AP). Each target is
// vm_kernel_slide plus the unslid address. tools/framebuffer_target.py compares them with the fileset.
.macro PANEL_THUNK name, address
.p2align 2
.globl \name
\name:
    bti c
    adrp x16, _vm_kernel_slide@PAGE
    ldr x16, [x16, _vm_kernel_slide@PAGEOFF]
    movz x17, #((\address) & 0xffff)
    movk x17, #((\address >> 16) & 0xffff), lsl #16
    movk x17, #((\address >> 32) & 0xffff), lsl #32
    movk x17, #((\address >> 48) & 0xffff), lsl #48
    add x16, x16, x17
    br x16
.endm

#define METHOD(slot, number, address, ...) PANEL_THUNK _MdrPanel##slot, address
#define MISSING(slot, number, ...)
#define FUNCTION(name, address, ...) PANEL_THUNK _MdrPanel##name, address

.text
#include "IOMobileFramebufferLegacy.inc"
