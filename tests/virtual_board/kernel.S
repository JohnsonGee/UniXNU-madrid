// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Stands in for XNU in tests/test_kernel_boot.py: it writes the text behind this code to the serial port of QEMU and
// stops. In the text, 1 waits for a second and 2 restarts the machine. Translation is off. On a machine without the
// GICv3 and the clock that the device tree names, which the test gives as TIMEBASE, it writes nothing.
.section .text.start, "ax"
.global _start
_start:
    msr daifset, #15
    mov x9, #0x09000000
    ldr x3, =0x0800ffe8     // GICD_PIDR2
    ldr w3, [x3]
    ubfx w3, w3, #4, #4
    cmp w3, #3
    b.ne 4f
    mrs x3, cntfrq_el0
    ldr x4, =TIMEBASE
    cmp x3, x4
    b.ne 4f
    adr x1, text
1:  ldrb w2, [x1], #1
    cbz w2, 4f
    cmp w2, #1
    b.eq 3f
    cmp w2, #2
    b.eq 5f
2:  ldr w3, [x9, #0x18]
    tbnz w3, #5, 2b
    str w2, [x9]
    b 1b
3:  mrs x3, cntfrq_el0
    mrs x4, cntvct_el0
    add x3, x3, x4
6:  mrs x4, cntvct_el0
    cmp x4, x3
    b.lo 6b
    b 1b
4:  wfi
    b 4b
5:  ldr w0, =0x84000009     // PSCI SYSTEM_RESET
    hvc #0
    b 4b
    .ltorg
text:
