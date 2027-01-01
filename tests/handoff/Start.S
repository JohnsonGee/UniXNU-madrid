// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// DarwinBoot branches here at EL1, translation off, x0 = physical boot_args.
.section .text.start, "ax"
.global _start
_start:
    msr daifset, #15
    msr spsel, #1
    adrp x1, stack_top
    mov sp, x1
    bl handoff
1:  wfi
    b 1b
