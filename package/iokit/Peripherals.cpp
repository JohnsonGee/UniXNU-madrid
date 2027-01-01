// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// The one owner of the supplies and of every peripheral that needs them. It runs the touch
// controllers and lends the supplies to iokit/Battery.cpp. It matches the peripherals node
// of dts/madrid.dts, which is disabled, and it reads no register before a touch controller
// is confirmed there or the battery asks for the supplies.
#include <IOKit/IOBufferMemoryDescriptor.h>
#include <IOKit/IODeviceTreeSupport.h>
#include <IOKit/IOLib.h>
#include <IOKit/IOService.h>
#include <IOKit/IOTimerEventSource.h>
#include <IOKit/IOWorkLoop.h>
#include <kern/clock.h>
#include <libkern/c++/OSData.h>
#include "iokit/Digitizer.h"
#include "iokit/Peripherals.h"
#include "board/Board.h"
#include "touch/TouchService.h"

class MdrPeripherals : public IOService {
    OSDeclareDefaultStructors(MdrPeripherals)

    struct Window {
        IOMemoryMap *map;
        volatile uint8_t *base;
        uint32_t bytes;
    } windows[MDR_WINDOWS]{};
    IOBufferMemoryDescriptor *pages = nullptr;   // for the DMA of the touch engines
    IOWorkLoop *loop = nullptr;
    IOTimerEventSource *timer = nullptr;
    ArmSmmu4KIo smmu{};
    geni_spi spi[MDR_TOUCH_SIDES]{};
    MdrPower power{};
    MdrTouchService touch{};
    MdrDigitizer *digitizers[MDR_TOUCH_SIDES]{};
    unsigned attempts = 0, reported = 0;
    bool running = false;

    static MdrPeripherals *active;
    struct Borrower {
        void (*function)(void *context, MdrPower *power);
        void *context;
    };

    bool prepare();
    ArtIo io(unsigned window, uint32_t polls);
    bool openPower();
    bool openTouch();
    uint32_t step();
    static IOReturn lend(OSObject *owner, void *borrower, void *, void *, void *);
    friend bool mdr_peripherals_run(void (*)(void *, MdrPower *), void *);
    friend bool mdr_peripherals_io(unsigned, uint32_t, ArtIo *);

    static uint32_t read32(void *context, uint32_t at);
    static void write32(void *context, uint32_t at, uint32_t value);
    static int smmuRead32(void *context, size_t at, uint32_t *value);
    static int smmuRead64(void *context, size_t at, uint64_t *value);
    static int smmuWrite32(void *context, size_t at, uint32_t value);
    static int smmuWrite64(void *context, size_t at, uint64_t value);

    static void expired(OSObject *owner, IOTimerEventSource *source);
    static bool openDigitizer(void *context, const MdrTouchProfile *profile, geni_spi *engine);
    static MdrTouchResult report(void *context, unsigned connector, uint64_t generation, uint64_t ticks);
    static MdrTouchResult retry(void *context, unsigned connector, uint64_t generation);
    static bool closeDigitizer(void *context, unsigned connector, uint64_t generation, uint64_t ticks);
public:
    bool start(IOService *provider) override;
    void stop(IOService *provider) override;
    void free() override;
};

OSDefineMetaClassAndStructors(MdrPeripherals, IOService)
MdrPeripherals *MdrPeripherals::active;  // set once

enum { RETRY_MS = 1000, ATTEMPTS = 5 };

// The mappings are strongly ordered per device. The barriers order accesses to different
// devices and to the memory that they share with the CPU.
enum { LOADS = 13, ALL = 15 };

uint32_t MdrPeripherals::read32(void *context, uint32_t at)
{
    const auto &window = *static_cast<const Window *>(context);
    if (at & 3 || at > window.bytes - 4) return UINT32_MAX;
    const uint32_t value = *reinterpret_cast<const volatile uint32_t *>(window.base + at);
    __builtin_arm_dmb(LOADS);
    return value;
}

