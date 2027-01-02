// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Single CPU, QEMU virt with GICv2 or GICv3. The guest owns the timer and GIC after ExitBootServices.
// On GICv3 it takes the interrupt that ArmCpu of UniXNU uses, the virtual timer.
#include <stdint.h>

void serial(const char *s);
extern const char b1_vectors[] __attribute__((visibility("hidden")));

#define READ(reg) ({ uint64_t v; __asm__ volatile("mrs %0, " #reg : "=r"(v) :: "memory"); v; })
#define WRITE(reg, value) __asm__ volatile("msr " #reg ", %0" :: "r"((uint64_t)(value)) : "memory")
#define BARRIER(insn) __asm__ volatile(insn ::: "memory")

// One 32 MiB L2 block covers the GIC of either version and the PL011 at 0x09000000.
#define GICD 0x08000000u
#define GICC 0x08010000u
#define GICR 0x080a0000u  // Redistributor of the only CPU
#define GICR_SGI (GICR + 0x10000u)
#define REG32(base, offset) (*(volatile uint32_t *)((base) + (offset)))
#define TIMER_PPI 30u  // Non-secure EL1 physical timer, GICv2
#define VIRTUAL_PPI 27u  // EL1 virtual timer, GICv3

static volatile int irq_result;

// ID_AA64PFR0_EL1.GIC: whether the CPU has the system registers of GICv3.
static int gicv3(void)
{
    return READ(id_aa64pfr0_el1) >> 24 & 15;
}

static void virtual_timer_irq(void)
{
    uint64_t id = READ(icc_iar1_el1) & 0xffffff;
    uint64_t timer = READ(cntv_ctl_el0);
    WRITE(cntv_ctl_el0, 0);
    BARRIER("isb; dsb sy");
    if (id < 1020 || id > 1023) WRITE(icc_eoir1_el1, id);
    BARRIER("isb");
    irq_result = id == VIRTUAL_PPI && (timer & 7) == 5 ? 1 : -1;
}

// Vectors.S masks IRQ on return, including for a spurious or unexpected interrupt.
__attribute__((visibility("hidden"))) void b1_timer_irq(void)
{
    if (gicv3()) {
        virtual_timer_irq();
        return;
    }
    uint32_t ack = REG32(GICC, 0x0c);  // IAR
    uint32_t id = ack & 1023;
    uint64_t timer = READ(cntp_ctl_el0);
    WRITE(cntp_ctl_el0, 0);
    BARRIER("isb; dsb sy");
    if (id < 1020) REG32(GICC, 0x10) = ack;  // EOIR
    // ENABLE, !IMASK, ISTATUS: a pending interrupt left by firmware cannot pass.
    irq_result = id == TIMER_PPI && (timer & 7) == 5 ? 1 : -1;
}

static int check_timer(void)
{
    uint64_t hz = READ(cntfrq_el0);
    if (hz < 100) return 1;
    irq_result = 0;
    WRITE(cntp_ctl_el0, 0);
    BARRIER("isb");
    REG32(GICC, 0) = 0;
    REG32(GICD, 0) = 0;
    REG32(GICD, 0x180) = 0xffff0000u;  // ICENABLER0: mask any other firmware timer PPIs.
    REG32(GICD, 0x280) = 1u << TIMER_PPI;  // ICPENDR0
    REG32(GICD, 0x380) = 1u << TIMER_PPI;  // ICACTIVER0
    REG32(GICD, 0x080) &= ~(1u << TIMER_PPI);  // IGROUPR0: group 0
    *(volatile uint8_t *)(GICD + 0x400 + TIMER_PPI) = 0;  // IPRIORITYR
    REG32(GICC, 0x04) = 0x10;  // PMR
    REG32(GICD, 0x100) = 1u << TIMER_PPI;  // ISENABLER0
    REG32(GICD, 0) = 1;
    REG32(GICC, 0) = 1;
    BARRIER("dsb sy; isb");

    // Fire after 10 ms. Keep checking the counter so a missing IRQ cannot strand us in WFI.
    uint64_t start = READ(cntpct_el0);
    WRITE(cntp_cval_el0, start + hz / 100);
    WRITE(cntp_ctl_el0, 1);
    BARRIER("isb; msr daifclr, #2; isb");
    while (!irq_result && READ(cntpct_el0) - start < hz) {}
    BARRIER("msr daifset, #2; isb");
    WRITE(cntp_ctl_el0, 0);
    BARRIER("isb");
    REG32(GICD, 0x180) = 1u << TIMER_PPI;
    REG32(GICC, 0) = 0;
    REG32(GICD, 0) = 0;
    BARRIER("dsb sy");
    return irq_result != 1;
}

