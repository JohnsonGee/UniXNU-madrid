// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Gives iOS the screen of the virtual board. It matches the virtual-display node of tests/virtual_board/virt.dts, which
// no tree of a phone has. The firmware leaves a picture in memory, and QEMU shows that memory.
#include <IOKit/IODeviceMemory.h>
#include <IOKit/IOLib.h>
#include <IOKit/IOTimerEventSource.h>
#include <IOKit/IOWorkLoop.h>
#include <pexpert/pexpert.h>
#include "iokit/Framebuffer.h"

class MdrVirtualDisplay : public IOService {
    OSDeclareDefaultStructors(MdrVirtualDisplay)

    enum { RETRY_MS = 100, ATTEMPTS = 100 };
    IOWorkLoop *loop = nullptr;
    IOTimerEventSource *timer = nullptr;
    unsigned attempts = 0;

    static void expired(OSObject *owner, IOTimerEventSource *source);
    void open();
public:
    bool start(IOService *provider) override;
    void free() override;
};

OSDefineMetaClassAndStructors(MdrVirtualDisplay, IOService)

void MdrVirtualDisplay::open()
{
    PE_Video video{};
    if (PE_current_console(&video) || !video.v_baseAddr || video.v_depth != 32 || video.v_rotate ||
        !video.v_width || video.v_width > UINT16_MAX || !video.v_height || video.v_height > UINT16_MAX ||
        video.v_rowBytes < video.v_width * 4 || video.v_rowBytes > UINT16_MAX * 4) {
        IOLog("MdrVirtualDisplay: no picture from the firmware\n");
        return;
    }
    IODeviceMemory *memory = IODeviceMemory::withRange(video.v_baseAddr, video.v_rowBytes * video.v_height);
    IOService *display = nullptr;
    if (!mdr_framebuffer_register()) IOLog("MdrVirtualDisplay: no IOMobileGraphicsFamily\n");
    else display = mdr_framebuffer_open(getProvider(), memory, uint32_t(video.v_width), uint32_t(video.v_height),
                                        uint32_t(video.v_rowBytes));
    OSSafeReleaseNULL(memory);
    // The display stays until the machine stops.
    IOLog("MdrVirtualDisplay: %s %lu x %lu\n", display ? "published" : "did not publish", video.v_width,
          video.v_height);
}

void MdrVirtualDisplay::expired(OSObject *owner, IOTimerEventSource *source)
{
    auto *self = static_cast<MdrVirtualDisplay *>(owner);
    // Extensions can be loaded from here on.
    if (getResourceService()->getProperty("IOBSD")) self->open();
    else if (++self->attempts < ATTEMPTS) source->setTimeoutMS(RETRY_MS);
}

bool MdrVirtualDisplay::start(IOService *provider)
{
    if (!IOService::start(provider)) return false;
    loop = IOWorkLoop::workLoop();
    timer = IOTimerEventSource::timerEventSource(this, expired);
    if (!loop || !timer || loop->addEventSource(timer) != kIOReturnSuccess) {
        IOService::stop(provider);
        return false;
    }
    registerService();
    timer->setTimeoutMS(1);
    return true;
}

void MdrVirtualDisplay::free()
{
    if (timer && loop) loop->removeEventSource(timer);
    OSSafeReleaseNULL(timer);
    OSSafeReleaseNULL(loop);
    IOService::free();
}
