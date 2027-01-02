// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

#include <IOKit/IOLib.h>
#include <IOKit/IOMemoryDescriptor.h>
#include <IOKit/IOWorkLoop.h>
#include <IOKit/storage/IOBlockStorageDevice.h>
#include <libkern/OSKextLib.h>
#include <libkern/c++/OSSymbol.h>
#include "iokit/BlockDevice.h"

static const OSMetaClass *storageClass;  // IOBlockStorageDevice of the extension

// The superclass is the public one of IOStorageFamily, compiled into this kernel. The kernel is linked before the
// extension has an address. The metaclass says that it is derived from the class of the extension, so that
// IOBlockStorageDriver matches the device and can cast it.
#undef OSDefineMetaClassAndAbstractStructors
#define OSDefineMetaClassAndAbstractStructors(Class, Super) \
    OSDefineMetaClassWithInit(Class, Super, ) \
    OSDefineAbstractStructors(Class, Super) \
    OSDefineOperatorMethods(Class) \
    Class::MetaClass::MetaClass() : OSMetaClass("MdrBlockStorageDevice", storageClass, sizeof(Class)) {}
#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Wdeprecated-declarations"  // it calls a function of its own that is
#include <IOKit/storage/IOBlockStorageDevice.cpp>
#pragma clang diagnostic pop
#undef super

class MdrBlockDevice : public IOBlockStorageDevice {
    OSDeclareDefaultStructors(MdrBlockDevice)

    IOWorkLoop *loop = nullptr;
    const MdrDisk *disk = nullptr;     // NULL once it has ended. Changes under the gate.
    uint8_t *page = nullptr;
    uint64_t blocks = 0;
    uint32_t blockBytes = 0;
    char name[MDR_PARTITION_NAME + 1] = {};

    struct Transfer {
        IOMemoryDescriptor *buffer;
        uint64_t first, blocks, done;
    };
    static IOReturn read(OSObject *owner, void *transfer, void *, void *, void *);
    static IOReturn present(OSObject *owner, void *result, void *, void *, void *);
    static IOReturn end(OSObject *owner, void *, void *, void *, void *);
    static bool store(void *buffer, uint64_t offset, const uint8_t *data, uint32_t bytes);
    friend MdrBlockDevice *mdr_block_open(IOService *, IOWorkLoop *, const MdrDisk *, const char *);
    friend bool mdr_block_close(MdrBlockDevice **);

public:
    IOReturn doAsyncReadWrite(IOMemoryDescriptor *buffer, UInt64 block, UInt64 count, IOStorageAttributes *,
                              IOStorageCompletion *completion) override;
    IOReturn reportMediaState(bool *present, bool *changed) override;
    IOReturn reportBlockSize(UInt64 *bytes) override { *bytes = blockBytes; return kIOReturnSuccess; }
    IOReturn reportMaxValidBlock(UInt64 *last) override { *last = blocks - 1; return kIOReturnSuccess; }
    IOReturn reportWriteProtection(bool *is) override { *is = true; return kIOReturnSuccess; }
    IOReturn reportRemovability(bool *is) override { *is = false; return kIOReturnSuccess; }
    IOReturn reportEjectability(bool *is) override { *is = false; return kIOReturnSuccess; }
    IOReturn doEjectMedia() override { return kIOReturnUnsupported; }
    IOReturn doFormatMedia(UInt64) override { return kIOReturnNotWritable; }
    UInt32 doGetFormatCapacities(UInt64 *, UInt32) const override { return 0; }
    // Nothing was written that could be waiting. The family reports other requests, such as unmap, as unsupported.
    IOReturn doSynchronize(UInt64, UInt64, IOStorageSynchronizeOptions) override { return kIOReturnSuccess; }
    char *getVendorString() override { return const_cast<char *>("Madrid"); }
    char *getProductString() override { return name; }
    char *getRevisionString() override { return const_cast<char *>("1"); }
    char *getAdditionalDeviceInfoString() override { return const_cast<char *>("read-only"); }
};

// The superclass is available by name only after the extension has registered it. So this unit must not
// have an automatic initializer, as with MdrDigitizer.cpp.
extern "C" {
extern kmod_info_t g_kernel_kmod_info;
void mdr_block_init() __asm__("__GLOBAL__sub_I_MdrBlockDevice.cpp");
}
static bool initialized, registered;

MdrBlockDevice::MetaClass MdrBlockDevice::gMetaClass;
const OSMetaClass *const MdrBlockDevice::metaClass = &gMetaClass;
MdrBlockDevice::MetaClass::MetaClass() : OSMetaClass("MdrBlockDevice", &IOBlockStorageDevice::gMetaClass, sizeof(MdrBlockDevice)) {}
const OSMetaClass *MdrBlockDevice::getMetaClass() const { return &gMetaClass; }
MdrBlockDevice::MdrBlockDevice(const OSMetaClass *meta) : IOBlockStorageDevice(meta) {}
OSDefineDefaultStructors(MdrBlockDevice, IOBlockStorageDevice)

