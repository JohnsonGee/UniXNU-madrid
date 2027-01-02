// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Starts UniXNU from Android. The kernel of Android has no kexec, but it lets a module have the last word at a restart.
// By then every driver was told to stop its device. This module keeps what install/Entry.h describes in memory, turns
// the other processors off, and at the very end puts everything in its place and goes there.
//
// It acts only on a restart with the command MDR_ENTRY_COMMAND after everything was loaded. If anything is missing or
// another processor cannot be turned off, the phone restarts as always. It writes nothing but memory.
#include <asm/cacheflush.h>
#include <linux/cpu.h>
#include <linux/miscdevice.h>
#include <linux/mm.h>
#include <linux/module.h>
#include <linux/mutex.h>
#include <linux/reboot.h>
#include <linux/uaccess.h>

#include "install/Entry.h"
#include "install/module/Jump.h"

// The header says so, and the kernel has to know it: part 3.3 of this license allows the GPL as well.
MODULE_LICENSE("Dual MPL/GPL");
MODULE_AUTHOR("JohnsonGee");
MODULE_DESCRIPTION("Start UniXNU at a restart of Android");

static_assert(PAGE_SIZE == MDR_ENTRY_PAGE && VA_BITS == 39);
static_assert(offsetof(struct Jump, control) == JUMP_CONTROL && offsetof(struct Jump, start) == JUMP_START &&
              offsetof(struct Jump, tree) == JUMP_TREE && offsetof(struct Jump, record) == JUMP_RECORD &&
              offsetof(struct Jump, sources) == JUMP_SOURCES && offsetof(struct Jump, count) == JUMP_COUNT &&
              offsetof(struct Jump, segments) == JUMP_SEGMENTS &&
              sizeof(((struct Jump *)0)->segments[0]) == JUMP_SEGMENT &&
              JUMP_TABLE + sizeof(struct Jump) <= PAGE_SIZE);

#define LIMIT (512ull << 20)          // bytes of all segments

static DEFINE_MUTEX(lock);            // for everything below, until the restart
static bool in_use, loaded, alone;
static struct MdrEntryHeader header;
static size_t header_bytes;
static u64 left, filled;              // pages that are still to come, bytes in the one that comes now
static LIST_HEAD(pages);              // that are ours
static LIST_HEAD(unusable);           // as they lie where a segment goes. Kept so that they are not offered again.
static struct page *incoming;
static u64 *list;                     // the page of the list that is being filled, and how much of it is
static size_t listed;
static u8 *code;                      // the page of Jump.h
static u64 *tables;                   // that map it and the segments

static bool in_segment(phys_addr_t at)
{
    for (u32 i = 0; i < header.count; ++i)
        if (at - header.segments[i].place < header.segments[i].bytes) return true;
    return false;
}

// A page outside of all segments, filled with zeros
static struct page *take_page(void)
{
    for (;;) {
        struct page *page = alloc_page(GFP_KERNEL | __GFP_ZERO | __GFP_NOWARN);
        if (!page) return NULL;
        if (!in_segment(page_to_phys(page))) {
            list_add(&page->lru, &pages);
            return page;
        }
        list_add(&page->lru, &unusable);
    }
}

static void give_back(struct list_head *from)
{
    struct page *page, *next;
    list_for_each_entry_safe(page, next, from, lru) {
        list_del(&page->lru);
        __free_page(page);
    }
}

static void forget(void)
{
    loaded = false;
    give_back(&pages);
    give_back(&unusable);
    incoming = NULL;
    list = NULL;
    code = NULL;
    tables = NULL;
    header_bytes = listed = 0;
    left = filled = 0;
    memset(&header, 0, sizeof(header));
}

// Out of the caches, as it is read after they were turned off.
static void clean(const u8 *page)
{
    const size_t line = 4ul << (read_sysreg(ctr_el0) >> 16 & 15);
    for (const u8 *at = page; at < page + PAGE_SIZE; at += line)
        asm volatile("dc cvac, %0" :: "r"(at) : "memory");
    dsb(sy);
}