void MdrPeripherals::write32(void *context, uint32_t at, uint32_t value)
{
    const auto &window = *static_cast<const Window *>(context);
    if (at & 3 || at > window.bytes - 4) return;
    __builtin_arm_dsb(ALL);
    *reinterpret_cast<volatile uint32_t *>(window.base + at) = value;
    __builtin_arm_dsb(ALL);
}

// The kit checks the bounds against register_bytes.
int MdrPeripherals::smmuRead32(void *context, size_t at, uint32_t *value)
{
    *value = read32(context, uint32_t(at));
    return 0;
}

int MdrPeripherals::smmuRead64(void *context, size_t at, uint64_t *value)
{
    *value = *reinterpret_cast<const volatile uint64_t *>(static_cast<const Window *>(context)->base + at);
    __builtin_arm_dmb(LOADS);
    return 0;
}

int MdrPeripherals::smmuWrite32(void *context, size_t at, uint32_t value)
{
    write32(context, uint32_t(at), value);
    return 0;
}

int MdrPeripherals::smmuWrite64(void *context, size_t at, uint64_t value)
{
    __builtin_arm_dsb(ALL);
    *reinterpret_cast<volatile uint64_t *>(static_cast<const Window *>(context)->base + at) = value;
    __builtin_arm_dsb(ALL);
    return 0;
}

static int barrier(void *)
{
    __builtin_arm_dsb(ALL);
    return 0;
}

static void pause(void *) { IODelay(10); }
static void engineDelay(void *, unsigned us) { IODelay(us); }
static uint64_t now(void *) { return mach_absolute_time(); }

static void rest(void *, uint32_t us)
{
    if (us < 1000) IODelay(us);
    else IOSleep((us + 999) / 1000);
}

// To the point of coherency. The functions of XNU may do nothing on a platform that it
// takes for coherent. The lines of this SoC have 64 bytes.
static void clean(void *, void *data, size_t bytes)
{
    const uintptr_t end = reinterpret_cast<uintptr_t>(data) + bytes;
    for (uintptr_t at = reinterpret_cast<uintptr_t>(data) & ~uintptr_t(63); at < end; at += 64)
        __asm__ volatile("dc cvac, %0" : : "r"(at) : "memory");
    __builtin_arm_dsb(ALL);
}

// Also used to drop lines that are clean already, which writes nothing back.
static void cleanInvalidate(void *, void *data, size_t bytes)
{
    const uintptr_t end = reinterpret_cast<uintptr_t>(data) + bytes;
    for (uintptr_t at = reinterpret_cast<uintptr_t>(data) & ~uintptr_t(63); at < end; at += 64)
        __asm__ volatile("dc civac, %0" : : "r"(at) : "memory");
    __builtin_arm_dsb(ALL);
}

bool MdrPeripherals::openDigitizer(void *context, const MdrTouchProfile *profile, geni_spi *engine)
{
    auto *self = static_cast<MdrPeripherals *>(context);
    MdrDigitizer *&digitizer = self->digitizers[profile->connector - MDR_MAIN_SCREEN];
    return !digitizer && (digitizer = mdr_digitizer_open(self, profile, engine)) != nullptr;
}

MdrTouchResult MdrPeripherals::report(void *context, unsigned connector, uint64_t generation, uint64_t ticks)
{
    auto *self = static_cast<MdrPeripherals *>(context);
    return mdr_digitizer_irq(self->digitizers[connector - MDR_MAIN_SCREEN], generation, ticks);
}

MdrTouchResult MdrPeripherals::retry(void *context, unsigned connector, uint64_t generation)
{
    auto *self = static_cast<MdrPeripherals *>(context);
    return mdr_digitizer_retry(self->digitizers[connector - MDR_MAIN_SCREEN], generation);
}

bool MdrPeripherals::closeDigitizer(void *context, unsigned connector, uint64_t generation, uint64_t ticks)
{
    auto *self = static_cast<MdrPeripherals *>(context);
    return mdr_digitizer_close(&self->digitizers[connector - MDR_MAIN_SCREEN], generation, ticks);
}