MdrBlockDevice::~MdrBlockDevice()
{
    if (page) IOFreeData(page, MDR_STORAGE_PAGE);
    OSSafeReleaseNULL(loop);
}

bool mdr_block_register()
{
    // The owner of the link serializes this. A failed postModLoad cannot be retried: it would construct the
    // same global metaclass twice.
    if (initialized) return registered;
    if (!IOService::metaClass || IOService::metaClass->getClassSize() != sizeof(IOService) ||
        OSKextLoadKextWithIdentifier("com.apple.iokit.IOStorageFamily") != kOSReturnSuccess) return false;
    const OSSymbol *wanted = OSSymbol::withCString("IOBlockStorageDevice");
    if (!wanted) return false;
    storageClass = OSMetaClass::getMetaClassWithName(wanted);
    wanted->release();
    if (!storageClass || storageClass->getClassSize() != sizeof(IOBlockStorageDevice)) return false;
    void *handle = OSMetaClass::preModLoad(g_kernel_kmod_info.name);
    if (!handle) return false;
    initialized = true;
    mdr_block_init();
    registered = OSMetaClass::postModLoad(handle) == kOSReturnSuccess;
    return registered;
}

MdrBlockDevice *mdr_block_open(IOService *provider, IOWorkLoop *loop, const MdrDisk *disk, const char *name)
{
    if (!registered || !provider || !loop || !mdr_disk_present(disk) || !disk->blocks || !name) return nullptr;
    auto *device = new MdrBlockDevice;
    if (!device) return nullptr;
    if (!device->init(nullptr)) {
        device->release();
        return nullptr;
    }
    loop->retain();
    device->loop = loop;
    device->disk = disk;
    device->blocks = disk->blocks;
    device->blockBytes = disk->unit.block_bytes;
    strlcpy(device->name, name, sizeof(device->name));
    device->page = static_cast<uint8_t *>(IOMallocData(MDR_STORAGE_PAGE));
    if (device->page && device->attach(provider)) {
        if (device->start(provider)) {
            device->registerService();
            return device;
        }
        device->detach(provider);
    }
    device->release();
    return nullptr;
}

bool MdrBlockDevice::store(void *buffer, uint64_t offset, const uint8_t *data, uint32_t bytes)
{
    return static_cast<IOMemoryDescriptor *>(buffer)->writeBytes(offset, data, bytes) == bytes;
}

IOReturn MdrBlockDevice::read(OSObject *owner, void *transfer, void *, void *, void *)
{
    auto *self = static_cast<MdrBlockDevice *>(owner);
    auto *t = static_cast<Transfer *>(transfer);
    switch (mdr_disk_read(self->disk, t->first, t->blocks, self->page, store, t->buffer, &t->done)) {
    case MDR_DISK_DONE: return kIOReturnSuccess;
    case MDR_DISK_OUTSIDE: return kIOReturnBadArgument;
    case MDR_DISK_GONE: return kIOReturnNoMedia;
    case MDR_DISK_FAILED: break;
    }
    return kIOReturnIOError;
}

// A result other than success says that the request did not start, and the caller completes it. Otherwise the
// completion is called once, here without the gate, because it may start the next request.
IOReturn MdrBlockDevice::doAsyncReadWrite(IOMemoryDescriptor *buffer, UInt64 block, UInt64 count,
                                          IOStorageAttributes *, IOStorageCompletion *completion)
{
    if (!buffer || !completion || !completion->action) return kIOReturnBadArgument;
    if (buffer->getDirection() != kIODirectionIn) return kIOReturnNotWritable;
    if (buffer->getLength() / blockBytes < count) return kIOReturnBadArgument;  // the disk checks the range
    Transfer transfer{buffer, block, count, 0};
    const IOReturn status = loop->runAction(read, this, &transfer);
    completion->action(completion->target, completion->parameter, status, transfer.done);
    return kIOReturnSuccess;
}

IOReturn MdrBlockDevice::present(OSObject *owner, void *result, void *, void *, void *)
{
    *static_cast<bool *>(result) = mdr_disk_present(static_cast<MdrBlockDevice *>(owner)->disk);
    return kIOReturnSuccess;
}

IOReturn MdrBlockDevice::reportMediaState(bool *is, bool *changed)
{
    if (changed) *changed = false;
    return loop->runAction(present, this, is);
}

IOReturn MdrBlockDevice::end(OSObject *owner, void *, void *, void *, void *)
{
    static_cast<MdrBlockDevice *>(owner)->disk = nullptr;
    return kIOReturnSuccess;
}

bool mdr_block_close(MdrBlockDevice **slot)
{
    if (!slot) return false;
    MdrBlockDevice *device = *slot;
    if (!device) return true;
    // Waits for the request that runs. From here on nothing uses the disk.
    if (device->loop->runAction(MdrBlockDevice::end, device) != kIOReturnSuccess ||
        !device->terminate(kIOServiceRequired)) return false;
    *slot = nullptr;
    device->release();
    return true;
}
