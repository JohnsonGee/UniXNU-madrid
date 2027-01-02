// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Run iokit/MdrBlockDevice.cpp with the real disk, table and queue code between a made-up device and a small
// IOKit. The consumer keeps to the rules that IOBlockStorageDriver of IOStorageFamily 337.100.1 follows.
#include <atomic>
#include <cassert>
#include <cstdarg>
#include <cstdio>
#include <cstring>
#include <functional>
#include <map>
#include <memory>
#include <mutex>
#include <string>
#include <thread>
#include <vector>
#include "iokit/BlockDevice.h"

enum Fault { None, Load, Lookup, Size, Pre, Post, Init, Page, Attach, Start, Gate, Terminate, Short };
static Fault fault;
static std::atomic<int> live;
static int loads, initializers, published, attached, pages;

using IOReturn = int;
using IOOptionBits = unsigned;
using IOByteCount = uint64_t;
using UInt64 = uint64_t;
using UInt32 = uint32_t;
enum { kOSReturnSuccess, kIOReturnBadArgument, kIOReturnNotWritable, kIOReturnUnsupported, kIOReturnNoMedia,
       kIOReturnIOError, kIOReturnNotReady, kIOReturnNotPermitted, kIODirectionIn, kIODirectionOut, kIODirectionInOut,
       kIOServiceRequired };
constexpr int kIOReturnSuccess = 0;

