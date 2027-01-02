// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Publishes the system disks of the virtual board. It matches the virtual-storage node of tests/virtual_board/virt.dts,
// which no tree of a phone has. The queue, the partition table, the disk and the block device are those of the phone.
// Only the controller below them is the one of QEMU.
#include <IOKit/IOBufferMemoryDescriptor.h>
#include <IOKit/IODeviceTreeSupport.h>
#include <IOKit/IOLib.h>
#include <IOKit/IOService.h>
#include <IOKit/IOTimerEventSource.h>
#include <IOKit/IOWorkLoop.h>
#include <libkern/c++/OSData.h>
#include "iokit/BlockDevice.h"
#include "links/VirtualUfs.h"

class MdrVirtualStorage : public IOService {
    OSDeclareDefaultStructors(MdrVirtualStorage)

    enum { CONFIG, REGISTERS, WINDOWS, DISKS = 4, RETRY_MS = 100, ATTEMPTS = 100 };
    IOMemoryMap *windows[WINDOWS]{};
    IOBufferMemoryDescriptor *pages = nullptr;  // the descriptors, the data and a page for the tables
    IOWorkLoop *loop = nullptr;
    IOTimerEventSource *timer = nullptr;
    MdrVirtualUfs ufs{};
    MdrPartitionTable *table = nullptr;
    struct Disk {
        MdrExtent extent;
        MdrDisk disk;
        MdrBlockDevice *device;
    } disks[DISKS]{};
    unsigned count = 0, attempts = 0;
    bool read = false;

    static uint32_t read32(void *context, uint32_t at);
    static void write32(void *context, uint32_t at, uint32_t value);
    static bool visit(void *context, const MdrPartitionTable *table, MdrTableFault fault);
    static void expired(OSObject *owner, IOTimerEventSource *source);
    bool placeRegisters();
    bool openController();
    void publish(const MdrPartition *partition);
public:
    bool start(IOService *provider) override;
    void stop(IOService *provider) override;
    void free() override;
};

OSDefineMetaClassAndStructors(MdrVirtualStorage, IOService)

enum { ALL = 15, MEMORY_AND_MASTER = 6, IDENTITY = 0x0, CONTROL = 0x4, BASE = 0x10 };
static const uint32_t QEMU_UFS = 0x00131b36;
// The partitions that are disks of iOS. The others of a unit stay unpublished.
static const char prefix[] = "ios_";

uint32_t MdrVirtualStorage::read32(void *context, uint32_t at)
{
    const uint32_t value = *reinterpret_cast<const volatile uint32_t *>(
        static_cast<IOMemoryMap *>(context)->getVirtualAddress() + at);
    __builtin_arm_dsb(ALL);
    return value;
}

void MdrVirtualStorage::write32(void *context, uint32_t at, uint32_t value)
{
    __builtin_arm_dsb(ALL);
    *reinterpret_cast<volatile uint32_t *>(static_cast<IOMemoryMap *>(context)->getVirtualAddress() + at) = value;
    __builtin_arm_dsb(ALL);
}

static void pause(void *) { IODelay(20); }
static void rest(void *, uint32_t ms) { IOSleep(ms); }

// The controller is a PCI function. QEMU leaves its address to the firmware, and ours has no PCI.
bool MdrVirtualStorage::placeRegisters()
{
    IOMemoryMap *config = windows[CONFIG];
    const uint64_t address = windows[REGISTERS]->getPhysicalAddress();
    if (read32(config, IDENTITY) != QEMU_UFS || address > UINT32_MAX) return false;
    write32(config, BASE, uint32_t(address));
    write32(config, CONTROL, MEMORY_AND_MASTER);
    return (read32(config, BASE) & ~15u) == address;
}

bool MdrVirtualStorage::openController()
{
    IOByteCount length = 0;
    const addr64_t physical = pages->getPhysicalSegment(0, &length, kIOMemoryMapperNone);
    auto *memory = static_cast<uint8_t *>(pages->getBytesNoCopy());
    if (!physical || length < 2 * MDR_STORAGE_PAGE || !placeRegisters()) return false;
    const ArtIo io{windows[REGISTERS], read32, write32, pause, 500000};
    const MdrVirtualUfsPages shared{memory, memory + MDR_STORAGE_PAGE, physical, physical + MDR_STORAGE_PAGE};
    return mdr_virtual_ufs_on(&ufs, &io, &shared, rest, this);
}

