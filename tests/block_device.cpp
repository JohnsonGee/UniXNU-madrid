// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Run iokit/MdrBlockDevice.cpp with the real disk, table and queue code between a made-up device and a small
// IOKit. The consumer keeps to the rules that IOBlockStorageDriver of IOStorageFamily 337.100.1 follows.
#include <atomic>
#include <cassert>
#include <cstdio>
#include <cstring>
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
       kIOReturnIOError, kIOReturnNotReady, kIODirectionIn, kIODirectionOut, kIODirectionInOut, kIOServiceRequired };
constexpr int kIOReturnSuccess = 0;

struct Object {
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
struct OSSymbol : Object {
    std::string text;
    static const OSSymbol *withCString(const char *text) {
        auto *s = new OSSymbol;
        s->text = text;
        return s;
    }
};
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
#define OSDeclareDefaultStructors(T) \
    public: struct MetaClass : OSMetaClass { MetaClass(); }; static MetaClass gMetaClass; \
    static const OSMetaClass *const metaClass; const OSMetaClass *getMetaClass() const; \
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
};
class IOService : public Object {
public:
    static const OSMetaClass *metaClass;
    IOService *parent = nullptr;
    bool inactive = false;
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

using IOStorageSynchronizeOptions = unsigned;
struct IOStorageAttributes;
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
                    int direction = kIODirectionIn) {
    Done done;
    IOMemoryDescriptor buffer;
    buffer.data = std::move(out);
    buffer.direction = direction;
    IOStorageCompletion completion{&done, finished, &units};
    if (const IOReturn status = device->doAsyncReadWrite(&buffer, block, count, nullptr, &completion)) {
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
static MdrBlockDevice *open(IOService *provider, Partition *p) {
    return mdr_block_open(provider, loop, &p->disk, p->name.c_str());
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
    assert(live == 2);  // the provider and the loop
    if (failPost) assert(!open(&provider, partitions[0]));
}

static void opening() {
    IOService provider;
    Partition &p = *partitions[0];
    const int before = live;
    assert(!mdr_block_open(nullptr, loop, &p.disk, "x") && !mdr_block_open(&provider, nullptr, &p.disk, "x") &&
           !mdr_block_open(&provider, loop, nullptr, "x") && !mdr_block_open(&provider, loop, &p.disk, nullptr));
    MdrDisk empty = p.disk;
    empty.blocks = 0;
    assert(!mdr_block_open(&provider, loop, &empty, "x"));
    for (Fault f : {Init, Page, Attach, Start}) {
        fault = f;
        assert(!open(&provider, &p) && live == before && !attached && !published && !pages && loop->references == 1);
    }
    fault = None;
    auto *device = mdr_block_open(&provider, loop, &p.disk, std::string(50, 'n').c_str());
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

// block_device post|run NUMBER BLOCK_BYTES IMAGE ...
int main(int count, char **words) {
    for (int i = 2; i + 2 < count; i += 3) {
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
    }
    printf("%zu\n", partitions.size());
    for (Partition *p : partitions) {
        printf("%s\n", p->name.c_str());
        delete p;
    }
    assert(loop->references == 1);
    loop->release();
    assert(!live);
}