static bool matchesBoard()
{
    IORegistryEntry *root = IORegistryEntry::fromPath("/", gIODTPlane);
    if (!root) return false;
    OSData *data = OSDynamicCast(OSData, root->getProperty("compatible"));
    const bool matches = data && mdr_board_matches(data->getBytesNoCopy(), data->getLength());
    root->release();
    return matches;
}

// Map the blocks and reserve the memory. No register is accessed.
bool MdrPeripherals::prepare()
{
    for (unsigned i = 0; i < MDR_WINDOWS; ++i) {
        const MdrWindow *block = mdr_power_window(i);
        auto *range = IOMemoryDescriptor::withAddressRange(block->address, block->bytes, kIODirectionInOut, nullptr);
        if (!range) return false;
        windows[i].map = range->map(kIOMapInhibitCache);
        range->release();
        if (!windows[i].map) return false;
        windows[i].base = reinterpret_cast<volatile uint8_t *>(windows[i].map->getVirtualAddress());
        windows[i].bytes = block->bytes;
    }
    // Below 64 GiB, which the tables of the SMMU can describe
    pages = IOBufferMemoryDescriptor::inTaskWithPhysicalMask(
        kernel_task, IOOptionBits(kIODirectionInOut) | kIOMemoryPhysicallyContiguous, MDR_TOUCH_DMA_BYTES,
        0xfffffc000ULL);
    loop = IOWorkLoop::workLoop();
    timer = IOTimerEventSource::timerEventSource(this, expired);
    return pages && loop && timer && loop->addEventSource(timer) == kIOReturnSuccess &&
           setProperty("TouchRunning", 0ULL, 32);
}

ArtIo MdrPeripherals::io(unsigned window, uint32_t polls)
{
    return {&windows[window], read32, write32, pause, polls};
}

// Nothing closes it, so a second attempt finds it open.
bool MdrPeripherals::openPower()
{
    if (power.supply.rsc) return true;
    MdrPowerOwner owner{};
    owner.rsc = io(MDR_RSC_WINDOW, 20000);
    owner.spmi = io(MDR_SPMI_WINDOW, 1000);
    owner.clocks[ART_GCC] = io(MDR_GCC_WINDOW, 1000);
    owner.tlmm = io(MDR_TLMM_WINDOW, 10);
    owner.sleep_us = rest;
    // The database lies in device memory, which only takes aligned accesses.
    const uint32_t bytes = windows[MDR_CMD_DB_WINDOW].bytes;
    auto *copy = static_cast<uint32_t *>(IOMallocData(bytes));
    if (!copy) return false;
    for (uint32_t at = 0; at < bytes; at += 4) copy[at / 4] = read32(&windows[MDR_CMD_DB_WINDOW], at);
    owner.cmd_db = reinterpret_cast<const uint8_t *>(copy);
    owner.cmd_db_bytes = bytes;
    const bool powered = mdr_power_open(&power, &owner);
    IOFreeData(copy, bytes);
    return powered;
}

IOReturn MdrPeripherals::lend(OSObject *owner, void *borrower, void *, void *, void *)
{
    auto *self = static_cast<MdrPeripherals *>(owner);
    const auto *call = static_cast<const Borrower *>(borrower);
    if (!self->openPower()) return kIOReturnNotReady;
    call->function(call->context, &self->power);
    return kIOReturnSuccess;
}

bool mdr_peripherals_run(void (*function)(void *context, MdrPower *power), void *context)
{
    MdrPeripherals *const self = __atomic_load_n(&MdrPeripherals::active, __ATOMIC_ACQUIRE);
    MdrPeripherals::Borrower borrower{function, context};
    return self && self->loop->runAction(MdrPeripherals::lend, self, &borrower) == kIOReturnSuccess;
}

bool mdr_peripherals_io(unsigned window, uint32_t polls, ArtIo *io)
{
    MdrPeripherals *const self = __atomic_load_n(&MdrPeripherals::active, __ATOMIC_ACQUIRE);
    if (!self || window >= MDR_WINDOWS) return false;
    *io = self->io(window, polls);
    return true;
}

