/* SPDX-License-Identifier: MPL-2.0 */
/* Copyright (c) 2027, JohnsonGee */

/* DarwinBoot zeroes the whole segment before copying the file-backed bytes. */
ENTRY(_start)
SECTIONS {
    . = 0;
    .text : { *(.text.start) *(.text .text.*) }
    .rodata : { *(.rodata .rodata.*) }
    .data : { *(.data .data.*) }
    .got : { *(.got .got.*) }
    ASSERT(SIZEOF(.got) == 0, "the guest cannot relocate a global offset table")
    .bss (NOLOAD) : { *(.bss .bss.*) }
    stack_top = 1M;
    ASSERT(_start == 0 && . <= stack_top - 64K, "guest layout exceeds its allocation")
    /DISCARD/ : { *(.comment .note.* .eh_frame*) }
}
