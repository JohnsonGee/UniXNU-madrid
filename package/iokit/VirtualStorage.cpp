// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Publishes the system disks of the virtual board. It matches the virtual-storage node of tests/virtual_board/virt.dts,
// which no tree of a phone has. The queue, the partition table, the disk and the block device are those of the phone.
// Only the controller below them is the one of QEMU. The disks are partitions of the units, or of the disk in a file of
// Android if the tree asks for that (iokit/Record.h).
#include <IOKit/IOBufferMemoryDescriptor.h>
#include <IOKit/IODeviceTreeSupport.h>
#include <IOKit/IOLib.h>
#include <IOKit/IOService.h>
#include <IOKit/IOTimerEventSource.h>
#include <IOKit/IOWorkLoop.h>
#include <libkern/c++/OSData.h>
#include "iokit/BlockDevice.h"
#include "iokit/Record.h"
#include "iokit/VirtualStorage.h"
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
        MdrExtent extent, digests;
        MdrDisk disk, other;             // the partition and the one with its tree
        MdrHashTree *tree;
        MdrBlockDevice *device;
    } disks[DISKS]{};
    MdrExtent place{};
    MdrDisk marks{};                    // for the test of iokit/DataTest.cpp
    MdrDisk file{};                     // the one of Android with the disk of iOS
    unsigned count = 0, attempts = 0;
    bool read = false, broken = false;  // broken: a disk of iOS was not published

    static uint32_t read32(void *context, uint32_t at);
    static void write32(void *context, uint32_t at, uint32_t value);
    static bool visit(void *context, const MdrPartitionTable *table, MdrTableFault fault);
    static void expired(OSObject *owner, IOTimerEventSource *source);
    static IOReturn mark(OSObject *owner, void *number, void *write, void *, void *);
    friend bool mdr_virtual_mark(uint32_t *number, bool write);
    bool placeRegisters();
    bool openController();
    bool part(MdrDisk *disk, MdrExtent *extent, const MdrPartition *partition);
    bool authenticate(Disk *d, const char *name);
    void publish(const MdrPartition *partition);
    void openFile();
    uint8_t *page() { return static_cast<uint8_t *>(pages->getBytesNoCopy()) + 2 * MDR_STORAGE_PAGE; }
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
// The partition with this at the end of its name has the tree of links/HashTree.h, and the property of /chosen with the
// same name has the root of it.
static const char suffix[] = ".tree";
// The only disk that can be written
static const char writable[] = "ios_data";
// The partition of the data test. Its first block has the mark. It is no disk of iOS.
static const char marking[] = "mdr_marks";
static const uint32_t MARK = 0x4b52414d;
static MdrVirtualStorage *board;        // the one that has such a partition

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

static bool spell(const MdrPartition *partition, char name[MDR_PARTITION_NAME + 1])
{
    unsigned i = 0;
    for (; i < MDR_PARTITION_NAME && partition->name[i]; ++i) {
        if (partition->name[i] < ' ' || partition->name[i] > '~') return false;
        name[i] = char(partition->name[i]);
    }
    name[i] = 0;
    return true;
}

// The disk of a partition in the table, which is the one of the file if there is a file
bool MdrVirtualStorage::part(MdrDisk *disk, MdrExtent *extent, const MdrPartition *partition)
{
    return file.blocks ? mdr_disk_part(disk, &file, table, partition)
                       : mdr_disk_partition(disk, extent, &ufs.queue, table, partition);
}

// Open the tree if /chosen has its root. False if the disk does not have the tree that the root asks for.
bool MdrVirtualStorage::authenticate(Disk *d, const char *name)
{
    char wanted[MDR_PARTITION_NAME + sizeof(suffix)], found[MDR_PARTITION_NAME + 1];
    snprintf(wanted, sizeof(wanted), "%s%s", name, suffix);
    IORegistryEntry *chosen = IORegistryEntry::fromPath("/chosen", gIODTPlane);
    OSObject *value = chosen ? chosen->copyProperty(wanted) : nullptr;
    OSSafeReleaseNULL(chosen);
    if (!value) return true;
    auto *root = OSDynamicCast(OSData, value);
    const MdrPartition *place = nullptr;
    for (uint32_t i = 0; i < table->count; ++i)
        if (spell(&table->list[i], found) && !strncmp(found, wanted, sizeof(wanted))) place = &table->list[i];
    d->tree = static_cast<MdrHashTree *>(IOMallocData(sizeof(*d->tree)));
    const bool open = root && root->getLength() == MDR_TREE_ROOT && place && d->tree &&
                      part(&d->other, &d->digests, place) &&
                      mdr_tree_open(d->tree, &d->disk, &d->other, static_cast<const uint8_t *>(root->getBytesNoCopy()),
                                    mdr_block_hash);
    value->release();
    return open;
}

