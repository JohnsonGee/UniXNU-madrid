// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

#include <IOKit/IOLib.h>
#include <IOKit/IOUserClient.h>
#include <IOKit/pwr_mgt/RootDomain.h>
#include <libkern/OSKextLib.h>
#include <libkern/c++/OSDictionary.h>
#include <libkern/c++/OSNumber.h>
#include <libkern/c++/OSSymbol.h>
#include "display/Swap.h"
#include "iokit/Framebuffer.h"

// What the class of this release does when it gets a new state of the panel. It leaves out the words to skip.
struct MdrPanelState {
    uint32_t skipRequested, requested, skipPowered, powered;
    uint8_t changed, unknown[11];
};

// The stock class. Each name leads to a thunk in FramebufferBindings.S. Never call a method of it here, also not with
// the class in front: such a call goes through a class table, and the compiler does not know the numbers of this release.
// The functions below are for that.
class IOMobileFramebufferLegacy : public IOService {
    uint8_t fields[MDR_LEGACY_BYTES - sizeof(IOService)];
protected:
    // Those of the release only call the ones of IOService, so tools/framebuffer_bindings.py puts these in their place.
    explicit IOMobileFramebufferLegacy(const OSMetaClass *meta);
    ~IOMobileFramebufferLegacy() override;
public:
#define METHOD(slot, number, address, ...) virtual __VA_ARGS__ __asm__("_MdrPanel" #slot);
#define MISSING(slot, number, ...) virtual __VA_ARGS__ = 0;
#define FUNCTION(name, address, ...)
#include "iokit/abi/ios27-24A446-v57ap/IOMobileFramebufferLegacy.inc"
#undef METHOD
#undef MISSING
#undef FUNCTION
};
static_assert(sizeof(IOMobileFramebufferLegacy) == MDR_LEGACY_BYTES, "size of the stock class");

extern "C" {
#define METHOD(slot, number, address, ...)
#define MISSING(slot, number, ...)
#define FUNCTION(name, address, ...) __VA_ARGS__ __asm__("_MdrPanel" #name);
#include "iokit/abi/ios27-24A446-v57ap/IOMobileFramebufferLegacy.inc"
#undef METHOD
#undef MISSING
#undef FUNCTION
// The methods that MdrFramebuffer calls, as plain functions
bool mdr_panel_start(IOMobileFramebufferLegacy *display, IOService *provider) __asm__("_MdrPanel86");
void mdr_panel_stop(IOMobileFramebufferLegacy *display, IOService *provider) __asm__("_MdrPanel87");
void mdr_panel_free(IOMobileFramebufferLegacy *display) __asm__("_MdrPanel14");
void mdr_panel_finish(IOMobileFramebufferLegacy *display) __asm__("_MdrPanel312");
int mdr_panel_set_state(IOMobileFramebufferLegacy *display, MdrPanelState *state, bool wait) __asm__("_MdrPanel375");
extern kmod_info_t g_kernel_kmod_info;
void flush_dcache64(addr64_t address, unsigned bytes, int physical);
// tools/framebuffer_bindings.py removes the automatic initializer of this file, because the superclass is there only
// after its extension was loaded.
void mdr_framebuffer_init() __asm__("__GLOBAL__sub_I_MdrFramebuffer.cpp");
}

class MdrFramebuffer final : public IOMobileFramebufferLegacy {
    OSDeclareDefaultStructors(MdrFramebuffer)

    IOMemoryMap *screen = nullptr;
    uint32_t width = 0, height = 0, stride = 0;
    uint32_t shown = 0, refused = 0;
    bool busy = false;

    uint8_t *field(size_t at) { return reinterpret_cast<uint8_t *>(this) + at; }
    OSObject *makeSurface(OSObject *root);
    bool draw(const void *surface);
    bool powerOn(IOService *provider);
    friend IOService *mdr_framebuffer_open(IOService *, IOMemoryDescriptor *, uint32_t, uint32_t, uint32_t);

public:
    bool start(IOService *provider) override;
    void stop(IOService *provider) override;
    void free() override;

    bool startHardware() override;
    bool isMainDisplay() override { return true; }
    IOReturn dotPitch(uint32_t *pitch) override;
    bool validateSwap(const void *swap) override;
    void kickSwaps() override;
    bool forgetSwaps() override { return true; }

    // There is no hardware that could answer these.
    uint64_t protectionBits() override { return 0; }
    IOReturn missing214() override { return kIOReturnUnsupported; }
    IOReturn swapReport(uint32_t, uint32_t *count, char *name, uint32_t *flags) override;
    IOReturn factoryPortal(void *, task_t) override { return kIOReturnUnsupported; }
    IOReturn factorySettings() override { return kIOReturnUnsupported; }
    IOReturn setSwapNotice(void *, bool) override { return kIOReturnUnsupported; }
    IOReturn sendSwapNotice(void *, const void *) override { return kIOReturnUnsupported; }
    IOReturn collectReports(uint32_t, void *, uint32_t *count, uint32_t) override;
    IOReturn checksumReady(uint32_t) override { return kIOReturnUnsupported; }
};

