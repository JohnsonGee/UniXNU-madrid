// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// The last instructions of Android's kernel. They run from a page that is mapped at its own place, on the only
// processor that is left, and use no memory but that page, the list and the segments. x0 has the table of Jump.h.
#include "install/module/Jump.h"

    .section .rodata, "a"
    .balign 8
    .globl mdr_jump, mdr_jump_end

// Clean and invalidate, or only invalidate, every line of the segments.
    .macro each_line, operation
    ldr x20, [x0, #JUMP_COUNT]
    add x21, x0, #JUMP_SEGMENTS
1:  ldp x4, x5, [x21]
    add x5, x4, x5, lsl #12
2:  dc \operation, x4
    add x4, x4, x2
    cmp x4, x5
    b.lo 2b
    add x21, x21, #JUMP_SEGMENT
    subs x20, x20, #1
    b.ne 1b
    dsb sy
    .endm

mdr_jump:
    hint #34                          // bti c
    mrs x2, ctr_el0
    ubfx x2, x2, #16, #4
    mov x3, #4
    lsl x2, x3, x2                    // bytes in a line of the caches

    // What the caches still have of these places may not be written over the copies later.
    each_line civac

    ldr x3, [x0, #JUMP_CONTROL]
    msr sctlr_el1, x3
    isb
    tlbi vmalle1
    dsb nsh
    isb

    ldr x6, [x0, #JUMP_SOURCES]
    mov x7, #JUMP_LIST
    ldr x20, [x0, #JUMP_COUNT]
    add x21, x0, #JUMP_SEGMENTS
3:  ldp x4, x5, [x21]
4:  cbnz x7, 5f
    ldr x6, [x6]
    mov x7, #JUMP_LIST
5:  ldr x8, [x6], #8
    sub x7, x7, #1
    add x9, x8, #4096
6:  ldp x10, x11, [x8], #16
    ldp x12, x13, [x8], #16
    stp x10, x11, [x4], #16
    stp x12, x13, [x4], #16
    cmp x8, x9
    b.ne 6b
    subs x5, x5, #1
    b.ne 4b
    add x21, x21, #JUMP_SEGMENT
    subs x20, x20, #1
    b.ne 3b
    dsb sy

    // Lines that were read ahead before the MMU was off have the old contents.
    each_line ivac
    ic iallu
    dsb sy
    isb

    ldr x8, [x0, #JUMP_START]
    ldr x1, [x0, #JUMP_RECORD]
    ldr x0, [x0, #JUMP_TREE]
    mov x2, xzr
    mov x3, xzr
    br x8
mdr_jump_end:
