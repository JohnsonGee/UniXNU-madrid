// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Standalone QEMU virt test. Only the virtual PL011 and the RAM framebuffer are accessed here.
#include <stddef.h>
#include <stdint.h>

// Only PC-relative references survive relocation of this flat binary.
extern char _start[] __attribute__((visibility("hidden")));
extern int check_mmu_timer(void);

enum { page = 16384, image = 1 << 20, window = 256 << 20 };
#ifndef RAM_END
#define RAM_END 0xc0000000
#endif
static const uint64_t ram = 0x40000000, limit = RAM_END;

// Offsets checked against DarwinBootPkg/Driver/BootArgs.h.
struct Args {
    uint16_t revision, version;
    uint32_t padding;
    uint64_t va, pa, size, top;
    uint64_t fb, display, row, width, height, depth;
    uint32_t machine, reserved;
    uint64_t tree;
    uint32_t length;
    char command[1024];
    uint64_t flags, actual;
};
_Static_assert(offsetof(struct Args, fb) == 0x28 && offsetof(struct Args, tree) == 0x60 &&
               offsetof(struct Args, command) == 0x6c && offsetof(struct Args, actual) == 0x478, "boot_args");

void serial(const char *s)
{
    volatile uint32_t *uart = (volatile uint32_t *)0x09000000;
    while (*s) {
        while (uart[6] & (1u << 5)) {}
        uart[0] = *s++;
    }
}

static void number(uint64_t value)
{
    char text[] = " 0x0000000000000000";
    for (int i = sizeof(text) - 2; i >= 3; --i, value >>= 4)
        text[i] = "0123456789abcdef"[value & 15];
    serial(text);
}

static int valid_memory(const struct Args *args)
{
    uint64_t base = (uintptr_t)_start;
    if (base < ram || base > limit - window || base % (32 << 20) || (uintptr_t)args != base + image)
        return 0;
    if (args->version != 2 || args->revision != 2 || args->pa != base || args->va != 0xfffffff000000000ULL ||
        args->size != window || args->actual != window || args->tree != args->va + image + page ||
        args->length < 8 || args->length > 16 << 20)
        return 0;
    uint64_t tree = base + (args->tree - args->va);
    if (args->top != ((tree + args->length + page - 1) & ~(uint64_t)(page - 1)))
        return 0;
    const uint32_t *root = (const uint32_t *)tree;
    return root[0] && root[1];
}

static int framebuffer(const struct Args *a)
{
    // The host independently compares dimensions, the physical address and the pixels.
    if (a->display != 1 || a->depth != 32 || a->fb % 4 || a->fb < ram || a->fb >= limit ||
        a->height < 48 || a->width < 120 || a->row % 4 || a->width > a->row / 4 ||
        a->row > (limit - a->fb) / a->height)
        return 0;
    if (a->fb < a->pa + a->size && a->fb + a->row * a->height > a->pa)
        return 0;
    // DarwinEnter paints this pixel just before it disables translation.
    volatile uint32_t *pixels = (volatile uint32_t *)a->fb;
    if (pixels[(a->height - 48) * (a->row / 4) + a->width - 120] != 0xff00ff00)
        return 0;
    for (unsigned y = 0; y < 8; ++y)
        for (unsigned x = 0; x < 8; ++x)
            pixels[y * (a->row / 4) + x] = 0xff2164c8;
    __asm__ volatile("dsb sy" ::: "memory");
    return 1;
}

void handoff(const struct Args *a)
{
    uint64_t el, control;
    __asm__ volatile("mrs %0, CurrentEL; mrs %1, sctlr_el1" : "=r"(el), "=r"(control));
    serial("\nB1: ENTRY\n");
    if (el != 4 || (control & 0x1005) || !valid_memory(a)) {
        serial("B1: FAIL memory\n");
        return;
    }
    const char expected[] = "madrid-b1";
    for (size_t i = 0; i < sizeof(expected); ++i) {
        if (a->command[i] != expected[i]) {
            serial("B1: REJECT command\n");
            return;
        }
    }
    serial("B1: MEMORY");
    number(a->pa);
    number(a->size);
    number(a->top);
    number(a->length);
    serial("\nB1: VIDEO");
    number(a->fb);
    number(a->row);
    number(a->width);
    number(a->height);
    serial("\n");
    if (!framebuffer(a)) {
        serial("B1: FAIL framebuffer\n");
        return;
    }
    serial(check_mmu_timer() ? "B1: FAIL timer or translation\n" : "B1: PASS\n");
}
