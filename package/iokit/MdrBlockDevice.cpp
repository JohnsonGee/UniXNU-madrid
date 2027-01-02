// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

#include <IOKit/IOBSD.h>
#include <IOKit/IOLib.h>
#include <IOKit/IOMemoryDescriptor.h>
#include <IOKit/IOWorkLoop.h>
#include <IOKit/storage/IOBlockStorageDevice.h>
#include <libkern/OSKextLib.h>
#include <libkern/c++/OSIterator.h>
#include <libkern/c++/OSNumber.h>
#include <libkern/c++/OSString.h>
#include <libkern/c++/OSSymbol.h>
#include <libkern/crypto/sha2.h>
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
    MdrHashTree *tree = nullptr;       // NULL if nothing says what the disk should hold
    bool told = false;
    uint8_t *page = nullptr;
    uint64_t blocks = 0;
    uint32_t blockBytes = 0;
    bool writable = false;
    char name[MDR_PARTITION_NAME + 1] = {};

    struct Transfer {
        IOMemoryDescriptor *buffer;
        uint64_t first, blocks, done;
        bool write, durable;
    };
    static IOReturn move(OSObject *owner, void *transfer, void *, void *, void *);
    static IOReturn flush(OSObject *owner, void *, void *, void *, void *);
    static IOReturn present(OSObject *owner, void *result, void *, void *, void *);
    static IOReturn end(OSObject *owner, void *, void *, void *, void *);
    static bool store(void *buffer, uint64_t offset, const uint8_t *data, uint32_t bytes);
    static bool fetch(void *buffer, uint64_t offset, uint8_t *data, uint32_t bytes);
    static IOReturn trust(OSObject *owner, void *root, void *, void *, void *);
    friend MdrBlockDevice *mdr_block_open(IOService *, IOWorkLoop *, const MdrDisk *, MdrHashTree *, const char *);
    friend bool mdr_block_close(MdrBlockDevice **);

public:
    // Whether all that was ever read from this device matched its tree. Also gives the root of the tree.
    bool trusted(uint8_t root[MDR_TREE_ROOT]);
    bool unlocked() const { return writable; }
    uint64_t size() const { return blocks * blockBytes; }
    IOReturn doAsyncReadWrite(IOMemoryDescriptor *buffer, UInt64 block, UInt64 count,
                              IOStorageAttributes *attributes, IOStorageCompletion *completion) override;
    IOReturn reportMediaState(bool *present, bool *changed) override;
    IOReturn reportBlockSize(UInt64 *bytes) override { *bytes = blockBytes; return kIOReturnSuccess; }
    IOReturn reportMaxValidBlock(UInt64 *last) override { *last = blocks - 1; return kIOReturnSuccess; }
    IOReturn reportWriteProtection(bool *is) override { *is = !writable; return kIOReturnSuccess; }
    IOReturn reportRemovability(bool *is) override { *is = false; return kIOReturnSuccess; }
    IOReturn reportEjectability(bool *is) override { *is = false; return kIOReturnSuccess; }
    IOReturn doEjectMedia() override { return kIOReturnUnsupported; }
    IOReturn doFormatMedia(UInt64) override { return kIOReturnNotWritable; }
    UInt32 doGetFormatCapacities(UInt64 *, UInt32) const override { return 0; }
    // All of it, also for a part or a barrier. The family reports other requests, such as unmap, as unsupported.
    IOReturn doSynchronize(UInt64, UInt64, IOStorageSynchronizeOptions) override;
    char *getVendorString() override { return const_cast<char *>("Madrid"); }
    char *getProductString() override { return name; }
    char *getRevisionString() override { return const_cast<char *>("1"); }
    char *getAdditionalDeviceInfoString() override
    {
        return const_cast<char *>(writable ? "read-write" : "read-only");
    }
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

void mdr_block_hash(const void *data, size_t bytes, uint8_t digest[MDR_SHA256_BYTES])
{
    SHA256_CTX sum;
    SHA256_Init(&sum);
    SHA256_Update(&sum, data, bytes);
    SHA256_Final(digest, &sum);
}

