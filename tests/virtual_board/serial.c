// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Runs the serial driver and the device tree reader of XNU, from a checkout of its source, as a
// bare program in QEMU. Everything else of XNU is a stand-in, so this is no start of XNU. The
// program gets the length of an Apple device tree and then the tree.
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

typedef uintptr_t vm_offset_t;
typedef size_t vm_size_t;
typedef int kern_return_t;
typedef enum {
    SERIAL_UNKNOWN = 0, SERIAL_APPLE_UART = 1, SERIAL_DOCKCHANNEL = 2, SERIAL_PL011_UART = 4
} serial_device_t;
enum { KERN_SUCCESS, KERN_FAILURE = 5, THREAD_UNINT = 0, THREAD_AWAKENED = 0, NSEC_PER_USEC = 1000 };
#define THREAD_CONTINUE_NULL ((void *)0)
#define SECURITY_READ_ONLY_LATE(type) type
#define MARK_AS_HIBERNATE_DATA
#define MARK_AS_HIBERNATE_DATA_CONST_LATE
#define MARK_AS_HIBERNATE_TEXT
#define HIBERNATION 0
#define __unused __attribute__((unused))
#define kalloc_type(type, flags) ((type *)0)
#define kfree_type(type, pointer) ((void)(pointer))
#define os_add3_overflow(a, b, c, sum) \
    ({ __typeof__(*(sum)) part; \
       __builtin_add_overflow(a, b, &part) | __builtin_add_overflow(part, c, sum); })
#define assert(x) do { if (!(x)) panic("assert " #x); } while (0)
#define panic(...) stop(__VA_ARGS__)

// The registers of the PL011, without the driver, to report that the driver does not work
static void say(const char *s)
{
    while (*s) *(volatile uint32_t *)0x09000000 = (uint8_t)*s++;
}

__attribute__((noreturn)) static void stop(const char *text, ...)
{
    say("\nSTOP: ");
    say(text);
    say("\n");
    for (;;) __asm__ volatile("wfi");
}

static int strcmp(const char *a, const char *b)
{
    while (*a && *a == *b) ++a, ++b;
    return (uint8_t)*a - (uint8_t)*b;
}
static int strncmp(const char *a, const char *b, size_t n)
{
    while (n && *a && *a == *b) ++a, ++b, --n;
    return n ? (uint8_t)*a - (uint8_t)*b : 0;
}
static size_t strlen(const char *s)
{
    size_t n = 0;
    while (s[n]) ++n;
    return n;
}
int memcmp(const void *a, const void *b, size_t n)
{
    const uint8_t *x = a, *y = b;
    while (n && *x == *y) ++x, ++y, --n;
    return n ? *x - *y : 0;
}
void *memcpy(void *to, const void *from, size_t n)
{
    for (size_t i = 0; i < n; ++i) ((volatile uint8_t *)to)[i] = ((const uint8_t *)from)[i];
    return to;
}
static size_t strlcpy(char *to, const char *from, size_t n)
{
    size_t i = 0;
    for (; n && i < n - 1 && from[i]; ++i) to[i] = from[i];
    if (n) to[i] = 0;
    return strlen(from);
}

// No boot argument is given, and nothing waits for an interrupt.
#define PE_parse_boot_argn(name, value, size) ((void)(value), false)
#define PE_parse_boot_arg_str(name, value, size) ((void)(value), false)
static uint64_t mach_absolute_time(void) { return 0; }
static void nanoseconds_to_absolutetime(uint64_t from, uint64_t *to) { *to = from; }
#define assert_wait_deadline(event, how, when) stop("wait")
static void thread_block(void *next) { (void)next; }
static void thread_wakeup(void *event) { (void)event; }
static int current_thread(void) { return 0; }
static void clear_wait(int thread, int result) { (void)thread, (void)result; }
// Every address is mapped to itself.
static vm_offset_t ml_io_map(vm_offset_t address, vm_size_t size) { return (void)size, address; }
static vm_offset_t pe_arm_get_soc_base_phys(void);

#include "pexpert/gen/device_tree.c"
#include "pexpert/arm/pe_serial.c"

static vm_offset_t pe_arm_get_soc_base_phys(void)
{
    DTEntry bus;
    const uint64_t *ranges;
    unsigned size;
    if (SecureDTFindEntry("name", "arm-io", &bus) != kSuccess ||
        SecureDTGetProperty(bus, "ranges", (const void **)&ranges, &size) != kSuccess || size != 24)
        stop("arm-io");
    return ranges[1];
}

// The kernel reads the tree through normal memory, where a 64-bit number may start at any fourth byte.
static void map(void)
{
    static uint64_t table[512] __attribute__((aligned(4096)));
    uint64_t control;
    table[0] = 1 << 10 | 1;  // the first GiB as device memory, with the serial port
    table[1] = 0x40000000 | 1 << 10 | 3 << 8 | 1 << 2 | 1;
    __asm__ volatile("msr mair_el1, %0; msr tcr_el1, %1; msr ttbr0_el1, %2; isb; tlbi vmalle1; dsb sy; isb"
                     :: "r"(0xff00ul), "r"(1ul << 23 | 3 << 12 | 1 << 10 | 1 << 8 | 25), "r"(table));
    __asm__ volatile("mrs %0, sctlr_el1" : "=r"(control));
    __asm__ volatile("msr sctlr_el1, %0; isb" :: "r"((control | 1) & ~2ul));
}

void handoff(const uint64_t *data)
{
    map();
    SecureDTInit(data + 1, data[0]);
    if (!serial_init()) stop("no serial device");
    for (const char *s = "XNU pe_serial.c: ready\n"; *s; ++s) uart_putc(*s);
}
