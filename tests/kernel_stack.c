// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Runs stack_init() and stack_alloc_internal() of XNU on stand-ins for the rest of the kernel. Then it does for every
// place in some stacks what AppleMobileFileIntegrity does with unixnu_kernel_stack_shift.
#include <stdint.h>
#include <pexpert/arm64/BCM2837.h>   // the real one, it chooses the size of a page

#if __ARM_16K_PG__
#define PAGE_SHIFT 14
#else
#define PAGE_SHIFT 12
#endif
#define PAGE_SIZE (1 << PAGE_SHIFT)
#define atop(x) ((vm_offset_t)(x) >> PAGE_SHIFT)
#define ptoa(x) ((vm_offset_t)(x) << PAGE_SHIFT)
#define round_page(x) (((vm_offset_t)(x) + PAGE_SIZE - 1) & ~(vm_offset_t)(PAGE_SIZE - 1))
#define SECURITY_READ_ONLY_LATE(type) type
#define STARTUP(...)
#define panic(...) __builtin_trap()
#define stack_lock()
#define stack_unlock()
#define splsched() 0
#define splx(s) (void)(s)

typedef uintptr_t vm_offset_t;
typedef int spl_t, kma_flags_t;
enum { KMA_NOFAIL = 1, KMA_GUARD_FIRST = 2, KMA_GUARD_LAST = 4, KMA_GUARD_STACK = 8, KMA_KSTACK = 16, KMA_KOBJECT = 32,
       KMA_ZERO = 64, VM_KERN_MEMORY_STACK };

static vm_offset_t stack_free_list, next_address;
static unsigned stack_free_count, stack_hiwat, stack_total, stack_new_count, boot_pages;
static unsigned long long stack_allocs;
static int stack_free_delta, kernel_map;

static vm_offset_t stack_get_next(vm_offset_t stack) { return stack; }
static int flsll(unsigned long long value) { return value ? 64 - __builtin_clzll(value) : 0; }

static int PE_parse_boot_argn(const char *name, void *value, int size) {
  (void)name;
  (void)size;
  if (boot_pages) *(uint32_t *)value = boot_pages;
  return boot_pages != 0;
}

// Any address is possible that has the alignment the caller asked for.
static void kernel_memory_allocate(int map, vm_offset_t *address, vm_offset_t size, vm_offset_t mask, int flags,
                                   int tag) {
  (void)map, (void)size, (void)flags, (void)tag;
  next_address += mask + 1;
  *address = next_address;
}

#include "stack_parts.h"   // from osfmk/mach/arm/vm_param.h and osfmk/kern/stack.c

// PAGES is the boot argument kernel_stack_pages, 0 for none. SHIFT 0 takes the one of the kernel.
// Returns the shift, the size of a stack and the number of places where AMFI gets the room below sp wrong.
#ifdef _WIN32
__declspec(dllexport)
#endif
void kernel_stack_check(unsigned pages, unsigned shift, unsigned result[3]) {
  boot_pages = pages;
  stack_init();
  if (!shift) shift = (unsigned)unixnu_kernel_stack_shift;
  result[0] = shift;
  result[1] = (unsigned)kernel_stack_size;
  result[2] = 0;
  for (int i = 0; i < 16; i++) {
    const vm_offset_t stack = stack_alloc_internal();
    for (vm_offset_t room = 0; room < kernel_stack_size; room += 16)
      result[2] += ((stack + room) & (((vm_offset_t)1 << shift) - 1)) != room;
  }
}
