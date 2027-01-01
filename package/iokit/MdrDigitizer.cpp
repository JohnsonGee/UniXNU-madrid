// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

#include <IOKit/IOLib.h>
#include <IOKit/IOWorkLoop.h>
#include <IOKit/hid/IOHIDDevice.h>
#include <libkern/OSKextLib.h>
#include <libkern/c++/OSNumber.h>
#include <libkern/c++/OSString.h>
#include <libkern/c++/OSSymbol.h>
#include "iokit/Digitizer.h"

class MdrDigitizer : public IOHIDDevice {
    OSDeclareDefaultStructors(MdrDigitizer)

    // IOHIDFamily needs a loop for its own event sources. The provider holds its gate
    // while delivering frames and must be able to keep serving the other screen.
    IOWorkLoop *loop = nullptr;
    IOBufferMemoryDescriptor *input = nullptr;
    MdrTouchStream stream{};
    uint64_t generation = 0;
    bool closing = false;

    static bool receive(void *, unsigned, uint64_t, const uint8_t *, size_t);
    friend MdrDigitizer *mdr_digitizer_open(IOService *, const MdrTouchProfile *, geni_spi *);
    friend MdrTouchResult mdr_digitizer_irq(MdrDigitizer *, uint64_t, uint64_t);
    friend MdrTouchResult mdr_digitizer_retry(MdrDigitizer *, uint64_t);
    friend bool mdr_digitizer_close(MdrDigitizer **, uint64_t, uint64_t);

public:
    IOWorkLoop *getWorkLoop() const override { return loop; }
    OSString *newTransportString() const override { return OSString::withCString("SPI"); }
    OSString *newManufacturerString() const override { return OSString::withCString("Goodix"); }
    OSString *newProductString() const override {
        return OSString::withCString(stream.profile.connector == MDR_MAIN_SCREEN ? "Madrid Main" : "Madrid Rear");
    }
    OSNumber *newLocationIDNumber() const override { return OSNumber::withNumber(stream.profile.connector, 32); }
    IOReturn newReportDescriptor(IOMemoryDescriptor **descriptor) const override;
    using IOHIDDevice::getReport;
    IOReturn getReport(IOMemoryDescriptor *report, IOHIDReportType type, IOOptionBits options) override;
};

// tools/hid_bindings.py removes this translation unit's automatic initializer. The
// superclass is available by name only after the extension has registered it.
extern "C" {
extern kmod_info_t g_kernel_kmod_info;
void mdr_hid_init() __asm__("__GLOBAL__sub_I_MdrDigitizer.cpp");
}
static const OSMetaClass *hidClass;
static bool initialized, registered;

MdrDigitizer::MetaClass MdrDigitizer::gMetaClass;
const OSMetaClass *const MdrDigitizer::metaClass = &gMetaClass;
MdrDigitizer::MetaClass::MetaClass() : OSMetaClass("MdrDigitizer", hidClass, sizeof(MdrDigitizer)) {}
const OSMetaClass *MdrDigitizer::getMetaClass() const { return &gMetaClass; }
MdrDigitizer::MdrDigitizer(const OSMetaClass *meta) : IOHIDDevice(meta) {}
OSDefineDefaultStructors(MdrDigitizer, IOHIDDevice)

MdrDigitizer::~MdrDigitizer()
{
    OSSafeReleaseNULL(input);
    OSSafeReleaseNULL(loop);
}

bool mdr_digitizer_register()
{
    // Calls are serialized by MdrPeripherals. A failed postModLoad cannot be retried:
    // it would construct the same global metaclass twice.
    if (initialized) return registered;
    if (!IOService::metaClass || IOService::metaClass->getClassSize() != sizeof(IOService) ||
        OSKextLoadKextWithIdentifier("com.apple.iokit.IOHIDFamily") != kOSReturnSuccess) return false;
    const OSSymbol *name = OSSymbol::withCString("IOHIDDevice");
    if (!name) return false;
    hidClass = OSMetaClass::getMetaClassWithName(name);
    name->release();
    if (!hidClass || hidClass->getClassSize() != sizeof(IOHIDDevice)) return false;
    void *handle = OSMetaClass::preModLoad(g_kernel_kmod_info.name);
    if (!handle) return false;
    initialized = true;
    mdr_hid_init();
    registered = OSMetaClass::postModLoad(handle) == kOSReturnSuccess;
    return registered;
}