// Bounded, so a controller that never answers fails instead of hanging.
static int settled(uintptr_t address, uint32_t busy)
{
    for (unsigned i = 0; i < 1000000; ++i)
        if (!(*(volatile uint32_t *)address & busy)) return 1;
    return 0;
}

static int check_virtual_timer(void)
{
    uint64_t hz = READ(cntfrq_el0);
    if (hz < 100 || (REG32(GICD, 0xffe8) >> 4 & 15) != 3) return 1;  // PIDR2
    irq_result = 0;
    WRITE(cntv_ctl_el0, 0);
    WRITE(icc_sre_el1, READ(icc_sre_el1) | 1);
    BARRIER("isb");
    WRITE(icc_igrpen1_el1, 0);
    BARRIER("isb");
    REG32(GICD, 0) = 0;
    if (!settled(GICD, 1u << 31)) return 1;  // RWP
    REG32(GICD, 0) = 1u << 4;  // ARE_NS, before any group is enabled
    if (!settled(GICD, 1u << 31)) return 1;
    REG32(GICR, 0x14) &= ~2u;  // WAKER.ProcessorSleep
    if (!settled(GICR + 0x14, 4)) return 1;  // ChildrenAsleep
    REG32(GICR_SGI, 0x180) = 0xffffffffu;  // ICENABLER0: also any timer of the firmware
    if (!settled(GICR, 1u << 3)) return 1;
    REG32(GICR_SGI, 0x280) = 1u << VIRTUAL_PPI;  // ICPENDR0
    REG32(GICR_SGI, 0x380) = 1u << VIRTUAL_PPI;  // ICACTIVER0
    REG32(GICR_SGI, 0x080) |= 1u << VIRTUAL_PPI;  // IGROUPR0: group 1, as a kernel in EL1 gets it
    REG32(GICR_SGI, 0xd00) &= ~(1u << VIRTUAL_PPI);  // IGRPMODR0
    *(volatile uint8_t *)(uintptr_t)(GICR_SGI + 0x400 + VIRTUAL_PPI) = 0x80;  // IPRIORITYR
    REG32(GICR_SGI, 0x100) = 1u << VIRTUAL_PPI;  // ISENABLER0
    REG32(GICD, 0) = 1u << 4 | 2;  // EnableGrp1
    if (!settled(GICD, 1u << 31)) return 1;
    WRITE(icc_ctlr_el1, READ(icc_ctlr_el1) & ~2ul);  // EOImode 0
    WRITE(icc_pmr_el1, 0xff);
    WRITE(icc_bpr1_el1, 0);
    WRITE(icc_igrpen1_el1, 1);
    BARRIER("dsb sy; isb");

    uint64_t start = READ(cntvct_el0);
    WRITE(cntv_cval_el0, start + hz / 100);
    WRITE(cntv_ctl_el0, 1);
    BARRIER("isb; msr daifclr, #2; isb");
    while (!irq_result && READ(cntvct_el0) - start < hz) {}
    BARRIER("msr daifset, #2; isb");
    WRITE(cntv_ctl_el0, 0);
    WRITE(icc_igrpen1_el1, 0);
    BARRIER("isb");
    REG32(GICR_SGI, 0x180) = 1u << VIRTUAL_PPI;
    REG32(GICD, 0) = 0;
    BARRIER("dsb sy");
    return irq_result != 1;
}