bool MdrPeripherals::openTouch()
{
    if (!mdr_digitizer_register() || !openPower()) return false;
    smmu = {&windows[MDR_SMMU_WINDOW], windows[MDR_SMMU_WINDOW].bytes, smmuRead32, smmuRead64,
            smmuWrite32, smmuWrite64, barrier};
    MdrTouchServiceOwner service{};
    service.power = &power;
    for (unsigned side = 0; side < MDR_TOUCH_SIDES; ++side) {
        spi[side].se = {&windows[MDR_TOUCH1_WINDOW + side], read32, write32, engineDelay};
        spi[side].wrapper = {&windows[MDR_QUP4_WINDOW], read32, nullptr, nullptr};
        spi[side].poll_limit = 2000;
        service.spi[side] = &spi[side];
    }
    service.captures = mdr_touch_captures();
    service.smmu = &smmu;
    IOByteCount length = 0;
    const addr64_t physical = pages->getPhysicalSegment(0, &length, kIOMemoryMapperNone);
    if (physical && !(physical & 4095) && length >= MDR_TOUCH_DMA_BYTES) {
        service.memory.memory = static_cast<uint8_t *>(pages->getBytesNoCopy());
        service.memory.physical = physical;
        service.memory.clean = clean;
        service.memory.clean_inval = service.memory.inval = cleanInvalidate;
    }
    service.consumer = {this, openDigitizer, report, retry, closeDigitizer};
    service.now = now;
    return mdr_touch_service_open(&touch, &service);
}

// Returns the milliseconds until the next step, or MDR_TOUCH_IDLE.
uint32_t MdrPeripherals::step()
{
    if (!running) {
        const MdrTouchCapture *captures = mdr_touch_captures();
        if (!captures[0].mailbox && !captures[1].mailbox) {
            IOLog("MdrPeripherals: no touch controller is confirmed\n");
            return MDR_TOUCH_IDLE;
        }
        // Extensions can be loaded from here on.
        if (!getResourceService()->getProperty("IOBSD")) return RETRY_MS;
        running = openTouch();
        if (!running) {
            if (++attempts < ATTEMPTS) return RETRY_MS;
            IOLog("MdrPeripherals: touch did not open\n");
            return MDR_TOUCH_IDLE;
        }
    }
    const uint32_t wait = mdr_touch_service_run(&touch);
    const unsigned state = unsigned(mdr_touch_service_running(&touch, MDR_MAIN_SCREEN)) |
                           unsigned(mdr_touch_service_running(&touch, MDR_REAR_SCREEN)) << 1;
    if (state != reported || wait == MDR_TOUCH_IDLE) {
        IOLog("MdrPeripherals: touch controllers running %u%s\n", state,
              wait == MDR_TOUCH_IDLE ? ", given up" : "");
        setProperty("TouchRunning", static_cast<unsigned long long>(state), 32);
        reported = state;
    }
    return wait;
}

void MdrPeripherals::expired(OSObject *owner, IOTimerEventSource *source)
{
    const uint32_t wait = static_cast<MdrPeripherals *>(owner)->step();
    if (wait != MDR_TOUCH_IDLE) source->setTimeoutMS(wait);
}

bool MdrPeripherals::start(IOService *provider)
{
    if (!matchesBoard() || !IOService::start(provider)) return false;
    if (!prepare()) {
        IOService::stop(provider);
        return false;
    }
    __atomic_store_n(&active, this, __ATOMIC_RELEASE);
    registerService();
    timer->setTimeoutMS(1);
    return true;
}

// The votes, the controllers and the pages that the SMMU knows cannot be handed to
// another instance, so this one stays until the next reboot.
void MdrPeripherals::stop(IOService *provider)
{
    if (timer) retain();
    IOService::stop(provider);
}

void MdrPeripherals::free()
{
    if (timer && loop) loop->removeEventSource(timer);
    OSSafeReleaseNULL(timer);
    OSSafeReleaseNULL(loop);
    OSSafeReleaseNULL(pages);
    for (Window &window : windows) OSSafeReleaseNULL(window.map);
    IOService::free();
}
