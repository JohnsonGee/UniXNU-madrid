// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// What tools/entry_test.py starts in place of UniXNU. It says in which state it was started, turns a second processor
// on, and leaves the memory that was filled as it is. STACK is free memory elsewhere.
#include <stdint.h>

#define PORT 0x9000000                // of the serial port

asm(".section .start, \"ax\"\n"
    ".globl _start\n"
    "_start: ldr x4, =" STACK "\n"
    "    mov sp, x4\n"
    "    b first\n"
    "other: ldr x4, =" STACK " + 0x10000\n"
    "    mov sp, x4\n"
    "    b second\n");
extern const char other[];

static void text(const char *c)
{
    for (; *c; ++c) *(volatile uint32_t *)PORT = (uint8_t)*c;
}

static void value(const char *name, uint64_t number)
{
    char digits[17];
    int at = 16;
    digits[at] = 0;
    do digits[--at] = "0123456789abcdef"[number & 15];
    while (number >>= 4);
    text(name);
    text(digits + at);
}

#define REGISTER(name) ({ uint64_t v; asm volatile("mrs %0, " #name : "=r"(v)); v; })

void first(uint64_t tree, uint64_t record, uint64_t x2, uint64_t x3)
{
    volatile uint32_t *flag = (volatile uint32_t *)(STACK_AT + 0x20000);
    *flag = 0;
    value("\r\npayload: el ", REGISTER(CurrentEL) >> 2);
    value(" sctlr ", REGISTER(sctlr_el1));
    value(" daif ", REGISTER(daif) >> 6);
    value(" processor ", REGISTER(mpidr_el1) & 0xff);
    value("\r\npayload: tree ", tree);
    value(" record ", record);
    value(" rest ", x2 | x3);
    register uint64_t x0 asm("x0") = 0xc4000003, x1 asm("x1") = 1, x2_ asm("x2") = (uint64_t)other, x3_ asm("x3") = 0;
    asm volatile(PSCI " #0" : "+r"(x0) : "r"(x1), "r"(x2_), "r"(x3_) : "x4", "x5", "x6", "x7", "memory");
    while (!x0 && !*flag) asm volatile("yield");
    value("\r\npayload: turned on ", *flag);
    value(" answer ", x0);
    text("\r\npayload: done\r\n");
    for (;;) asm volatile("wfi");
}

void second(void)
{
    *(volatile uint32_t *)(STACK_AT + 0x20000) = REGISTER(mpidr_el1) & 0xff;
    for (;;) asm volatile("wfi");
}