static int check_header(void)
{
    u64 all = 0;
    if (memcmp(header.magic, MDR_ENTRY_MAGIC, sizeof(header.magic)) || header.zero || !header.count ||
        header.count > MDR_ENTRY_SEGMENTS) return -EINVAL;
    for (u32 i = 0; i < header.count; ++i) {
        const struct MdrEntrySegment *s = &header.segments[i];
        if (!s->bytes || (s->place | s->bytes) % PAGE_SIZE || s->bytes > LIMIT || (all += s->bytes) > LIMIT ||
            s->place + s->bytes > 1ull << VA_BITS || s->place + s->bytes < s->place) return -EINVAL;
        for (u32 j = 0; j < i; ++j)
            if (s->place < header.segments[j].place + header.segments[j].bytes &&
                header.segments[j].place < s->place + s->bytes) return -EINVAL;
        for (u64 at = s->place; at < s->place + s->bytes; at += PAGE_SIZE)
            if (!page_is_ram(PHYS_PFN(at))) return -EFAULT;
    }
    if (header.start % 4 || !in_segment(header.start) || (header.tree && !in_segment(header.tree)) ||
        (header.record && !in_segment(header.record))) return -EINVAL;
    left = all / PAGE_SIZE;
    return 0;
}

static int add_source(phys_addr_t place)
{
    if (!list || listed == JUMP_LIST) {
        struct page *page = take_page();
        if (!page) return -ENOMEM;
        if (list) list[JUMP_LIST] = page_to_phys(page);
        else ((struct Jump *)(code + JUMP_TABLE))->sources = page_to_phys(page);
        list = page_address(page);
        listed = 0;
    }
    list[listed++] = place;
    return 0;
}

// One page at its own place. What is mapped is ours or is written over anyway. Nothing else may be, as a processor reads
// ahead wherever a mapping allows it, and some memory may be read by nobody here.
static int map_page(phys_addr_t at, pgprot_t how)
{
    u64 *table = tables;
    if (at >> VA_BITS) return -EFAULT;
    for (unsigned shift = PUD_SHIFT; shift > PAGE_SHIFT; shift -= PMD_SHIFT - PAGE_SHIFT) {
        u64 *entry = &table[at >> shift & (PTRS_PER_PTE - 1)];
        if (!*entry) {
            struct page *page = take_page();
            if (!page) return -ENOMEM;
            *entry = page_to_phys(page) | PMD_TYPE_TABLE;
        }
        table = phys_to_virt(*entry & PAGE_MASK);
    }
    table[at >> PAGE_SHIFT & (PTRS_PER_PTE - 1)] = pte_val(pfn_pte(PHYS_PFN(at), how));
    return 0;
}

static int begin(void)
{
    struct Jump *jump;
    struct page *first, *second;
    int error = check_header();
    if (error) return error;
    first = take_page();
    second = take_page();
    if (!first || !second) return -ENOMEM;
    code = page_address(first);
    tables = page_address(second);
    if (mdr_jump_end - mdr_jump > JUMP_TABLE) return -E2BIG;
    memcpy(code, mdr_jump, mdr_jump_end - mdr_jump);
    jump = (struct Jump *)(code + JUMP_TABLE);
    *jump = (struct Jump){.control = INIT_SCTLR_EL1_MMU_OFF, .start = header.start, .tree = header.tree,
                          .record = header.record, .count = header.count};
    error = map_page(virt_to_phys(code), PAGE_KERNEL_ROX);
    for (u32 i = 0; i < header.count; ++i) {
        const struct MdrEntrySegment *s = &header.segments[i];
        jump->segments[i].place = s->place;
        jump->segments[i].pages = s->bytes / PAGE_SIZE;
        for (u64 at = 0; !error && at < s->bytes; at += PAGE_SIZE) error = map_page(s->place + at, PAGE_KERNEL);
    }
    return error;
}

// From now on nobody writes any of our pages.
static void finish(void)
{
    struct page *page;
    list_for_each_entry(page, &pages, lru) clean(page_address(page));
    caches_clean_inval_pou((unsigned long)code, (unsigned long)code + PAGE_SIZE);
    give_back(&unusable);
    loaded = true;
    pr_info("unixnu: loaded, and a restart with \"%s\" starts it\n", MDR_ENTRY_COMMAND);
}

// Take what fits into the header or into one page.
static ssize_t take(const char __user *from, size_t bytes)
{
    int error;
    if (header_bytes < sizeof(header)) {
        bytes = min(bytes, sizeof(header) - header_bytes);
        if (copy_from_user((u8 *)&header + header_bytes, from, bytes)) return -EFAULT;
        header_bytes += bytes;
        error = header_bytes == sizeof(header) ? begin() : 0;
        return error ? error : bytes;
    }
    if (!left) return -EFBIG;
    if (!incoming && !(incoming = take_page())) return -ENOMEM;
    bytes = min_t(size_t, bytes, PAGE_SIZE - filled);
    if (copy_from_user((u8 *)page_address(incoming) + filled, from, bytes)) return -EFAULT;
    filled += bytes;
    if (filled < PAGE_SIZE) return bytes;
    error = add_source(page_to_phys(incoming));
    incoming = NULL;
    filled = 0;
    if (!error && !--left) finish();
    return error ? error : bytes;
}