static const OSMetaClass *panelClass;
static bool initialized, registered;

MdrFramebuffer::MetaClass MdrFramebuffer::gMetaClass;
const OSMetaClass *const MdrFramebuffer::metaClass = &gMetaClass;
MdrFramebuffer::MetaClass::MetaClass() : OSMetaClass("MdrFramebuffer", panelClass, sizeof(MdrFramebuffer)) {}
const OSMetaClass *MdrFramebuffer::getMetaClass() const { return &gMetaClass; }
MdrFramebuffer::MdrFramebuffer(const OSMetaClass *meta) : IOMobileFramebufferLegacy(meta) {}
MdrFramebuffer::~MdrFramebuffer() {}
OSDefineDefaultStructors(MdrFramebuffer, IOMobileFramebufferLegacy)

bool mdr_framebuffer_register()
{
    // One display calls this, once. A failed postModLoad cannot be tried again.
    if (initialized) return registered;
    if (OSKextLoadKextWithIdentifier("com.apple.iokit.IOMobileGraphicsFamily") != kOSReturnSuccess) return false;
    const OSSymbol *name = OSSymbol::withCString("IOMobileFramebufferLegacy");
    if (!name) return false;
    panelClass = OSMetaClass::getMetaClassWithName(name);
    name->release();
    if (!panelClass || panelClass->getClassSize() != sizeof(IOMobileFramebufferLegacy)) return false;
    void *handle = OSMetaClass::preModLoad(g_kernel_kmod_info.name);
    if (!handle) return false;
    initialized = true;
    mdr_framebuffer_init();
    registered = OSMetaClass::postModLoad(handle) == kOSReturnSuccess;
    return registered;
}

// The family gives this surface to a client that asks for the one of the display.
OSObject *MdrFramebuffer::makeSurface(OSObject *root)
{
    enum { LINE = 128, PAGE = 16384 };
    const uint64_t line = (uint64_t(width) * 4 + LINE - 1) & ~uint64_t(LINE - 1);
    const struct { const char *name; uint64_t value; } wanted[] = {
        {"IOSurfaceWidth", width}, {"IOSurfaceHeight", height}, {"IOSurfaceBytesPerElement", 4},
        {"IOSurfaceBytesPerRow", line}, {"IOSurfacePixelFormat", MDR_SURFACE_BGRA},
        {"IOSurfaceAllocSize", (line * height + PAGE - 1) & ~uint64_t(PAGE - 1)}};
    OSDictionary *properties = OSDictionary::withCapacity(6);
    bool good = properties != nullptr;
    for (const auto &item : wanted) {
        OSNumber *number = OSNumber::withNumber(item.value, 64);
        good = good && number && properties->setObject(item.name, number);
        OSSafeReleaseNULL(number);
    }
    OSObject *surface = good ? mdr_surface_create(root, nullptr, properties) : nullptr;
    OSSafeReleaseNULL(properties);
    if (surface && (mdr_surface_allocate(surface) != kIOReturnSuccess || !mdr_surface_memory(surface)))
        OSSafeReleaseNULL(surface);
    return surface;
}

// The family calls this at the end of its own start, before clients can open the display.
bool MdrFramebuffer::startHardware()
{
    OSObject *root;
    memcpy(&root, field(MDR_LEGACY_ROOT), sizeof(root));
    OSObject *surface = root ? makeSurface(root) : nullptr;
    if (!surface) {
        IOLog("MdrFramebuffer: no surface for the display\n");
        return false;
    }
    // stop() of the family releases it.
    memcpy(field(MDR_LEGACY_SURFACE), &surface, sizeof(surface));
    const uint32_t size[] = {width, height};
    memcpy(field(MDR_LEGACY_SIZE), size, sizeof(size));
    // With more than one layer the clients would leave it to the display to combine them.
    OSDictionary *layers = OSDictionary::withCapacity(1);
    OSNumber *one = OSNumber::withNumber(1, 32);
    const bool good = layers && one && layers->setObject("MaxNumLayers", one) && setProperty("IOMFBNumLayers", layers);
    OSSafeReleaseNULL(one);
    OSSafeReleaseNULL(layers);
    return good;
}

bool MdrFramebuffer::powerOn(IOService *provider)
{
    static IOPMPowerState states[2]{};
    states[0].version = states[1].version = kIOPMPowerStateVersion1;
    states[1].capabilityFlags = kIOPMDeviceUsable;
    // Until the panel has power, the family makes every client wait.
    MdrPanelState state{1, 0, 0, 1, 1, {}};
    mdr_panel_set_state(this, &state, false);
    PMinit();
    provider->joinPMtree(this);
    return registerPowerDriver(this, states, 2) == kIOReturnSuccess &&
           changePowerStateToPriv(1) == kIOReturnSuccess;
}

