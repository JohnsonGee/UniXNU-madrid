// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Stands in for the boot loader, or Android, and the secure firmware of the phone. It starts the image at EL1. After that it answers
// the calls with which Linux reads and writes a register of the phone and turns a stage for debugging off, and the one
// for a restart, and refuses all others. tests/phone_board.py defines the addresses and how the calls behave.

  .text
  .global _start
_start:
  adr   x0, vectors
  msr   vbar_el3, x0
  movz  x0, #0x0431                 // SCR_EL3: the world below is not secure and 64-bit, and may use
  movk  x0, #0x0003, lsl #16        // signed pointers,
  msr   scr_el3, x0
  msr   cptr_el3, xzr               // and floating point
  mov   x0, #0xf                    // ICC_SRE_EL3: and the registers of the GICv3
  msr   S3_6_C12_C12_5, x0
  isb
  mov   x0, #0x08000000             // GICD_CTLR.DS: one world for interrupts, as without EL3
  mov   w1, #0x40
  str   w1, [x0]
  mov   x0, #0x0800                 // SCTLR_EL1 with the bits that are always one
  movk  x0, #0x30d0, lsl #16
  msr   sctlr_el1, x0
  mov   x0, #0x3c5                  // EL1h, interrupts masked
  msr   spsr_el3, x0
  ldr   x0, =IMAGE
  msr   elr_el3, x0
  ldr   x0, =TREE
  ldr   x1, =RECORD
  eret

  .balign 2048
vectors:
  .rept 8
  b     .
  .balign 128
  .endr
  mrs   x9, esr_el3
  lsr   x9, x9, #26
  cmp   x9, #0x17                   // anything but a call from EL1 stops here
  b.ne  .
  // The call may only change x0 to x17, and the real one does not promise to keep them.
  movz  x9, #0xc200, lsl #16        // 0xc2000501: read, 0xc2000502: write
  movk  x9, #0x0501
  sub   x9, x0, x9
  cmp   x9, #1
  b.ls  1f
  cmp   x0, #1                      // the rest of an interrupted call
  b.eq  3f
  movz  x9, #0xc200, lsl #16        // the stage for debugging, off with 1 and 0
  movk  x9, #0x0109
  cmp   x0, x9
  b.eq  6f
  movz  x9, #0x8400, lsl #16        // PSCI SYSTEM_RESET
  movk  x9, #0x0009
  cmp   x0, x9
  b.ne  9f
  mov   x9, #0x090b0000             // QEMU restarts the machine with pin 1 of a PL061.
  mov   w10, #0x2
  str   w10, [x9, #0x400]
  str   w10, [x9, #0x8]
  b     .
1:
  cmp   x6, #0
  b.ne  9f
#ifdef INTERRUPTED
  msr   tpidr_el3, x9
  mov   x0, #1
  mov   x6, #INTERRUPTED
  b     8f
#endif
  b     4f
3:
#ifdef INTERRUPTED
  cmp   x6, #INTERRUPTED
  b.ne  9f
  mrs   x9, tpidr_el3
#else
  b     9f
#endif
4:
  add   x10, x9, #1                 // as many arguments as the call has
  cmp   x1, x10
  b.ne  9f
  ldr   x10, =MARK
  cmp   x2, x10
  b.ne  9f
  cbz   x9, 5f
#ifdef REFUSE_WRITE
  b     9f
#endif
#ifndef IGNORE_WRITE
  str   w3, [x10]
#endif
  mov   x0, #0
  b     7f
5:
#ifdef REFUSE_READ
  b     9f
#endif
  mov   x0, #0
  ldr   w1, [x10]
  mov   x6, xzr
  b     8f
6:
#ifndef REFUSE_DEBUG
  cmp   x1, #2
  ccmp  x2, #1, #0, eq
  ccmp  x3, #0, #0, eq
  ccmp  x6, #0, #0, eq
  b.ne  9f
  ldr   x10, =MARK
  ldr   w9, [x10]                   // The test wants to see that it came before the mark was cleared.
  str   w9, [x10, #4]
  mov   x0, #0
  b     7f
#endif
9:
  mov   x0, #-4                     // not allowed
7:
  mov   x1, #0x5a5a                 // nothing that the caller may use
  mov   x6, xzr
8:
  mov   x2, #0x5a5a
  mov   x3, #0x5a5a
  mov   x4, #0x5a5a
  mov   x5, #0x5a5a
  mov   x7, #0x5a5a
  eret