static ssize_t entry_write(struct file *file, const char __user *from, size_t bytes, loff_t *at)
{
    ssize_t done = 0;
    mutex_lock(&lock);
    while (done < bytes) {
        const ssize_t took = fatal_signal_pending(current) ? -EINTR : take(from + done, bytes - done);
        if (took < 0) {
            forget();
            done = took;
            break;
        }
        done += took;
        cond_resched();
    }
    mutex_unlock(&lock);
    return done;
}

// Opening it makes it empty.
static int entry_open(struct inode *node, struct file *file)
{
    int error = 0;
    mutex_lock(&lock);
    if (!capable(CAP_SYS_BOOT)) error = -EPERM;
    else if (in_use) error = -EBUSY;
    else {
        in_use = true;
        forget();
    }
    mutex_unlock(&lock);
    return error;
}

static int entry_release(struct inode *node, struct file *file)
{
    mutex_lock(&lock);
    if (!loaded) forget();
    in_use = false;
    mutex_unlock(&lock);
    return 0;
}

static const struct file_operations operations = {
    .owner = THIS_MODULE, .open = entry_open, .write = entry_write, .release = entry_release};
static struct miscdevice device = {
    .minor = MISC_DYNAMIC_MINOR, .name = MDR_ENTRY_COMMAND, .fops = &operations, .mode = 0600};

static bool wanted(const char *command)
{
    return loaded && command && !strcmp(command, MDR_ENTRY_COMMAND);
}

// Before the drivers stop their devices. A processor that only waits would go on in memory that is somebody else's.
static int before_restart(struct notifier_block *block, unsigned long action, void *command)
{
    unsigned cpu;
    if (action != SYS_RESTART || !wanted(command)) return NOTIFY_DONE;
    if (read_sysreg(CurrentEL) != CurrentEL_EL1) {
        pr_err("unixnu: this kernel runs in EL2\n");
        return NOTIFY_DONE;
    }
    for_each_online_cpu(cpu) {
        const int error = cpu ? remove_cpu(cpu) : 0;
        if (error) pr_err("unixnu: processor %u stays on: %d\n", cpu, error);
    }
    alone = num_online_cpus() == 1 && cpu_online(0);
    return NOTIFY_DONE;
}

static void __nocfi __noreturn jump(void)
{
    const u64 at = virt_to_phys(code);
    asm volatile("msr daifset, #15");
    write_sysreg(0, cntv_ctl_el0);
    write_sysreg(0, cntp_ctl_el0);
    asm volatile("msr ttbr0_el1, %0\n"
                 "isb\n"
                 "tlbi vmalle1\n"
                 "dsb nsh\n"
                 "isb\n"
                 "mov x0, %2\n"
                 "br %1\n" :: "r"(phys_to_ttbr(virt_to_phys(tables))), "r"(at), "r"(at + JUMP_TABLE) : "x0", "memory");
    unreachable();
}

// The very last call of a restart, with interrupts off and after all drivers
static int at_restart(struct notifier_block *block, unsigned long mode, void *command)
{
    if (!wanted(command)) return NOTIFY_DONE;
    if (!alone || num_online_cpus() != 1) {
        pr_emerg("unixnu: not started, as another processor is on\n");
        return NOTIFY_DONE;
    }
    pr_emerg("unixnu: starting\n");
    jump();
}

static struct notifier_block before = {.notifier_call = before_restart, .priority = INT_MAX};
static struct notifier_block last = {.notifier_call = at_restart, .priority = INT_MAX};

static int __init entry_init(void)
{
    int error = misc_register(&device);
    if (error) return error;
    error = register_reboot_notifier(&before);
    if (!error) {
        error = register_restart_handler(&last);
        if (error) unregister_reboot_notifier(&before);
    }
    if (error) misc_deregister(&device);
    return error;
}

static void __exit entry_exit(void)
{
    unregister_restart_handler(&last);
    unregister_reboot_notifier(&before);
    misc_deregister(&device);
    forget();
}

module_init(entry_init);
module_exit(entry_exit);
