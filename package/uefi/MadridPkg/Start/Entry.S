// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// The boot loader starts the image like a Linux kernel: x0 is the device tree, the MMU is off. Android starts it in the
// same way with the address of its record in x1, which the boot loader leaves at zero. The header of the image puts its
// own address into x27 and jumps to the volume, which leads here.

#include <AsmMacroLib.h>

ASM_FUNC(_ModuleEntryPoint)
  mov   x28, x0
  mov   x26, x1

  // DarwinBoot wants EL1. Behind the hypervisor of the phone that is where a kernel starts anyway.
  mrs   x0, CurrentEL
  cmp   x0, #0x8
  b.ne  1f
  mov   x0, #0x80000000             // HCR_EL2.RW: EL1 is 64-bit
  movk  x0, #0x0300, lsl #32        // APK and API: and may sign pointers
  msr   hcr_el2, x0
  mov   x0, #0x3                    // EL1 may use the timers
  msr   cnthctl_el2, x0
  msr   cntvoff_el2, xzr
  mov   x0, #0x33ff                 // no traps for floating point
  msr   cptr_el2, x0
  msr   hstr_el2, xzr
  msr   vttbr_el2, xzr
  mrs   x0, midr_el1
  msr   vpidr_el2, x0
  mrs   x0, mpidr_el1
  msr   vmpidr_el2, x0
  mrs   x0, S3_4_C12_C9_5           // ICC_SRE_EL2: EL1 may use the registers of the GICv3
  orr   x0, x0, #0x1
  orr   x0, x0, #0x8
  msr   S3_4_C12_C9_5, x0
  isb
  msr   S3_4_C12_C11_0, xzr         // ICH_HCR_EL2
  mov   x0, #0x0800                 // SCTLR_EL1 with the bits that are always one
  movk  x0, #0x30d0, lsl #16
  msr   sctlr_el1, x0
  mov   x0, #0x3c5                  // EL1h, interrupts masked
  msr   spsr_el2, x0
  adr   x0, 1f
  msr   elr_el2, x0
  eret

1:msr   tpidr_el0, xzr              // the HOB list
  bl    ArmEnableVFP

  // Until memory is known, the space between the header and the volume is the stack.
  MOV32 (w0, FixedPcdGet32 (PcdFvBaseAddress))
  add   x0, x0, x27
  mov   sp, x0
  mov   x29, xzr
  mov   x0, x27
  bl    ASM_PFX(StartRelocate)
  mov   x0, x28
  mov   x1, x27
  mov   x2, x26
  bl    ASM_PFX(StartPrepare)
  mov   sp, x0
  mov   x29, xzr
  bl    ASM_PFX(StartMain)
2:wfi
  b     2b
