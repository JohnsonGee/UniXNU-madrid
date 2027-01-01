// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Linux passes variadic arguments in registers and Darwin on the stack. These
// entries store the registers and pass an AArch64 va_list as the next argument.
#ifdef __APPLE__
#define NAME(x) _##x
        .section __TEXT,__text,regular,pure_instructions
#else
#define NAME(x) x
        .section .text.LinuxEntry, "ax", %progbits
#endif
        .p2align 2

// The hints keep the return address signed where the CPU can do it.
.macro VARIADIC entry, call, named
        .globl \entry
\entry:
        hint    #27                     // pacibsp
        sub     sp, sp, #112
        stp     x29, x30, [sp, #96]
        add     x29, sp, #96
        stp     x0, x1, [sp, #0]
        stp     x2, x3, [sp, #16]
        stp     x4, x5, [sp, #32]
        stp     x6, x7, [sp, #48]
        add     x9, sp, #112            // arguments on the stack of the caller
        add     x10, sp, #64            // the end of the stored registers
        mov     w11, #(\named * 8 - 64)
        stp     x9, x10, [sp, #64]
        stp     x10, x11, [sp, #80]     // no vector registers
        add     x\named, sp, #64
        bl      \call
        ldp     x29, x30, [sp, #96]
        add     sp, sp, #112
        hint    #31                     // autibsp
        ret
.endm

        VARIADIC NAME(lx_snprintf), NAME(lx_do_snprintf), 3
        VARIADIC NAME(lx_scnprintf), NAME(lx_do_scnprintf), 3
        VARIADIC NAME(lx_sprintf), NAME(lx_do_sprintf), 2
        VARIADIC NAME(lx_sscanf), NAME(lx_do_sscanf), 2
        VARIADIC NAME(lx__printk), NAME(lx_do_printk), 1
        VARIADIC NAME(lx__dev_err), NAME(lx_do_dev_err), 2
        VARIADIC NAME(lx_alloc_workqueue_noprof), NAME(lx_do_alloc_workqueue), 3
        VARIADIC NAME(lx_kthread_create_on_node), NAME(lx_do_kthread_create), 4
        VARIADIC NAME(lx_device_create), NAME(lx_do_device_create), 5
        VARIADIC NAME(lx_seq_printf), NAME(lx_do_seq_printf), 2