struct OSMetaClass;
struct Object {
    virtual const OSMetaClass *getMetaClass() const { return nullptr; }
    mutable std::atomic<int> references{1};
    Object() { ++live; }
    virtual ~Object() { --live; }
    void retain() const { ++references; }
    void release() const { if (!--references) delete this; }
};
using OSObject = Object;
#define OSSafeReleaseNULL(p) do { if (p) (p)->release(); (p) = nullptr; } while (0)
struct kmod_info_t { const char *name; };
extern "C" { kmod_info_t g_kernel_kmod_info{"kernel"}; }
static int OSKextLoadKextWithIdentifier(const char *name) {
    assert(!strcmp(name, "com.apple.iokit.IOStorageFamily"));
    ++loads;
    return fault == Load;
}
struct OSSymbol;
struct OSMetaClass {
    const char *name;
    const OSMetaClass *above;
    size_t bytes;
    OSMetaClass(const char *name, const OSMetaClass *above, size_t n) : name(name), above(above), bytes(n) {}
    size_t getClassSize() const { return bytes; }
    static const OSMetaClass *getMetaClassWithName(const OSSymbol *);
    static void *preModLoad(const char *name) {
        assert(!strcmp(name, "kernel"));
        return fault == Pre ? nullptr : &loads;
    }
    static int postModLoad(void *handle) {
        assert(handle == &loads && initializers == 1);
        return fault == Post;
    }
};
#define KIND(T) \
    static inline const OSMetaClass kind{#T, nullptr, 0}; \
    static constexpr const OSMetaClass *metaClass = &kind; \
    const OSMetaClass *getMetaClass() const override { return &kind; }
struct OSString : Object {
    KIND(OSString)
    std::string text;
    explicit OSString(const char *text = "") : text(text) {}
    static OSString *withCString(const char *text) { return new OSString(text); }
    bool isEqualTo(const char *other) const { return text == other; }
    const char *getCStringNoCopy() const { return text.c_str(); }
};
struct OSSymbol : OSString {
    using OSString::OSString;
    static const OSSymbol *withCString(const char *text) { return new OSSymbol(text); }
};
struct OSNumber : Object {
    KIND(OSNumber)
    uint64_t value;
    explicit OSNumber(uint64_t value) : value(value) {}
    static OSNumber *withNumber(uint64_t value, unsigned) { return new OSNumber(value); }
    uint32_t unsigned32BitValue() const { return uint32_t(value); }
};
struct OSDictionary : Object {
    KIND(OSDictionary)
    std::map<std::string, OSObject *> items;
    static OSDictionary *withCapacity(unsigned) { return new OSDictionary; }
    bool setObject(const char *key, OSObject *value) {
        assert(value && !items.count(key));
        value->retain();
        items[key] = value;
        return true;
    }
    bool setObject(const OSSymbol *key, OSObject *value) { return setObject(key->getCStringNoCopy(), value); }
    OSObject *getObject(const char *key) const { return items.count(key) ? items.at(key) : nullptr; }
    ~OSDictionary() override { for (auto &item : items) item.second->release(); }
};
struct OSIterator : Object {
    std::vector<OSObject *> found;
    size_t at = 0;
    OSObject *getNextObject() { return at < found.size() ? found[at++] : nullptr; }
    ~OSIterator() override { for (OSObject *item : found) item->release(); }
};
static const Object *cast(const OSMetaClass *wanted, const Object *object) {
    const OSMetaClass *is = object ? object->getMetaClass() : nullptr;
    while (is && is != wanted) is = is->above;
    return is ? object : nullptr;
}
#define OSDynamicCast(T, p) static_cast<T *>(const_cast<Object *>(cast(T::metaClass, p)))
static OSSymbol matchKey("IOPropertyMatch");
static const OSSymbol *gIOPropertyMatchKey = &matchKey;
#define kIOBSDNameKey "BSD Name"
#define kIOBSDMajorKey "BSD Major"
#define kIOBSDMinorKey "BSD Minor"
static std::vector<std::string> printed;
static void IOLog(const char *format, ...) {
    char line[256];
    va_list list;
    va_start(list, format);
    vsnprintf(line, sizeof(line), format, list);
    va_end(list);
    printed.push_back(line);
}
static unsigned slept;                       // milliseconds
static std::function<void()> asleep = [] {};  // what happens meanwhile
static void IOSleep(unsigned ms) {
    slept += ms;
    asleep();
}
// The functions of XNU. The second one is not SHA-384, only as long.
struct SHA256_CTX { MdrSha256 sum; };
struct SHA384_CTX { MdrSha256 sum; };
enum { SHA256_DIGEST_LENGTH = 32, SHA384_DIGEST_LENGTH = 48 };
static void SHA256_Init(SHA256_CTX *c) { mdr_sha256_start(&c->sum); }
static void SHA256_Update(SHA256_CTX *c, const void *data, size_t bytes) { mdr_sha256_add(&c->sum, data, bytes); }
static void SHA256_Final(uint8_t *digest, SHA256_CTX *c) { mdr_sha256_end(&c->sum, digest); }
static void SHA384_Init(SHA384_CTX *c) { mdr_sha256_start(&c->sum); }
static void SHA384_Update(SHA384_CTX *c, const void *data, size_t bytes) { mdr_sha256_add(&c->sum, data, bytes); }
static void SHA384_Final(uint8_t *digest, SHA384_CTX *c) {
    memset(digest, 0x38, SHA384_DIGEST_LENGTH);
    mdr_sha256_end(&c->sum, digest);
}
#define OSDeclareDefaultStructors(T) \
    public: struct MetaClass : OSMetaClass { MetaClass(); }; static MetaClass gMetaClass; \
    static const OSMetaClass *const metaClass; const OSMetaClass *getMetaClass() const override; \
    T(); explicit T(const OSMetaClass *); ~T() override; private:
#define OSDefineDefaultStructors(T, Base) T::T() : Base(&gMetaClass) {}
#define OSDefineMetaClassWithInit(T, Base, init) T::MetaClass T::gMetaClass;
#define OSDefineAbstractStructors(T, Base)
#define OSDefineOperatorMethods(T)

static void *IOMallocData(size_t bytes) {
    if (fault == Page) return nullptr;
    ++pages;
    return new uint8_t[bytes];
}
static void IOFreeData(void *data, size_t) {
    --pages;
    delete[] static_cast<uint8_t *>(data);
}
static size_t copy(char *to, const char *from, size_t n) {
    std::snprintf(to, n, "%s", from);
    return strlen(from);
}
#define strlcpy copy  // newer C libraries have one

class IOWorkLoop : public Object {
public:
    std::recursive_mutex gate;
    std::atomic<std::thread::id> holder{};
    using Action = IOReturn (*)(OSObject *, void *, void *, void *, void *);
    IOReturn runAction(Action action, OSObject *target, void *a = nullptr, void *b = nullptr, void *c = nullptr,
                       void *d = nullptr) {
        if (fault == Gate) return kIOReturnNotReady;
        std::lock_guard hold(gate);
        holder = std::this_thread::get_id();
        const IOReturn result = action(target, a, b, c, d);
        holder = std::thread::id();
        return result;
    }
    bool held() const { return holder == std::this_thread::get_id(); }
};
struct IOMemoryDescriptor : Object {
    std::vector<uint8_t> data;
    int direction = kIODirectionIn;
    uint64_t getLength() const { return data.size(); }
    int getDirection() const { return direction; }
    IOByteCount writeBytes(IOByteCount offset, const void *bytes, IOByteCount size) {
        assert(direction == kIODirectionIn && offset + size <= data.size());
        memcpy(data.data() + offset, bytes, size);
        return fault == Short ? size - 1 : size;
    }
    IOByteCount readBytes(IOByteCount offset, void *bytes, IOByteCount size) {
        assert(direction == kIODirectionOut && offset + size <= data.size());
        memcpy(bytes, data.data() + offset, size);
        return fault == Short ? size - 1 : size;
    }
};
class IOService : public Object {
public:
    static const OSMetaClass *metaClass;
    const OSMetaClass *getMetaClass() const override { return metaClass; }
    IOService *parent = nullptr;
    bool inactive = false;
    OSDictionary *properties = nullptr;
    ~IOService() override { OSSafeReleaseNULL(properties); }
    IOService *getProvider() const { return parent; }
    OSObject *getProperty(const char *key) const { return properties ? properties->getObject(key) : nullptr; }
    static OSDictionary *serviceMatching(const char *name);
    static OSIterator *getMatchingServices(OSDictionary *matching);
    virtual bool init(void *) { return fault != Init; }
    bool attach(IOService *p) {
        assert(p && !parent);
        if (fault == Attach) return false;
        ++attached;
        parent = p;
        return true;
    }
    void detach(IOService *p) {
        assert(p && p == parent);
        parent = nullptr;
        --attached;
    }
    virtual bool start(IOService *p) {
        assert(p == parent);
        return fault != Start;
    }
    void registerService() { ++published; }
    bool terminate(IOOptionBits options) {
        assert(options == kIOServiceRequired);
        if (fault == Terminate) return false;
        if (inactive) return true;
        inactive = true;
        detach(parent);
        --published;
        return true;
    }
};
static OSMetaClass service("IOService", nullptr, sizeof(IOService));
const OSMetaClass *IOService::metaClass = &service;

// The media of all volumes. The class IOMedia is the only one that is looked for.
static std::vector<IOService *> media;
OSDictionary *IOService::serviceMatching(const char *name) {
    assert(!strcmp(name, "IOMedia"));
    return OSDictionary::withCapacity(1);
}
static bool same(const OSObject *a, const OSObject *b) {
    if (cast(OSString::metaClass, a) && cast(OSString::metaClass, b))
        return static_cast<const OSString *>(a)->text == static_cast<const OSString *>(b)->text;
    return cast(OSNumber::metaClass, a) && cast(OSNumber::metaClass, b) &&
           static_cast<const OSNumber *>(a)->value == static_cast<const OSNumber *>(b)->value;
}
OSIterator *IOService::getMatchingServices(OSDictionary *matching) {
    auto *wanted = OSDynamicCast(OSDictionary, matching->getObject("IOPropertyMatch"));
    assert(wanted && !wanted->items.empty());
    auto *result = new OSIterator;
    for (IOService *medium : media) {
        bool all = true;
        for (auto &item : wanted->items) all = all && same(medium->getProperty(item.first.c_str()), item.second);
        if (!all) continue;
        medium->retain();
        result->found.push_back(medium);
    }
    return result;
}

using IOStorageSynchronizeOptions = unsigned;
enum { kIOStorageOptionForceUnitAccess = 1 };
struct IOStorageAttributes { unsigned options; };
struct IOStorageCompletion {
    void *target;
    void (*action)(void *target, void *parameter, IOReturn status, UInt64 bytes);
    void *parameter;
};
// The pure functions of the class for iOS
struct IOBlockStorageDevice : IOService {
    struct MetaClass : OSMetaClass { MetaClass(); };
    static MetaClass gMetaClass;
    explicit IOBlockStorageDevice(const OSMetaClass *) {}
    virtual IOReturn doEjectMedia() = 0;
    virtual IOReturn doFormatMedia(UInt64) = 0;
    virtual UInt32 doGetFormatCapacities(UInt64 *, UInt32) const = 0;
    virtual char *getVendorString() = 0;
    virtual char *getProductString() = 0;
    virtual char *getRevisionString() = 0;
    virtual char *getAdditionalDeviceInfoString() = 0;
    virtual IOReturn reportBlockSize(UInt64 *) = 0;
    virtual IOReturn reportEjectability(bool *) = 0;
    virtual IOReturn reportMaxValidBlock(UInt64 *) = 0;
    virtual IOReturn reportMediaState(bool *, bool * = nullptr) = 0;
    virtual IOReturn reportRemovability(bool *) = 0;
    virtual IOReturn reportWriteProtection(bool *) = 0;
    virtual IOReturn doAsyncReadWrite(IOMemoryDescriptor *, UInt64, UInt64, IOStorageAttributes *,
                                      IOStorageCompletion *) = 0;
    virtual IOReturn doSynchronize(UInt64, UInt64, IOStorageSynchronizeOptions = 0) { return kIOReturnUnsupported; }
};
const OSMetaClass *OSMetaClass::getMetaClassWithName(const OSSymbol *name) {
    assert(name->text == "IOBlockStorageDevice");
    static OSMetaClass storage("IOBlockStorageDevice", &service, 0);
    storage.bytes = sizeof(IOBlockStorageDevice) + (fault == Size);
    return fault == Lookup ? nullptr : &storage;
}

// As in XNU, whatever the C library has
#undef major
#undef minor
#undef makedev
#define dev_t int
#define major(device) int(unsigned(device) >> 24 & 0xff)
#define minor(device) int((device) & 0xffffff)
#define makedev(upper, lower) int((upper) << 24 | (lower))
#include "iokit/MdrBlockDevice.cpp"

extern "C" void mdr_block_init() {
    assert(storageClass && storageClass->getClassSize() == sizeof(IOBlockStorageDevice));
    // The kernel runs the constructors only here, in this order.
    auto *below = new (&IOBlockStorageDevice::gMetaClass) IOBlockStorageDevice::MetaClass;
    auto *own = new (&MdrBlockDevice::gMetaClass) MdrBlockDevice::MetaClass;
    assert(below->above == storageClass && below->bytes == sizeof(IOBlockStorageDevice));
    assert(!strcmp(below->name, "MdrBlockStorageDevice") && own->above == below && !strcmp(own->name, "MdrBlockDevice"));
    ++initializers;
}

// The device, from the images that the test wrote
struct Unit {
    unsigned number;
    uint32_t blockBytes;
    std::vector<uint8_t> data;
};
static std::vector<Unit> units;
static std::atomic<unsigned> reads;
static unsigned writes, durable, flushes;
static bool broken;
static IOWorkLoop *loop;
static const Unit *find(unsigned number) {
    for (const Unit &u : units) if (u.number == number) return &u;
    return nullptr;
}
static uint64_t measure(unsigned number, uint32_t *bytes) {
    const Unit *u = find(number);
    *bytes = u ? u->blockBytes : 0x525;  // illegal request, no such unit
    return u ? u->data.size() / u->blockBytes : 0;
}
static bool fetch(unsigned number, uint64_t first, uint32_t count, uint8_t *out) {
    assert(loop->held());  // the gate is what keeps requests apart
    ++reads;
    const Unit *u = find(number);
    assert(u && (first + count) * u->blockBytes <= u->data.size());
    memcpy(out, u->data.data() + first * u->blockBytes, size_t(count) * u->blockBytes);
    return !broken;
}
static bool put(unsigned number, uint64_t first, uint32_t count, const uint8_t *data, bool stored) {
    assert(loop->held());
    if (!count) return ++flushes, !broken;
    ++writes;
    durable += stored;
    for (Unit &u : units)
        if (u.number == number && !broken) memcpy(u.data.data() + first * u.blockBytes, data, count * u.blockBytes);
    return !broken;
}
extern "C" void test_storage_writes(bool (*)(unsigned, uint64_t, uint32_t, const uint8_t *, bool));
extern "C" MdrStorageQueue *test_storage(uint64_t (*)(unsigned, uint32_t *),
                                         bool (*)(unsigned, uint64_t, uint32_t, uint8_t *));

struct Done {
    unsigned calls = 0;
    IOReturn status = -1;
    UInt64 bytes = 0;
};
static void finished(void *target, void *parameter, IOReturn status, UInt64 bytes) {
    assert(parameter == &units && !loop->held());  // the next request may start here
    auto *done = static_cast<Done *>(target);
    ++done->calls;
    done->status = status;
    done->bytes = bytes;
}
// One request as IOBlockStorageDriver makes it. It completes what did not start, so the device must not.
static Done request(MdrBlockDevice *device, uint64_t block, uint64_t count, std::vector<uint8_t> &out,
                    int direction = kIODirectionIn, IOStorageAttributes *attributes = nullptr) {
    Done done;
    IOMemoryDescriptor buffer;
    buffer.data = std::move(out);
    buffer.direction = direction;
    IOStorageCompletion completion{&done, finished, &units};
    if (const IOReturn status = device->doAsyncReadWrite(&buffer, block, count, attributes, &completion)) {
        assert(!done.calls);
        finished(&done, &units, status, 0);
    }
    assert(done.calls == 1);
    out = std::move(buffer.data);
    return done;
}

struct Partition {
    std::string name;
    MdrDisk disk;
    MdrExtent extent;
    const uint8_t *data;
    MdrBlockDevice *device;
};
static std::vector<Partition *> partitions;
static MdrStorageQueue *queue;
static bool collect(void *, const MdrPartitionTable *table, MdrTableFault problem) {
    assert(!problem == (table->unit.number != 4));
    for (uint32_t i = 0; i < table->count; ++i) {
        const MdrPartition &p = table->list[i];
        auto *found = new Partition{};
        for (unsigned at = 0; at < MDR_PARTITION_NAME && p.name[at]; ++at) found->name += char(p.name[at]);
        assert(mdr_disk_partition(&found->disk, &found->extent, queue, table, &p));
        found->data = find(table->unit.number)->data.data() + p.first * table->unit.block_bytes;
        partitions.push_back(found);
    }
    return true;
}
static void scan() {
    for (Partition *p : partitions) delete p;
    partitions.clear();
    static uint8_t page[MDR_STORAGE_PAGE];
    static MdrPartitionTable table;
    assert(loop->runAction([](OSObject *, void *, void *, void *, void *) -> IOReturn {
        return !mdr_disk_scan(queue, page, &table, collect, nullptr);
    }, loop) == 0);
}
static MdrBlockDevice *open(IOService *provider, Partition *p, MdrHashTree *tree = nullptr) {
    return mdr_block_open(provider, loop, &p->disk, tree, p->name.c_str());
}

static void registration(bool failPost) {
    IOService provider;
    assert(!open(&provider, partitions[0]));
    service.bytes = sizeof(IOService) + 1;  // another XNU than the headers
    assert(!mdr_block_register() && !loads);
    service.bytes = sizeof(IOService);
    for (Fault f : {Load, Lookup, Size, Pre}) {
        fault = f;
        assert(!mdr_block_register() && !initializers);
    }
    fault = failPost ? Post : None;
    assert(mdr_block_register() == !failPost);
    fault = None;
    assert(mdr_block_register() == !failPost && loads == 5 && initializers == 1);
    assert(live == 3);  // the provider, the loop and a key
    if (failPost) {
        assert(!open(&provider, partitions[0]));
        int device = 0;
        uint8_t digest[SHA384_DIGEST_LENGTH];
        char path[32];
        assert(!native_verified_block_root_authorized(0) && printed.size() == 1);
        assert(!native_verified_block_volume_device("x", &device, path, sizeof(path)));
        assert(!native_verified_block_manifest_sha384(0, "x", digest));
        printed.clear();
    }
}

static void opening() {
    IOService provider;
    Partition &p = *partitions[0];
    const int before = live;
    assert(!mdr_block_open(nullptr, loop, &p.disk, nullptr, "x") &&
           !mdr_block_open(&provider, nullptr, &p.disk, nullptr, "x") &&
           !mdr_block_open(&provider, loop, nullptr, nullptr, "x") &&
           !mdr_block_open(&provider, loop, &p.disk, nullptr, nullptr));
    MdrDisk empty = p.disk;
    empty.blocks = 0;
    assert(!mdr_block_open(&provider, loop, &empty, nullptr, "x"));
    for (Fault f : {Init, Page, Attach, Start}) {
        fault = f;
        assert(!open(&provider, &p) && live == before && !attached && !published && !pages && loop->references == 1);
    }
    fault = None;
    auto *device = mdr_block_open(&provider, loop, &p.disk, nullptr, std::string(50, 'n').c_str());
    assert(device && device->getProductString() == std::string(36, 'n'));
    assert(mdr_block_close(&device) && live == before && !pages);
}

static void describe(Partition &p) {
    IOBlockStorageDevice *d = p.device;  // as the driver of the family sees it
    UInt64 size = 0, last = 0;
    bool present = false, changed = true, flag = false;
    assert(!d->reportMediaState(&present, &changed) && present && !changed && !d->reportMediaState(&present));
    assert(!d->reportBlockSize(&size) && size == p.disk.unit.block_bytes);
    assert(!d->reportMaxValidBlock(&last) && last + 1 == p.extent.blocks);
    assert(!d->reportWriteProtection(&flag) && flag);
    assert(!d->reportRemovability(&flag) && !flag);
    flag = true;
    assert(!d->reportEjectability(&flag) && !flag);
    assert(d->getProductString() == p.name && *d->getVendorString() && *d->getRevisionString() &&
           *d->getAdditionalDeviceInfoString());
    assert(d->doFormatMedia(1) && d->doEjectMedia() && !d->doGetFormatCapacities(nullptr, 0) && !d->doSynchronize(0, 0));
}

static void reading(Partition &p) {
    const uint32_t size = p.disk.unit.block_bytes;
    const uint64_t blocks = p.extent.blocks;
    for (uint64_t i = 0; i < blocks; ++i) {
        std::vector<uint8_t> out(size);
        const Done done = request(p.device, i, 1, out);
        assert(!done.status && done.bytes == size && !memcmp(out.data(), p.data + i * size, size));
    }
    std::vector<uint8_t> out(blocks * size);
    const Done done = request(p.device, 0, blocks, out);
    assert(!done.status && done.bytes == out.size() && !memcmp(out.data(), p.data, out.size()));
}

static void refusals(Partition &p) {
    MdrBlockDevice *d = p.device;
    const uint32_t size = p.disk.unit.block_bytes;
    const uint64_t blocks = p.extent.blocks;
    const unsigned before = reads;
    std::vector<uint8_t> out(4 * size, 0x5a), same = out;
    for (int direction : {kIODirectionOut, kIODirectionInOut})
        assert(request(d, 0, 4, out, direction).status == kIOReturnNotWritable);
    const uint64_t wrong[][2] = {{0, 0}, {blocks, 1}, {blocks - 1, 2}, {~0ull, 1}, {1, ~0ull}, {0, 5}, {0, 1ull << 60}};
    for (const auto &range : wrong) assert(request(d, range[0], range[1], out).status == kIOReturnBadArgument);
    IOMemoryDescriptor buffer;
    buffer.data.resize(size);
    Done done;
    IOStorageCompletion completion{&done, nullptr, &units};
    assert(d->doAsyncReadWrite(&buffer, 0, 1, nullptr, &completion) == kIOReturnBadArgument);
    assert(d->doAsyncReadWrite(&buffer, 0, 1, nullptr, nullptr) == kIOReturnBadArgument);
    completion.action = finished;
    assert(d->doAsyncReadWrite(nullptr, 0, 1, nullptr, &completion) == kIOReturnBadArgument);
    assert(!done.calls && reads == before && out == same);
    // Requests that start and fail
    broken = true;
    assert(request(d, 0, 4, out).status == kIOReturnIOError && reads == before + 1);
    broken = false;
    fault = Short;
    assert(request(d, 0, 4, out).status == kIOReturnIOError);
    fault = Gate;
    assert(request(d, 0, 4, out).status == kIOReturnNotReady);
    fault = None;
    assert(!request(d, 0, 4, out).status && !memcmp(out.data(), p.data, out.size()));
}

static bool present(IOBlockStorageDevice *device) {
    bool is = false;
    assert(!device->reportMediaState(&is));
    return is;
}

static void run() {
    IOService provider;
    for (Partition *p : partitions) assert((p->device = open(&provider, p)));
    assert(published == int(partitions.size()) && attached == published);
    for (Partition *p : partitions) {
        describe(*p);
        reading(*p);
        refusals(*p);
    }
    // Clients of all disks at once. fetch and the queue of the fixture fail if two requests overlap.
    std::vector<std::thread> clients;
    for (Partition *p : partitions) clients.emplace_back([p] { reading(*p); });
    for (std::thread &client : clients) client.join();

    // A client keeps its device while the disk ends. The disk may go away at once.
    Partition &first = *partitions[0];
    MdrBlockDevice *kept = first.device;
    kept->retain();
    std::vector<uint8_t> out(first.disk.unit.block_bytes);
    fault = Terminate;
    assert(!mdr_block_close(&first.device) && first.device == kept);
    fault = Gate;
    assert(!mdr_block_close(&first.device) && first.device == kept);
    fault = None;
    unsigned before = reads;
    assert(request(kept, 0, 1, out).status == kIOReturnNoMedia);
    assert(mdr_block_close(&first.device) && !first.device && mdr_block_close(&first.device) &&
           !mdr_block_close(nullptr));
    memset(static_cast<void *>(&first.disk), 0xa5, sizeof(first.disk));
    assert(request(kept, 0, 1, out).status == kIOReturnNoMedia && !present(kept));
    assert(reads == before);
    kept->release();

    // The link starts again. Devices of the last one see no media, and new ones read.
    Partition &second = *partitions[1];
    assert(!request(second.device, 0, 1, out = std::vector<uint8_t>(second.disk.unit.block_bytes)).status);
    queue = test_storage(measure, fetch);
    before = reads;
    assert(request(second.device, 0, 1, out).status == kIOReturnNoMedia && reads == before);
    assert(!present(second.device) && !open(&provider, &second));
    for (Partition *p : partitions) assert(mdr_block_close(&p->device));
    scan();
    for (Partition *p : partitions) {
        assert((p->device = open(&provider, p)));
        reading(*p);
        // IOKit can end the service on its own.
        if (p == partitions[0]) assert(p->device->terminate(kIOServiceRequired));
        assert(mdr_block_close(&p->device));
    }
    assert(!published && !attached && !pages);
}

static void set(IOService &at, const char *key, OSObject *value) {
    if (!at.properties) at.properties = OSDictionary::withCapacity(0);
    assert(at.properties->setObject(key, value));
    value->release();
}

// A volume of APFS: the device, its medium, the container and the medium of the volume.
struct Volume {
    IOService whole, container, medium;
    Volume(MdrBlockDevice *device, const char *uuid, int lower, const char *name) {
        whole.parent = device;
        container.parent = &whole;
        medium.parent = &container;
        set(medium, "UUID", OSString::withCString(uuid));
        set(medium, kIOBSDMajorKey, OSNumber::withNumber(14, 32));
        set(medium, kIOBSDMinorKey, OSNumber::withNumber(uint64_t(lower), 32));
        if (name) set(medium, kIOBSDNameKey, OSString::withCString(name));
        media.push_back(&medium);
    }
};

// What XNU asks about the volume. All answers have to agree.
static bool authentic(const char *uuid, int lower, const uint8_t *root = nullptr) {
    printed.clear();
    const bool yes = native_verified_block_root_authorized(makedev(14, lower));
    assert(printed.size() == 1 && (printed[0].find("is authenticated") != std::string::npos) == yes);
    assert(printed[0].find("device 14," + std::to_string(lower) + " ") != std::string::npos);
    int device = -1;
    char path[32] = {};
    uint8_t digest[SHA384_DIGEST_LENGTH] = {}, expected[SHA384_DIGEST_LENGTH];
    assert(native_verified_block_volume_device(uuid, &device, path, sizeof(path)) == yes);
    assert(native_verified_block_manifest_sha384(makedev(14, lower), uuid, digest) == yes);
    assert(!yes == (device == -1));
    if (!yes) return false;
    assert(device == makedev(14, lower) && !strcmp(path, ("/dev/disk" + std::to_string(lower)).c_str()));
    SHA384_CTX sum;
    SHA384_Init(&sum);
    SHA384_Update(&sum, root, MDR_TREE_ROOT);
    SHA384_Final(expected, &sum);
    assert(!memcmp(digest, expected, sizeof(digest)));
    return true;
}

static void trees(const uint8_t root[MDR_TREE_ROOT]) {
    IOService provider;
    Partition *data = nullptr, *digests = nullptr, *other = partitions[0];
    for (Partition *p : partitions) {
        if (p->name == "ios") data = p;
        if (p->name == "ios.tree") digests = p;
    }
    assert(data && digests);
    const auto tree = std::make_unique<MdrHashTree>();
    assert(mdr_tree_open(tree.get(), &data->disk, &digests->disk, root, mdr_block_hash));
    assert(!open(&provider, other, tree.get()));  // the tree of another disk
    assert((data->device = open(&provider, data, tree.get())) && (other->device = open(&provider, other)));
    const int before = live;
    {
        Volume first(data->device, "A-1", 4, "disk4"), second(data->device, "A-2", 5, "disk5"),
               plain(other->device, "B-1", 6, "disk6");
        assert(authentic("A-1", 4, root));
        describe(*data);
        reading(*data);
        assert(authentic("A-1", 4, root) && authentic("A-2", 5, root) && !authentic("B-1", 6) && !authentic("C-1", 7));
        int device = -1;
        char path[32];
        uint8_t digest[SHA384_DIGEST_LENGTH];
        // Another volume of the same disk is not the one that was asked for.
        assert(!native_verified_block_manifest_sha384(makedev(14, 4), "A-2", digest));
        assert(!native_verified_block_root_authorized(makedev(15, 4)));
        assert(!native_verified_block_volume_device("A-1", &device, path, strlen("/dev/disk4")));
        assert(native_verified_block_volume_device("A-1", &device, path, strlen("/dev/disk4") + 1));
        assert(!native_verified_block_volume_device(nullptr, &device, path, sizeof(path)) &&
               !native_verified_block_volume_device("A-1", nullptr, path, sizeof(path)) &&
               !native_verified_block_volume_device("A-1", &device, nullptr, sizeof(path)) &&
               !native_verified_block_manifest_sha384(makedev(14, 4), nullptr, digest) &&
               !native_verified_block_manifest_sha384(makedev(14, 4), "A-1", nullptr));
        fault = Gate;
        assert(!authentic("A-1", 4));
        fault = None;
        {
            // A volume that appears later, and one that never does.
            std::unique_ptr<Volume> late;
            slept = 0;
            asleep = [&] {
                if (slept == 1000) late = std::make_unique<Volume>(data->device, "A-4", 11, "disk11");
            };
            assert(native_verified_block_volume_device("A-4", &device, path, sizeof(path)) && slept == 1000 &&
                   device == makedev(14, 11) && !strcmp(path, "/dev/disk11"));
            asleep = [] {};
            media.pop_back();
            device = -1;
            slept = 0;
            assert(!native_verified_block_volume_device("A-4", &device, path, sizeof(path)) && device == -1 &&
                   slept == 30000);
        }
        {
            Volume nameless(data->device, "A-3", 8, nullptr);
            device = -1;
            assert(!native_verified_block_volume_device("A-3", &device, path, sizeof(path)) && device == -1);
            media.pop_back();
            // Two volumes with one name or one number: nobody can say which is meant.
            Volume twin(data->device, "A-1", 4, "disk4");
            assert(!authentic("A-1", 4));
            media.pop_back();
        }
        // The storage changes one byte. Nothing of this block arrives, and then nothing at all.
        printed.clear();
        for (Unit &u : units)
            if (u.number == data->disk.unit.number) u.data[size_t(data->data - u.data.data()) + 200 * 4096 + 9] ^= 1;
        std::vector<uint8_t> out(data->extent.blocks * 4096, 0x5a);
        Done done = request(data->device, 0, data->extent.blocks, out);
        assert(done.status == kIOReturnIOError && done.bytes < 201 * 4096);
        for (size_t i = 200 * 4096; i < out.size(); ++i) assert(out[i] == 0x5a);
        out.resize(4096);
        assert(request(data->device, 3, 1, out).status == kIOReturnIOError);
        assert(printed.size() == 1 && printed[0].find("ios does not match its tree, block ") != std::string::npos);
        assert(!authentic("A-1", 4) && !authentic("A-2", 5));
        media.clear();
    }
    assert(live == before);
    assert(mdr_block_close(&data->device) && mdr_block_close(&other->device) && !published && !attached && !pages);
}

// A disk that was unlocked
static void writing() {
    IOService provider;
    queue = test_storage(measure, fetch);
    scan();
    Partition &p = *partitions[0], &other = *partitions[1];
    assert(!mdr_disk_unlock(&p.disk));
    test_storage_writes(put);
    assert(mdr_disk_unlock(&p.disk));
    MdrHashTree tree{};
    tree.data = &p.disk;
    assert(!open(&provider, &p, &tree));  // what can be written cannot be authenticated
    assert((p.device = open(&provider, &p)) && (other.device = open(&provider, &other)));
    bool flag = true;
    assert(!p.device->reportWriteProtection(&flag) && !flag && !other.device->reportWriteProtection(&flag) && flag);
    const uint32_t size = p.disk.unit.block_bytes;
    const std::vector<uint8_t> before(p.data - size, p.data + (p.extent.blocks + 1) * size);
    std::vector<uint8_t> data(9 * size);
    for (size_t i = 0; i < data.size(); ++i) data[i] = uint8_t(i * 5 + (i >> 9));
    const std::vector<uint8_t> sent = data;
    Done done = request(p.device, 2, 9, data, kIODirectionOut);
    assert(!done.status && done.bytes == data.size() && writes == 3 && !durable && !flushes);
    assert(!p.device->doSynchronize(0, 0, 0) && flushes == 1 && !other.device->doSynchronize(0, 0, 0) && flushes == 1);
    IOStorageAttributes now{kIOStorageOptionForceUnitAccess}, later{0};
    assert(!request(p.device, 2, 1, data, kIODirectionOut, &now).status && durable == 1);
    assert(!request(p.device, 2, 1, data, kIODirectionOut, &later).status && durable == 1);
    assert(!memcmp(p.data + 2 * size, sent.data(), sent.size()) && !memcmp(p.data - size, before.data(), 3 * size) &&
           !memcmp(p.data + 11 * size, before.data() + 12 * size, before.size() - 12 * size));
    // Refusals do not reach the device.
    const unsigned count = writes;
    assert(request(p.device, 0, 1, data, kIODirectionInOut).status == kIOReturnNotWritable);
    assert(request(other.device, 0, 1, data, kIODirectionOut).status == kIOReturnNotWritable);
    assert(request(p.device, p.extent.blocks - 1, 2, data, kIODirectionOut).status == kIOReturnBadArgument);
    assert(request(p.device, 0, 10, data, kIODirectionOut).status == kIOReturnBadArgument);
    fault = Short;
    assert(request(p.device, 0, 1, data, kIODirectionOut).status == kIOReturnIOError && writes == count);
    fault = None;
    broken = true;
    assert(request(p.device, 0, 1, data, kIODirectionOut).status == kIOReturnIOError);
    assert(p.device->doSynchronize(0, 0, 0) == kIOReturnIOError);
    broken = false;
    {
        // XNU may take a volume of this disk for its data, but not for its root, and no volume of another one.
        Volume volume(p.device, "D-1", 9, "disk9"), fixed(other.device, "D-2", 10, "disk10");
        int device = -1;
        char path[32] = {};
        uint64_t base = 1, bytes = 1;
        uint8_t digest[SHA256_DIGEST_LENGTH];
        auto ask = [&](const char *uuid) {
            return native_ram_block_volume_seed(uuid, &device, path, sizeof(path), &base, &bytes, digest);
        };
        assert(!ask("D-2") && !ask("D-3") && !ask(nullptr) && device == -1 && bytes == 1);
        assert(ask("D-1") && device == makedev(14, 9) && !strcmp(path, "/dev/disk9") && !base &&
               bytes == p.extent.blocks * size);
        assert(!authentic("D-1", 9));
        media.clear();
    }
    queue = test_storage(measure, fetch);  // the link starts again
    assert(request(p.device, 0, 1, data, kIODirectionOut).status == kIOReturnNoMedia);
    assert(p.device->doSynchronize(0, 0, 0) == kIOReturnNoMedia);
    assert(mdr_block_close(&p.device) && mdr_block_close(&other.device));
    assert(!published && !attached && !pages);
    printed.clear();
}

// block_device post|run ROOT NUMBER BLOCK_BYTES IMAGE ...
int main(int count, char **words) {
    uint8_t root[MDR_TREE_ROOT];
    assert(strlen(words[2]) == 2 * sizeof(root));
    for (size_t i = 0; i < sizeof(root); ++i)
        root[i] = uint8_t(std::stoi(std::string(words[2] + 2 * i, 2), nullptr, 16));
    for (int i = 3; i + 2 < count; i += 3) {
        Unit unit{unsigned(atoi(words[i])), uint32_t(atoi(words[i + 1])), {}};
        FILE *file = fopen(words[i + 2], "rb");
        assert(file);
        for (int c; (c = fgetc(file)) != EOF;) unit.data.push_back(uint8_t(c));
        fclose(file);
        units.push_back(std::move(unit));
    }
    loop = new IOWorkLoop;
    queue = test_storage(measure, fetch);
    scan();
    const bool post = !strcmp(words[1], "post");
    registration(post);
    if (!post) {
        opening();
        run();
        trees(root);
        writing();
    }
    printf("%zu\n", partitions.size());
    for (Partition *p : partitions) {
        printf("%s\n", p->name.c_str());
        delete p;
    }
    assert(loop->references == 1);
    loop->release();
    assert(live == 1);  // the key
}
