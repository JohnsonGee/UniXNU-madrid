// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Run the real digitizer, stream and Goodix decoder between a simulated SPI bus and IOKit.
#include <cassert>
#include <cstring>
#include <vector>
extern "C" {
#include "GeniSpi.h"
}
#include "iokit/Digitizer.h"

enum Fault { None, Load, Lookup, Size, Pre, Post, Init, Loop, Input, Attach, Start, Descriptor, Short, Terminate };
static Fault fault;
static int live, loads, initializers, publications, attached, terminations;
struct Object {
    Object() { ++live; }
    virtual ~Object() { --live; }
    void release() const { delete this; }
};
#define OSSafeReleaseNULL(p) do { if (p) (p)->release(); (p) = nullptr; } while (0)

using IOReturn = int;
using IOOptionBits = unsigned;
enum { kOSReturnSuccess, kIOReturnBadArgument, kIOReturnNotReady, kIOReturnNoMemory, kIOReturnError,
       kIOReturnUnsupported, kIOReturnOffline, kIODirectionOut, kIODirectionInOut, kIOServiceRequired };
constexpr int kIOReturnSuccess = 0;
enum IOHIDReportType { kIOHIDReportTypeFeature, kIOHIDReportTypeInput };
struct kmod_info_t { const char *name; };
extern "C" { kmod_info_t g_kernel_kmod_info{"kernel"}; }
static int OSKextLoadKextWithIdentifier(const char *name) {
    assert(!strcmp(name, "com.apple.iokit.IOHIDFamily"));
    ++loads;
    return fault == Load;
}
struct OSString : Object {
    const char *text;
    static OSString *withCString(const char *text) {
        auto *s = new OSString;
        s->text = text;
        return s;
    }
};
using OSSymbol = OSString;
struct OSNumber : Object {
    unsigned value;
    static OSNumber *withNumber(unsigned value, unsigned bits) {
        assert(bits == 32);
        auto *n = new OSNumber;
        n->value = value;
        return n;
    }
};
struct OSMetaClass {
    size_t bytes;
    OSMetaClass(const char *, const OSMetaClass *, size_t n) : bytes(n) {}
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
    T(); explicit T(const OSMetaClass *); ~T() override;
#define OSDefineDefaultStructors(T, Base) T::T() : Base(&gMetaClass) {}
class IOService : public Object {
public:
    static const OSMetaClass *metaClass;
    bool inactive = false;
    bool isInactive() const { return inactive; }
};
static OSMetaClass service("IOService", nullptr, sizeof(IOService));
const OSMetaClass *IOService::metaClass = &service;
struct IOWorkLoop : Object {
    static IOWorkLoop *workLoop() { return fault == Loop ? nullptr : new IOWorkLoop; }
};
struct IOMemoryDescriptor : Object {
    std::vector<uint8_t> data;
    size_t getLength() const { return data.size(); }
    size_t writeBytes(size_t offset, const void *bytes, size_t size) {
        assert(!offset && size <= data.size());
        if (fault == Short) --size;
        memcpy(data.data(), bytes, size);
        return size;
    }
};
struct IOBufferMemoryDescriptor : IOMemoryDescriptor {
    static IOBufferMemoryDescriptor *withCapacity(size_t n, int direction) {
        assert((direction == kIODirectionInOut) == (n == MDR_TOUCH_REPORT_BYTES));
        if (fault == (direction == kIODirectionInOut ? Input : Descriptor)) return nullptr;
        auto *buffer = new IOBufferMemoryDescriptor;
        buffer->data.reserve(n);
        return buffer;
    }
    void setLength(size_t n) { assert(data.capacity() >= n); data.resize(n); }
    void *getBytesNoCopy() { return data.data(); }
};
struct Event {
    uint64_t ticks;
    std::vector<uint8_t> report;
};
struct IOHIDDevice : IOService {
    IOService *parent = nullptr;
    bool refuse = false;
    std::vector<Event> accepted;
    explicit IOHIDDevice(const OSMetaClass *) {}
    virtual IOWorkLoop *getWorkLoop() const = 0;
    virtual OSString *newTransportString() const = 0;
    virtual OSString *newManufacturerString() const = 0;
    virtual OSString *newProductString() const = 0;
    virtual OSNumber *newLocationIDNumber() const = 0;
    virtual IOReturn newReportDescriptor(IOMemoryDescriptor **) const = 0;
    virtual IOReturn getReport(IOMemoryDescriptor *, IOHIDReportType, IOOptionBits) = 0;
    bool init(void *) { return fault != Init; }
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
    bool start(IOService *p) {
        assert(p == parent && getWorkLoop());
        IOMemoryDescriptor *descriptor = nullptr;
        if (newReportDescriptor(&descriptor)) return false;
        assert(descriptor && descriptor->getLength() > 0);
        descriptor->release();
        if (fault == Start) return false;
        ++publications;
        return true;
    }
    IOReturn handleReportWithTime(uint64_t ticks, IOMemoryDescriptor *input, IOHIDReportType type, IOOptionBits flags) {
        assert((parent || inactive) && type == kIOHIDReportTypeInput && !flags && input->getLength() == 62);
        if (inactive) return kIOReturnOffline;
        if (refuse) return kIOReturnNotReady;
        accepted.push_back({ticks, input->data});
        return kIOReturnSuccess;
    }
    bool terminate(IOOptionBits options) {
        assert(options == kIOServiceRequired);
        if (fault == Terminate) return false;
        if (inactive) return true;  // already on its way out
        inactive = true;
        detach(parent);
        ++terminations;
        return true;
    }
};
const OSMetaClass *OSMetaClass::getMetaClassWithName(const OSSymbol *name) {
    assert(!strcmp(name->text, "IOHIDDevice"));
    static OSMetaClass hid("IOHIDDevice", &service, sizeof(IOHIDDevice));
    hid.bytes = sizeof(IOHIDDevice) + (fault == Size);
    return fault == Lookup ? nullptr : &hid;
}

#include "iokit/MdrDigitizer.cpp"

extern "C" void mdr_hid_init() {
    assert(hidClass && hidClass->getClassSize() == sizeof(IOHIDDevice));
    ++initializers;
}

static geni_spi engines[2];
static int reads[2], releases[2];
static bool broken;
int geni_spi_transfer(geni_spi *spi, const uint8_t *tx, uint8_t *rx, size_t count, int keep) {
    const auto side = spi - engines;
    assert((side == 0 || side == 1) && !keep && tx[4] == 4 + side);
    if (broken) return -1;
    if (!rx) {
        assert(count == 6 && tx[0] == 0xf0 && !tx[5]);
        ++releases[side];
        return 0;
    }
    assert(count == 8 + MDR_GOODIX_REPLY && tx[0] == 0xf1);
    ++reads[side];
    const uint8_t x = uint8_t(40 + side), y = uint8_t(70 + side);
    const uint8_t frame[] = {0x80, 0, 1, 0, 0, 0, 0x81, 0, 0x32, 0, x, 0, y, 0, 0, 0, uint8_t(0x32 + x + y), 0};
    memset(rx, 0, count);
    memcpy(rx + 8, frame, sizeof(frame));
    return 0;
}

// What the event system reads of a device, and the descriptor of its own screen
static void identity(const MdrDigitizer *device, unsigned connector, const char *product) {
    OSString *names[] = {device->newTransportString(), device->newManufacturerString(), device->newProductString()};
    const char *const expected[] = {"SPI", "Goodix", product};
    for (unsigned i = 0; i < 3; ++i) {
        assert(!strcmp(names[i]->text, expected[i]));
        names[i]->release();
    }
    OSNumber *location = device->newLocationIDNumber();
    assert(location->value == connector);
    location->release();
    std::vector<uint8_t> descriptor(mdr_stream_descriptor(mdr_screen(connector), nullptr, 0));
    assert(mdr_stream_descriptor(mdr_screen(connector), descriptor.data(), descriptor.size()) == descriptor.size());
    IOMemoryDescriptor *found = nullptr;
    assert(!device->newReportDescriptor(&found) && found->data == descriptor);
    found->release();
    assert(device->newReportDescriptor(nullptr) == kIOReturnBadArgument);
}

static void exercise(bool failPost) {
    IOService provider;
    MdrTouchProfile main{10, MDR_MAIN_SCREEN, {4, MDR_NATIVE, 0}}, rear{11, MDR_REAR_SCREEN, {5, MDR_CW, 0}};
    auto open = [&] { return mdr_digitizer_open(&provider, &main, engines); };
    assert(!open());
    service.bytes = sizeof(IOService) + 1;  // another XNU than the headers
    assert(!mdr_digitizer_register() && !loads);
    service.bytes = sizeof(IOService);
    for (Fault f : {Load, Lookup, Size, Pre}) {
        fault = f;
        assert(!mdr_digitizer_register() && !initializers && !open() && live == 1);
    }
    fault = failPost ? Post : None;
    assert(mdr_digitizer_register() == !failPost);
    fault = None;
    assert(mdr_digitizer_register() == !failPost && loads == 5 && initializers == 1);
    if (failPost) {
        assert(!open());
        return;
    }
    main.generation = 0;
    assert(!open() && !mdr_digitizer_open(&provider, nullptr, engines));
    main.generation = 10;
    assert(!mdr_digitizer_open(nullptr, &main, engines) && !mdr_digitizer_open(&provider, &main, nullptr));
    assert(live == 1);
    for (Fault f : {Init, Loop, Input, Attach, Start, Descriptor}) {
        fault = f;
        assert(!open() && live == 1 && !attached && !publications);
    }
    fault = None;
    auto *a = open();
    auto *b = mdr_digitizer_open(&provider, &rear, engines + 1);
    assert(a && b && attached == 2 && publications == 2 && a->getWorkLoop() != b->getWorkLoop());
    identity(a, MDR_MAIN_SCREEN, "Madrid Main");
    identity(b, MDR_REAR_SCREEN, "Madrid Rear");
    IOMemoryDescriptor feature;
    assert(a->getReport(nullptr, kIOHIDReportTypeFeature, 2) == kIOReturnBadArgument);
    feature.data.resize(1);
    assert(a->getReport(&feature, kIOHIDReportTypeFeature, 2) == kIOReturnBadArgument);
    feature.data.resize(2);
    assert(a->getReport(&feature, kIOHIDReportTypeFeature, 1) == kIOReturnUnsupported);
    assert(a->getReport(&feature, kIOHIDReportTypeInput, 2) == kIOReturnUnsupported);
    fault = Short;
    assert(a->getReport(&feature, kIOHIDReportTypeFeature, 2) == kIOReturnError);
    fault = None;
    assert(!a->getReport(&feature, kIOHIDReportTypeFeature, 0x102));
    assert(feature.data[0] == 2 && feature.data[1] == 10);

    a->refuse = true;
    assert(mdr_digitizer_irq(a, 10, 100) == MDR_TOUCH_BACKPRESSURE);
    assert(mdr_digitizer_retry(a, 10) == MDR_TOUCH_BACKPRESSURE && a->accepted.empty());
    assert(mdr_digitizer_irq(b, 11, 101) == MDR_TOUCH_HANDLED && b->accepted.size() == 1);
    assert(b->accepted[0].ticks == 101 && b->accepted[0].report[3] == 12 &&
           b->accepted[0].report[4] == 2 && b->accepted[0].report[5] == 41);
    a->refuse = false;
    fault = Short;
    assert(mdr_digitizer_retry(a, 10) == MDR_TOUCH_BACKPRESSURE && a->accepted.empty());
    fault = None;
    assert(mdr_digitizer_retry(a, 11) == MDR_TOUCH_STALE);
    assert(mdr_digitizer_retry(a, 10) == MDR_TOUCH_HANDLED && mdr_digitizer_retry(a, 10) == MDR_TOUCH_HANDLED);
    assert(a->accepted.size() == 1 && a->accepted[0].ticks == 100 && reads[0] == 1 && releases[0] == 1);
    auto down = a->accepted[0].report;
    assert(down[0] == 1 && down[1] == 1 && down[2] == 3 && down[3] == 40 && down[5] == 70 && down.back() == 1);
    assert(!mdr_digitizer_close(&a, 11, 102) && !mdr_digitizer_close(nullptr, 10, 102));
    broken = true;
    assert(mdr_digitizer_irq(a, 10, 103) == MDR_TOUCH_REPROBE);
    broken = false;
    a->refuse = true;
    assert(!mdr_digitizer_close(&a, 10, 104) && a && attached == 2);
    assert(mdr_digitizer_irq(a, 10, 105) == MDR_TOUCH_STALE && mdr_digitizer_retry(a, 10) == MDR_TOUCH_STALE);
    a->refuse = false;
    fault = Terminate;
    assert(!mdr_digitizer_close(&a, 10, 106) && !mdr_digitizer_close(&a, 10, 107));
    down[1] = 0;
    assert(a->accepted.size() == 2 && a->accepted[1].report == down && !terminations);
    assert(!mdr_digitizer_close(&a, 11, 108));
    fault = None;
    assert(mdr_digitizer_close(&a, 10, 109) && !a && mdr_digitizer_close(&a, 10, 110));
    assert(mdr_digitizer_irq(a, 10, 111) == MDR_TOUCH_STALE && mdr_digitizer_retry(a, 10) == MDR_TOUCH_STALE);
    main.generation = 12;
    a = open();
    assert(a && mdr_digitizer_irq(a, 10, 112) == MDR_TOUCH_STALE && reads[0] == 1);
    assert(mdr_digitizer_irq(a, 12, 113) == MDR_TOUCH_HANDLED && a->accepted.size() == 1);
    assert(b->accepted.size() == 1 && reads[1] == 1 && releases[1] == 1);
    assert(mdr_digitizer_close(&b, 11, 114) && mdr_digitizer_close(&a, 12, 115));
    assert(!attached && publications == 3 && terminations == 3);

    // IOKit can end the service on its own, here while a contact is down and a report waits. No report
    // gets through any more, so the controller has to be stopped without a release.
    main.generation = 13;
    a = open();
    assert(a && mdr_digitizer_irq(a, 13, 116) == MDR_TOUCH_HANDLED && a->accepted.size() == 1);
    a->refuse = true;
    assert(mdr_digitizer_irq(a, 13, 117) == MDR_TOUCH_BACKPRESSURE);
    const int before = reads[0];
    assert(a->terminate(kIOServiceRequired) && terminations == 4);
    assert(mdr_digitizer_irq(a, 13, 118) == MDR_TOUCH_REPROBE && mdr_digitizer_retry(a, 13) == MDR_TOUCH_REPROBE);
    assert(reads[0] == before);
    assert(!mdr_digitizer_close(&a, 12, 119) && a);
    assert(mdr_digitizer_close(&a, 13, 120) && !a && terminations == 4 && !attached);
}

int main(int argc, char **) {
    exercise(argc > 1);
    assert(!live);
}