bool MdrFramebuffer::start(IOService *provider)
{
    if (!mdr_panel_start(this, provider)) return false;
    if (powerOn(provider)) return true;
    IOLog("MdrFramebuffer: no power management\n");
    stop(provider);
    return false;
}

void MdrFramebuffer::stop(IOService *provider)
{
    PMstop();
    mdr_panel_stop(this, provider);
}

void MdrFramebuffer::free()
{
    OSSafeReleaseNULL(screen);
    mdr_panel_free(this);
}

IOReturn MdrFramebuffer::dotPitch(uint32_t *pitch)
{
    if (!pitch) return kIOReturnBadArgument;
    *pitch = 0;
    return kIOReturnNotFound;
}

IOReturn MdrFramebuffer::swapReport(uint32_t, uint32_t *count, char *name, uint32_t *flags)
{
    if (count) *count = 0;
    if (flags) *flags = 0;
    if (name) *name = 0;
    return kIOReturnUnsupported;
}

IOReturn MdrFramebuffer::collectReports(uint32_t, void *, uint32_t *count, uint32_t)
{
    if (count) *count = 0;
    return kIOReturnUnsupported;
}

bool MdrFramebuffer::validateSwap(const void *swap)
{
    void *surface = nullptr;
    const unsigned fault = swap ? mdr_swap_check(swap, width, height, &surface) : unsigned(MDR_SWAP_LAYERS);
    const auto *s = static_cast<const OSObject *>(surface);
    const bool good = !fault && (!s || (mdr_surface_format(s) == MDR_SURFACE_BGRA && !mdr_surface_planes(s) &&
                                        mdr_surface_width(s) >= width && mdr_surface_height(s) >= height));
    if (!good && refused++ < 8)
        IOLog("MdrFramebuffer: refused a swap, fault %u, format %#x, %u planes\n", fault,
              s ? mdr_surface_format(s) : 0, s ? mdr_surface_planes(s) : 0);
    return good;
}

bool MdrFramebuffer::draw(const void *object)
{
    const MdrPicture to{reinterpret_cast<void *>(screen->getVirtualAddress()), screen->getLength(), stride};
    if (!object) return mdr_picture_draw(&to, nullptr, width, height);
    const auto *surface = static_cast<const OSObject *>(object);
    IOMemoryDescriptor *memory = mdr_surface_memory(surface);
    IOMemoryMap *map = memory ? memory->map(kIOMapAnywhere | kIOMapReadOnly | kIOMapCopybackCache) : nullptr;
    bool drawn = false;
    if (map && map->getLength() <= UINT32_MAX) {
        // The client may have drawn past the caches, and lines of the last picture may still be there.
        flush_dcache64(map->getVirtualAddress(), unsigned(map->getLength()), false);
        const MdrPicture from{reinterpret_cast<void *>(map->getVirtualAddress()), map->getLength(),
                              mdr_surface_stride(surface)};
        drawn = mdr_picture_draw(&to, &from, width, height);
    }
    OSSafeReleaseNULL(map);
    return drawn;
}

// The family holds its gate here and has put a checked swap into the queue.
void MdrFramebuffer::kickSwaps()
{
    // Finishing a swap can lead back here. The loop below sees what was added then.
    if (busy) return;
    busy = true;
    while (const void *swap = mdr_swap_first(this)) {
        void *surface = nullptr;
        const bool drawn = !mdr_swap_check(swap, width, height, &surface) && draw(surface);
        if (!mdr_swap_take(this)) {
            IOLog("MdrFramebuffer: the queue of swaps is not as expected\n");
            break;
        }
        ++shown;
        if (!drawn || !(shown & (shown - 1)))
            IOLog("MdrFramebuffer: picture %u, %s\n", shown, !drawn ? "not drawn" : surface ? "drawn" : "black");
        mdr_panel_finish(this);
    }
    busy = false;
}

IOService *mdr_framebuffer_open(IOService *provider, IOMemoryDescriptor *memory, uint32_t width, uint32_t height,
                                uint32_t stride)
{
    if (!registered || !provider || !memory || !width || !height) return nullptr;
    auto *display = new MdrFramebuffer;
    if (!display) return nullptr;
    display->width = width;
    display->height = height;
    display->stride = stride;
    if (display->init(nullptr) && (display->screen = memory->map(kIOMapAnywhere | kIOMapWriteCombineCache)) &&
        display->attach(provider)) {
        // The family publishes the service at the end of its start.
        if (display->start(provider)) return display;
        display->detach(provider);
    }
    display->release();
    return nullptr;
}
