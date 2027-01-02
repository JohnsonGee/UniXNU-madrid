// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

#include <IOKit/IODeviceTreeSupport.h>
#include <IOKit/IOLib.h>
#include <IOKit/IOMemoryDescriptor.h>
#include <IOKit/IOPlatformExpert.h>
#include <libkern/c++/OSData.h>
#include "iokit/Record.h"

enum { READ_MS = 10000 };

// Where the record is. False without the property, or if it names something else than the room for a record.
static bool place(uint64_t *base)
{
    IORegistryEntry *chosen = IORegistryEntry::fromPath("/chosen", gIODTPlane);
    OSObject *value = chosen ? chosen->copyProperty("mdr-record") : nullptr;
    OSSafeReleaseNULL(chosen);
    auto *data = OSDynamicCast(OSData, value);
    uint64_t range[2]{};
    const bool good = data && data->getLength() == sizeof(range);
    if (good) memcpy(range, data->getBytesNoCopy(), sizeof(range));
    OSSafeReleaseNULL(value);
    *base = range[0];
    return good && range[0] && !(range[0] & (MDR_STORAGE_PAGE - 1)) && range[1] == MDR_RECORD_BYTES;
}

bool mdr_record_expected()
{
    IORegistryEntry *chosen = IORegistryEntry::fromPath("/chosen", gIODTPlane);
    const bool found = chosen && chosen->propertyExists("mdr-record");
    OSSafeReleaseNULL(chosen);
    return found;
}

// The extents that the map has, if there is one. mdr_record_open compares this with all the rest.
static uint32_t count(const uint8_t *record)
{
    MdrFileHeader head;
    memcpy(&head, record + MDR_RECORD_MAP, sizeof(head));
    return !head.count ? 1 : head.count < MDR_FILE_EXTENTS ? head.count : uint32_t(MDR_FILE_EXTENTS);
}

MdrFileFault mdr_record_take(MdrDisk *disk, MdrStorageQueue *queue, uint8_t *page, MdrPartitionTable *table)
{
    static MdrExtent *extents;
    uint64_t base = 0;
    if (extents || !place(&base)) return MDR_FILE_FORMAT;
    // XNU does not manage this memory, so nothing else has it mapped.
    IOMemoryDescriptor *memory = IOMemoryDescriptor::withPhysicalAddress(base, MDR_RECORD_BYTES, kIODirectionOut);
    IOMemoryMap *map = memory ? memory->map(kIOMapReadOnly | kIOMapWriteCombineCache) : nullptr;
    const auto *record = map ? reinterpret_cast<const uint8_t *>(map->getVirtualAddress()) : nullptr;
    const uint32_t room = record ? count(record) : 0;
    const size_t list = room * sizeof(MdrExtent), bytes = MDR_RECORD_MAP + sizeof(MdrFileHeader) + list;
    auto *copy = room ? static_cast<uint8_t *>(IOMallocData(bytes)) : nullptr;
    extents = copy ? static_cast<MdrExtent *>(IOMallocData(list)) : nullptr;
    MdrFileFault fault = MDR_FILE_FORMAT;
    if (extents) {
        memcpy(copy, record, bytes);
        fault = mdr_record_open(disk, extents, room, queue, page, table, copy, bytes);
        if (fault) {
            IOFreeData(extents, list);
            extents = nullptr;
        }
    }
    if (copy) IOFreeData(copy, bytes);
    OSSafeReleaseNULL(map);
    OSSafeReleaseNULL(memory);
    return fault;
}

void mdr_record_refuse(const char *reason, int fault)
{
    IOLog("MdrRecord: %s, fault %d. Going back to Android\n", reason, fault);
    IOSleep(READ_MS);
    PEHaltRestart(kPERestartCPU);
    panic("MdrRecord: the machine did not restart");
}