MdrBlockDevice *mdr_block_open(IOService *provider, IOWorkLoop *loop, const MdrDisk *disk, MdrHashTree *tree,
                               const char *name)
{
    if (!registered || !provider || !loop || !mdr_disk_present(disk) || !disk->blocks || !name ||
        (tree && (tree->data != disk || disk->writable))) return nullptr;
    auto *device = new MdrBlockDevice;
    if (!device) return nullptr;
    if (!device->init(nullptr)) {
        device->release();
        return nullptr;
    }
    loop->retain();
    device->loop = loop;
    device->disk = disk;
    device->tree = tree;
    device->blocks = disk->blocks;
    device->blockBytes = disk->unit.block_bytes;
    device->writable = disk->writable;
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

bool MdrBlockDevice::fetch(void *buffer, uint64_t offset, uint8_t *data, uint32_t bytes)
{
    return static_cast<IOMemoryDescriptor *>(buffer)->readBytes(offset, data, bytes) == bytes;
}

IOReturn MdrBlockDevice::move(OSObject *owner, void *transfer, void *, void *, void *)
{
    auto *self = static_cast<MdrBlockDevice *>(owner);
    auto *t = static_cast<Transfer *>(transfer);
    switch (t->write
            ? mdr_disk_write(self->disk, t->first, t->blocks, t->durable, self->page, fetch, t->buffer, &t->done)
            : self->disk && self->tree
            ? mdr_tree_read(self->tree, t->first, t->blocks, self->page, store, t->buffer, &t->done)
            : mdr_disk_read(self->disk, t->first, t->blocks, self->page, store, t->buffer, &t->done)) {
    case MDR_DISK_DONE: return kIOReturnSuccess;
    case MDR_DISK_OUTSIDE: return kIOReturnBadArgument;
    case MDR_DISK_GONE: return kIOReturnNoMedia;
    case MDR_DISK_LOCKED: return kIOReturnNotWritable;
    case MDR_DISK_CHANGED:
        if (!self->told) IOLog("MdrBlockDevice: %s does not match its tree, block %llu or one of its digests\n",
                               self->name, t->first + t->done / self->blockBytes);
        self->told = true;
        break;
    case MDR_DISK_FAILED: break;
    }
    return kIOReturnIOError;
}

// A result other than success says that the request did not start, and the caller completes it. Otherwise the
// completion is called once, here without the gate, because it may start the next request.
IOReturn MdrBlockDevice::doAsyncReadWrite(IOMemoryDescriptor *buffer, UInt64 block, UInt64 count,
                                          IOStorageAttributes *attributes, IOStorageCompletion *completion)
{
    if (!buffer || !completion || !completion->action) return kIOReturnBadArgument;
    const bool write = buffer->getDirection() == kIODirectionOut;
    if (write ? !writable : buffer->getDirection() != kIODirectionIn) return kIOReturnNotWritable;
    if (buffer->getLength() / blockBytes < count) return kIOReturnBadArgument;  // the disk checks the range
    const bool durable = attributes && attributes->options & kIOStorageOptionForceUnitAccess;
    Transfer transfer{buffer, block, count, 0, write, durable};
    const IOReturn status = loop->runAction(move, this, &transfer);
    completion->action(completion->target, completion->parameter, status, transfer.done);
    return kIOReturnSuccess;
}

IOReturn MdrBlockDevice::flush(OSObject *owner, void *, void *, void *, void *)
{
    switch (mdr_disk_flush(static_cast<MdrBlockDevice *>(owner)->disk)) {
    case MDR_DISK_DONE: return kIOReturnSuccess;
    case MDR_DISK_GONE: return kIOReturnNoMedia;
    default: return kIOReturnIOError;
    }
}

IOReturn MdrBlockDevice::doSynchronize(UInt64, UInt64, IOStorageSynchronizeOptions)
{
    return writable ? loop->runAction(flush, this) : kIOReturnSuccess;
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

IOReturn MdrBlockDevice::trust(OSObject *owner, void *root, void *, void *, void *)
{
    auto *self = static_cast<MdrBlockDevice *>(owner);
    if (!mdr_disk_present(self->disk) || !self->tree || self->tree->changed) return kIOReturnNotPermitted;
    memcpy(root, self->tree->root, MDR_TREE_ROOT);
    return kIOReturnSuccess;
}

bool MdrBlockDevice::trusted(uint8_t root[MDR_TREE_ROOT])
{
    return loop->runAction(trust, this, root) == kIOReturnSuccess;
}

// The one medium with this property, retained. NULL if there is none or more than one.
static IOService *medium(const char *key, OSObject *value, const char *other = nullptr, OSObject *second = nullptr)
{
    OSDictionary *matching = IOService::serviceMatching("IOMedia"), *wanted = OSDictionary::withCapacity(2);
    OSIterator *found = nullptr;
    if (matching && wanted && value && wanted->setObject(key, value) &&
        (!other || (second && wanted->setObject(other, second))) && matching->setObject(gIOPropertyMatchKey, wanted))
        found = IOService::getMatchingServices(matching);
    OSSafeReleaseNULL(wanted);
    OSSafeReleaseNULL(matching);
    IOService *media = found ? OSDynamicCast(IOService, found->getNextObject()) : nullptr;
    if (media && found->getNextObject()) media = nullptr;
    if (media) media->retain();
    OSSafeReleaseNULL(found);
    return media;
}

static IOService *medium(dev_t device)
{
    OSNumber *upper = OSNumber::withNumber(major(device), 32), *lower = OSNumber::withNumber(minor(device), 32);
    IOService *media = medium(kIOBSDMajorKey, upper, kIOBSDMinorKey, lower);
    OSSafeReleaseNULL(lower);
    OSSafeReleaseNULL(upper);
    return media;
}

// Follow a volume down to the device it is stored on.
static MdrBlockDevice *store(IOService *media)
{
    for (IOService *below = media; below; below = below->getProvider())
        if (auto *device = OSDynamicCast(MdrBlockDevice, below)) return device;
    return nullptr;
}

static bool trusted(IOService *media, uint8_t root[MDR_TREE_ROOT])
{
    MdrBlockDevice *device = store(media);
    return device && device->trusted(root);
}

// The number of a medium, and its path below /dev
static bool address(IOService *media, dev_t *device, char *path, size_t size)
{
    auto *name = OSDynamicCast(OSString, media->getProperty(kIOBSDNameKey));
    auto *upper = OSDynamicCast(OSNumber, media->getProperty(kIOBSDMajorKey));
    auto *lower = OSDynamicCast(OSNumber, media->getProperty(kIOBSDMinorKey));
    if (!name || !upper || !lower || size_t(snprintf(path, size, "/dev/%s", name->getCStringNoCopy())) >= size)
        return false;
    *device = makedev(upper->unsigned32BitValue(), lower->unsigned32BitValue());
    return true;
}

// The volume with this UUID, retained, and its address. XNU asks as soon as it has mounted its root. The disks of the
// other volumes appear at about the same time, so this waits for them.
static IOService *volume(const char *uuid, dev_t *device, char *path, size_t size)
{
    enum { PAUSE_MS = 50, APPEAR_MS = 30000 };
    OSString *wanted = OSString::withCString(uuid);
    IOService *media = nullptr;
    for (unsigned waited = 0; wanted; waited += PAUSE_MS) {
        media = medium("UUID", wanted);
        if (media && address(media, device, path, size)) break;
        OSSafeReleaseNULL(media);
        if (waited >= APPEAR_MS) break;
        IOSleep(PAUSE_MS);
    }
    OSSafeReleaseNULL(wanted);
    return media;
}

// What the patches offline-owner-* of UniXNU ask before XNU takes a volume as its root or starts a program from it.
// The seal of Apple is missing in the images of an IPSW, so the tree stands for it. Each returns 1 for yes.
extern "C" {
int native_verified_block_root_authorized(dev_t device);
int native_verified_block_volume_device(const char *uuid, dev_t *device, char *path, size_t size);
int native_verified_block_manifest_sha384(dev_t device, const char *uuid, uint8_t digest[SHA384_DIGEST_LENGTH]);
int native_ram_block_volume_seed(const char *uuid, dev_t *device, char *path, size_t size, uint64_t *base,
                                 uint64_t *bytes, uint8_t *digest);
}

int native_verified_block_root_authorized(dev_t device)
{
    uint8_t root[MDR_TREE_ROOT];
    IOService *media = registered ? medium(device) : nullptr;
    const bool yes = media && trusted(media, root);
    IOLog("MdrBlockDevice: the volume on device %u,%u is %s\n", major(device), minor(device),
          yes ? "authenticated" : "not authenticated");
    OSSafeReleaseNULL(media);
    return yes;
}

int native_verified_block_volume_device(const char *uuid, dev_t *device, char *path, size_t size)
{
    uint8_t root[MDR_TREE_ROOT];
    dev_t found = 0;
    IOService *media = registered && uuid && device && path ? volume(uuid, &found, path, size) : nullptr;
    const bool yes = media && trusted(media, root);
    if (yes) *device = found;
    OSSafeReleaseNULL(media);
    return yes;
}

// Names what the volume holds. It goes into the identity of this start, see IOKitBSDInit.cpp.
int native_verified_block_manifest_sha384(dev_t device, const char *uuid, uint8_t digest[SHA384_DIGEST_LENGTH])
{
    uint8_t root[MDR_TREE_ROOT];
    IOService *media = registered && uuid && digest ? medium(device) : nullptr;
    auto *name = media ? OSDynamicCast(OSString, media->getProperty("UUID")) : nullptr;
    const bool yes = name && name->isEqualTo(uuid) && trusted(media, root);
    if (yes) {
        SHA384_CTX sum;
        SHA384_Init(&sum);
        SHA384_Update(&sum, root, sizeof(root));
        SHA384_Final(digest, &sum);
    }
    OSSafeReleaseNULL(media);
    return yes;
}

// The volume for the data of iOS. UniXNU keeps it in memory, where base and digest say what it was made from. Here it
// is on a disk and differs at every start, so they are zero. Nothing uses them.
int native_ram_block_volume_seed(const char *uuid, dev_t *device, char *path, size_t size, uint64_t *base,
                                 uint64_t *bytes, uint8_t *digest)
{
    dev_t found = 0;
    IOService *media = registered && uuid && device && path && base && bytes && digest
                           ? volume(uuid, &found, path, size) : nullptr;
    MdrBlockDevice *below = store(media);
    const bool yes = below && below->unlocked();
    if (yes) {
        *device = found;
        *base = 0;
        *bytes = below->size();
        bzero(digest, SHA256_DIGEST_LENGTH);
    }
    IOLog("MdrBlockDevice: %s\n", yes ? path : "no volume for data that can be written");
    OSSafeReleaseNULL(media);
    return yes;
}