void MdrVirtualStorage::publish(const MdrPartition *partition)
{
    char name[MDR_PARTITION_NAME + 1];
    if (!spell(partition, name) || strncmp(name, prefix, sizeof(prefix) - 1)) return;
    const size_t length = strlen(name);
    if (length >= sizeof(suffix) && !strncmp(name + length - sizeof(suffix) + 1, suffix, sizeof(suffix))) return;
    if (count == DISKS) {
        IOLog("MdrVirtualStorage: no room for %s\n", name);
        broken = true;
        return;
    }
    Disk &d = disks[count];
    if (!part(&d.disk, &d.extent, partition) || !authenticate(&d, name) ||
        (!strncmp(name, writable, sizeof(writable)) && !mdr_disk_unlock(&d.disk)) ||
        !(d.device = mdr_block_open(this, loop, &d.disk, d.tree, name))) {
        IOLog("MdrVirtualStorage: %s was not published\n", name);
        if (d.tree) IOFreeData(d.tree, sizeof(*d.tree));
        d.tree = nullptr;
        broken = true;
        return;
    }
    ++count;
    IOLog("MdrVirtualStorage: published %s, %llu blocks of %u bytes, %sread-%s\n", name, d.disk.blocks,
          d.disk.unit.block_bytes, d.tree ? "with a tree, " : "", d.disk.writable ? "write" : "only");
}

bool MdrVirtualStorage::visit(void *context, const MdrPartitionTable *table, MdrTableFault fault)
{
    auto *self = static_cast<MdrVirtualStorage *>(context);
    const MdrPartition *mark = mdr_table_find(table, marking);
    if (!board && mark && mdr_disk_partition(&self->marks, &self->place, &self->ufs.queue, table, mark) &&
        mdr_disk_unlock(&self->marks)) board = self;
    self->read = true;
    if (self->file.blocks) return !board;       // The mark is all that is wanted from the units.
    if (fault) IOLog("MdrVirtualStorage: no valid partition table, fault %d\n", fault);
    for (uint32_t i = 0; i < table->count; ++i) self->publish(&table->list[i]);
    return true;    // QEMU reports a failure for the first unit that it does not have. That ends the scan.
}

// The record of Android allows its file or nothing. A disk that is missing cannot start iOS, so then it is nothing, too.
void MdrVirtualStorage::openFile()
{
    if (const MdrFileFault fault = mdr_record_take(&file, &ufs.queue, page(), table))
        mdr_record_refuse("the record of Android does not allow its file", fault);
    IOLog("MdrVirtualStorage: the file of Android has %llu blocks in %u pieces\n", file.blocks, file.count);
    if (const MdrTableFault fault = mdr_disk_table(&file, page(), table))
        mdr_record_refuse("the file of Android has no partition table", fault);
    for (uint32_t i = 0; i < table->count; ++i) publish(&table->list[i]);
    if (broken || !count) mdr_record_refuse("the file of Android lacks a disk of iOS", 0);
}

struct Mark {
    uint32_t magic, number;
};

static bool take(void *context, uint64_t offset, const uint8_t *data, uint32_t)
{
    if (!offset) memcpy(context, data, sizeof(Mark));
    return true;
}

static bool give(void *context, uint64_t offset, uint8_t *data, uint32_t bytes)
{
    bzero(data, bytes);
    if (!offset) memcpy(data, context, sizeof(Mark));
    return true;
}

IOReturn MdrVirtualStorage::mark(OSObject *owner, void *number, void *write, void *, void *)
{
    auto *self = static_cast<MdrVirtualStorage *>(owner);
    uint8_t *page = self->page();
    auto *value = static_cast<uint32_t *>(number);
    Mark mark{MARK, *value};
    uint64_t done = 0;
    if (write) return mdr_disk_write(&self->marks, 0, 1, true, page, give, &mark, &done) ? kIOReturnError : 0;
    if (mdr_disk_read(&self->marks, 0, 1, page, take, &mark, &done) || mark.magic != MARK) return kIOReturnError;
    *value = mark.number;
    return kIOReturnSuccess;
}

bool mdr_virtual_mark(uint32_t *number, bool write)
{
    return board && board->loop->runAction(MdrVirtualStorage::mark, board, number, write ? number : nullptr) ==
                        kIOReturnSuccess;
}

void MdrVirtualStorage::expired(OSObject *owner, IOTimerEventSource *source)
{
    auto *self = static_cast<MdrVirtualStorage *>(owner);
    // Extensions can be loaded from here on.
    if (!getResourceService()->getProperty("IOBSD")) {
        if (++self->attempts < ATTEMPTS) source->setTimeoutMS(RETRY_MS);
        return;
    }
    const char *reason = !mdr_block_register()     ? "no IOStorageFamily"
                         : !self->openController() ? "the controller did not start" : nullptr;
    const bool expected = mdr_record_expected();
    if (reason) IOLog("MdrVirtualStorage: %s\n", reason);
    if (reason && expected) mdr_record_refuse(reason, 0);
    if (reason) return;
    if (expected) self->openFile();
    mdr_disk_scan(&self->ufs.queue, self->page(), self->table, visit, self);
    if (!self->read) IOLog("MdrVirtualStorage: the unit could not be read\n");
    else if (!self->count) IOLog("MdrVirtualStorage: no disk of iOS\n");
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
