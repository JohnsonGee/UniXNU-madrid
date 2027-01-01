// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

        .text
        .macro slot target, sp0=0
        .if \sp0
        msr     spsel, #0              // Reuse the caller's stack for EL1t.
        .endif
        b       \target
        .balign 128
        .endm

        .globl  b1_vectors
        .hidden b1_vectors
        .p2align 11
b1_vectors:
        slot    .Lfail, 1
        slot    .Lirq, 1               // Current EL, SP_EL0
        slot    .Lfail, 1
        slot    .Lfail, 1
        slot    .Lfail
        slot    .Lirq                  // Current EL, SP_EL1
        .rept 10
        slot    .Lfail
        .endr

.Lirq:
        // C preserves x19-x29. The guest is built with -mgeneral-regs-only.
        stp     x0, x1, [sp, #-160]!
        stp     x2, x3, [sp, #16]
        stp     x4, x5, [sp, #32]
        stp     x6, x7, [sp, #48]
        stp     x8, x9, [sp, #64]
        stp     x10, x11, [sp, #80]
        stp     x12, x13, [sp, #96]
        stp     x14, x15, [sp, #112]
        stp     x16, x17, [sp, #128]
        stp     x18, x30, [sp, #144]
        bl      b1_timer_irq
        mrs     x0, spsr_el1
        orr     x0, x0, #0x80          // One IRQ only: restore PSTATE with I set.
        msr     spsr_el1, x0
        ldp     x18, x30, [sp, #144]
        ldp     x16, x17, [sp, #128]
        ldp     x14, x15, [sp, #112]
        ldp     x12, x13, [sp, #96]
        ldp     x10, x11, [sp, #80]
        ldp     x8, x9, [sp, #64]
        ldp     x6, x7, [sp, #48]
        ldp     x4, x5, [sp, #32]
        ldp     x2, x3, [sp, #16]
        ldp     x0, x1, [sp], #160
        eret

.Lfail:
        adr     x0, .Lmessage
        bl      serial
1:      wfi
        b       1b
.Lmessage:
        .asciz  "B1: FAIL unexpected exception\n"