void MdrVirtualStorage::publish(const MdrPartition *partition)
{
    char name[MDR_PARTITION_NAME + 1] = {};
    for (unsigned i = 0; i < MDR_PARTITION_NAME && partition->name[i]; ++i) {
        if (partition->name[i] < ' ' || partition->name[i] > '~') return;
        name[i] = char(partition->name[i]);
    }
    if (strncmp(name, prefix, sizeof(prefix) - 1)) return;
    if (count == DISKS) {
        IOLog("MdrVirtualStorage: no room for %s\n", name);
        return;
    }
    Disk &d = disks[count];
    if (!mdr_disk_partition(&d.disk, &d.extent, &ufs.queue, table, partition) ||
        !(d.device = mdr_block_open(this, loop, &d.disk, name))) {
        IOLog("MdrVirtualStorage: %s was not published\n", name);
        return;
    }
    ++count;
    IOLog("MdrVirtualStorage: published %s, %llu blocks of %u bytes, read-only\n", name, d.disk.blocks,
          d.disk.unit.block_bytes);
}

bool MdrVirtualStorage::visit(void *context, const MdrPartitionTable *table, MdrTableFault fault)
{
    auto *self = static_cast<MdrVirtualStorage *>(context);
    if (fault) IOLog("MdrVirtualStorage: no valid partition table, fault %d\n", fault);
    for (uint32_t i = 0; i < table->count; ++i) self->publish(&table->list[i]);
    self->read = true;
    return false;   // The board has one unit. For any other QEMU reports a failure, not that there is none.
}

void MdrVirtualStorage::expired(OSObject *owner, IOTimerEventSource *source)
{
    auto *self = static_cast<MdrVirtualStorage *>(owner);
    // Extensions can be loaded from here on.
    if (!getResourceService()->getProperty("IOBSD")) {
        if (++self->attempts < ATTEMPTS) source->setTimeoutMS(RETRY_MS);
        return;
    }
    if (!mdr_block_register()) IOLog("MdrVirtualStorage: no IOStorageFamily\n");
    else if (!self->openController()) IOLog("MdrVirtualStorage: the controller did not start\n");
    else {
        mdr_disk_scan(&self->ufs.queue, static_cast<uint8_t *>(self->pages->getBytesNoCopy()) + 2 * MDR_STORAGE_PAGE,
                      self->table, visit, self);
        if (!self->read) IOLog("MdrVirtualStorage: the unit could not be read\n");
        else if (!self->count) IOLog("MdrVirtualStorage: no disk of iOS\n");
    }
}

bool MdrVirtualStorage::start(IOService *provider)
{
    if (!IOService::start(provider)) return false;
    for (unsigned i = 0; i < WINDOWS; ++i) windows[i] = provider->mapDeviceMemoryWithIndex(i, kIOMapInhibitCache);
    pages = IOBufferMemoryDescriptor::inTaskWithPhysicalMask(
        kernel_task, IOOptionBits(kIODirectionInOut) | kIOMemoryPhysicallyContiguous, 3 * MDR_STORAGE_PAGE,
        ~uint64_t(MDR_STORAGE_PAGE - 1));
    loop = IOWorkLoop::workLoop();
    timer = IOTimerEventSource::timerEventSource(this, expired);
    table = static_cast<MdrPartitionTable *>(IOMallocData(sizeof(*table)));
    if (!table || !windows[CONFIG] || !windows[REGISTERS] || !pages || !loop || !timer ||
        loop->addEventSource(timer) != kIOReturnSuccess) {
        IOLog("MdrVirtualStorage: no registers or memory\n");
        IOService::stop(provider);
        return false;
    }
    registerService();
    timer->setTimeoutMS(1);
    return true;
}

// The disks may be mounted, so this stays until the machine stops.
void MdrVirtualStorage::stop(IOService *provider)
{
    if (timer) retain();
    IOService::stop(provider);
}

void MdrVirtualStorage::free()
{
    if (timer && loop) loop->removeEventSource(timer);
    OSSafeReleaseNULL(timer);
    OSSafeReleaseNULL(loop);
    OSSafeReleaseNULL(pages);
    if (table) IOFreeData(table, sizeof(*table));
    for (IOMemoryMap *&window : windows) OSSafeReleaseNULL(window);
    IOService::free();
}