IOReturn MdrDigitizer::newReportDescriptor(IOMemoryDescriptor **descriptor) const
{
    if (!descriptor) return kIOReturnBadArgument;
    *descriptor = nullptr;
    const MdrScreen *screen = mdr_screen(stream.profile.connector);
    const size_t bytes = mdr_stream_descriptor(screen, nullptr, 0);
    if (!bytes) return kIOReturnNotReady;
    IOBufferMemoryDescriptor *buffer = IOBufferMemoryDescriptor::withCapacity(bytes, kIODirectionOut);
    if (!buffer) return kIOReturnNoMemory;
    buffer->setLength(bytes);
    auto *data = static_cast<uint8_t *>(buffer->getBytesNoCopy());
    if (!data || mdr_stream_descriptor(screen, data, bytes) != bytes) {
        buffer->release();
        return kIOReturnError;
    }
    *descriptor = buffer;
    return kIOReturnSuccess;
}

IOReturn MdrDigitizer::getReport(IOMemoryDescriptor *report, IOHIDReportType type, IOOptionBits options)
{
    if (type != kIOHIDReportTypeFeature || (options & 0xff) != MDR_TOUCH_MAXIMUM) return kIOReturnUnsupported;
    const uint8_t maximum[] = {MDR_TOUCH_MAXIMUM, MDR_CONTACTS};
    if (!report || report->getLength() < sizeof(maximum)) return kIOReturnBadArgument;
    return report->writeBytes(0, maximum, sizeof(maximum)) == sizeof(maximum) ? kIOReturnSuccess : kIOReturnError;
}

bool MdrDigitizer::receive(void *context, unsigned connector, uint64_t ticks, const uint8_t *report, size_t bytes)
{
    auto *device = static_cast<MdrDigitizer *>(context);
    return connector == device->stream.profile.connector && bytes == MDR_TOUCH_REPORT_BYTES &&
           device->input->writeBytes(0, report, bytes) == bytes &&
           device->handleReportWithTime(ticks, device->input, kIOHIDReportTypeInput, 0) == kIOReturnSuccess;
}

MdrDigitizer *mdr_digitizer_open(IOService *provider, const MdrTouchProfile *profile, geni_spi *engine)
{
    if (!registered || !provider || !engine || !mdr_touch_screen(profile)) return nullptr;
    auto *device = new MdrDigitizer;
    if (!device) return nullptr;
    if (!device->init(nullptr)) {
        device->release();
        return nullptr;
    }
    device->generation = profile->generation;
    device->loop = IOWorkLoop::workLoop();
    device->input = IOBufferMemoryDescriptor::withCapacity(MDR_TOUCH_REPORT_BYTES, kIODirectionInOut);
    if (device->input) device->input->setLength(MDR_TOUCH_REPORT_BYTES);
    if (device->loop && device->input &&
        mdr_stream_open(&device->stream, profile, engine, MdrDigitizer::receive, device) &&
        device->attach(provider)) {
        // IOHIDDevice::start registers the service on success and calls stop on failure.
        if (device->start(provider)) return device;
        device->detach(provider);
    }
    device->release();
    return nullptr;
}

MdrTouchResult mdr_digitizer_irq(MdrDigitizer *device, uint64_t generation, uint64_t ticks)
{
    if (!device || device->closing) return MDR_TOUCH_STALE;
    if (device->isInactive()) return MDR_TOUCH_REPROBE;
    return mdr_stream_report(&device->stream, generation, ticks);
}

MdrTouchResult mdr_digitizer_retry(MdrDigitizer *device, uint64_t generation)
{
    if (!device || device->closing) return MDR_TOUCH_STALE;
    if (device->isInactive()) return MDR_TOUCH_REPROBE;
    return mdr_stream_retry(&device->stream, generation);
}

bool mdr_digitizer_close(MdrDigitizer **slot, uint64_t generation, uint64_t ticks)
{
    if (!slot) return false;
    MdrDigitizer *device = *slot;
    if (!device) return true;
    if (generation != device->generation) return false;
    device->closing = true;
    // IOKit may have ended the service already. It refuses every report then, also the release.
    if (!device->isInactive() && device->stream.profile.generation &&
        !mdr_stream_close(&device->stream, generation, ticks)) return false;
    // Mark the service inactive now. IOKit finishes teardown when clients close.
    if (!device->terminate(kIOServiceRequired)) return false;
    *slot = nullptr;
    device->release();
    return true;
}