#define PAGE (1ul << 14)
#define ENTRIES (PAGE / sizeof(uint64_t))
#define BLOCK (ENTRIES * PAGE)
#define IMAGE (1ul << 20)
#define ALIAS (BLOCK - 2 * PAGE)  // Keep clear of boot_args and the ADT after the image.
#define TG0_16K (2ul << 14)
#define NORMAL_PAGE (3ul | (3ul << 8) | (1ul << 10))  // Inner shareable, AF
#define DEVICE_BLOCK (1ul | (1ul << 2) | (1ul << 10) | (3ul << 53))  // AttrIdx 1, AF, PXN, UXN

_Alignas(PAGE) static volatile uint64_t l2[ENTRIES], l3[ENTRIES];
_Alignas(PAGE) static volatile uint64_t probe[ENTRIES];

static uint64_t translate(uintptr_t address)
{
    __asm__ volatile("at s1e1r, %0; isb" :: "r"(address) : "memory");
    return READ(par_el1);
}

static int check_page(uintptr_t alias)
{
    if (!(READ(sctlr_el1) & 1) || (READ(tcr_el1) & (3ul << 14)) != TG0_16K) return 1;
    uint64_t par = translate(alias);
    if ((par & 1) || (par & 0x0000ffffffffc000ul) != (uintptr_t)probe) return 1;
    if (!(translate(alias + PAGE) & 1)) return 1;  // The next page must fault.

    // Exercise both ends of the non-identity mapping with actual stores and loads.
    volatile uint64_t *other = (volatile uint64_t *)alias;
    probe[0] = probe[ENTRIES - 1] = 0;
    BARRIER("dsb sy");
    other[0] = 0x1234;
    other[ENTRIES - 1] = 0x5678;
    BARRIER("dsb sy");
    return probe[0] != 0x1234 || probe[ENTRIES - 1] != 0x5678;
}

int check_mmu_timer(void)
{
    if (READ(CurrentEL) != 4 || !(READ(id_aa64mmfr0_el1) & (15ul << 20))) return 1;
    uint64_t control = READ(sctlr_el1);
    if (control & 1) return 1;
    uint64_t vectors = READ(vbar_el1), root = READ(ttbr0_el1);
    uint64_t tcr = READ(tcr_el1), mair = READ(mair_el1);

    // The loader aligns the 1 MiB guest, including its stack, to a 32 MiB boundary.
    uintptr_t image = (uintptr_t)l3 & ~(BLOCK - 1);
    for (unsigned i = 0; i < ENTRIES; ++i) l2[i] = l3[i] = 0;
    l2[GICD / BLOCK] = GICD | DEVICE_BLOCK;
    l2[image / BLOCK] = (uintptr_t)l3 | 3;
    for (unsigned i = 0; i < IMAGE / PAGE; ++i) l3[i] = (image + i * PAGE) | NORMAL_PAGE;
    l3[ALIAS / PAGE] = (uintptr_t)probe | NORMAL_PAGE;

    WRITE(vbar_el1, b1_vectors);
    BARRIER("dsb sy; isb");
    WRITE(mair_el1, 0x44);  // 0: Normal non-cacheable, 1: Device-nGnRnE
    WRITE(ttbr0_el1, l2);
    // 36-bit VA and PA, inner shareable non-cacheable walks from L2. Disable TTBR1 walks.
    WRITE(tcr_el1, (1ul << 32) | 28ul | (3ul << 12) | TG0_16K | (32ul << 16) | (1ul << 23) | (1ul << 30));
    BARRIER("isb; tlbi vmalle1; dsb sy; isb");
    WRITE(sctlr_el1, (control & ~(1ul << 19)) | 1);  // Clear WXN for the guest, set M.
    BARRIER("isb");

    int failed = check_page(image + ALIAS);
    if (!failed) {
        serial("B1: MMU 16K OK\n");
        int newer = gicv3();
        failed = newer ? check_virtual_timer() : check_timer();
        if (!failed) serial(newer ? "B1: TIMER IRQ 27 GICV3 OK\n" : "B1: TIMER IRQ OK\n");
    }

    BARRIER("dsb sy");
    WRITE(sctlr_el1, control);
    BARRIER("isb; tlbi vmalle1; dsb sy; isb");
    WRITE(ttbr0_el1, root);
    WRITE(tcr_el1, tcr);
    WRITE(mair_el1, mair);
    WRITE(vbar_el1, vectors);
    BARRIER("isb");
    return failed;
}
