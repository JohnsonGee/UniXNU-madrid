// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// The host side of the Linux runtime in the emulator. Every call traps with its
// number in the order of CALLS in emulator.py.
        .section __TEXT,__text,regular,pure_instructions
        .p2align 2
        .altmacro
        .set    number, 0
.macro TRAP name, value
        .globl \name
\name:
        svc     #\value
        ret
.endm
.macro CALL name, prefix=_linux_port_
        TRAP    \prefix\name, %number
        .set    number, number + 1
.endm
        CALL    time
        CALL    clock
        CALL    alloc
        CALL    free
        CALL    thread
        CALL    self
        CALL    wait
        CALL    wake
        CALL    delay
        CALL    log
        CALL    stop
        CALL    i2c, _mdr_charge_
        CALL    glink, _mdr_charge_
        CALL    gpio
        CALL    irq
        CALL    adc
        CALL    changed
        CALL    exit
        CALL    listed

// The compiler may ask for these.
        .globl _memcpy, _memset, _bzero, ___stack_chk_fail, ___stack_chk_guard
_memcpy: b _lx_memcpy
_memset: b _lx_memset
_bzero: mov x2, x1
        mov     w1, #0
        b       _lx_memset
___stack_chk_fail: brk #1
        .section __DATA,__data
        .p2align 3
___stack_chk_guard: .quad 0x3c9a5b7e81d2f400
