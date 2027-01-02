// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Restarts the machine, or turns it off, with the firmware calls of PSCI. Without it XNU would only stop. The node
// /psci of the device tree says which instruction leads to the firmware. After a restart the phone starts Android.
#include <IOKit/IODeviceTreeSupport.h>
#include <IOKit/IOLib.h>
#include <IOKit/IOPlatformExpert.h>
#include <IOKit/IOService.h>
#include <libkern/c++/OSData.h>

class MdrRestart : public IOService {
    OSDeclareDefaultStructors(MdrRestart)
public:
    bool start(IOService *provider) override;
};

OSDefineMetaClassAndStructors(MdrRestart, IOService)

extern int (*PE_halt_restart)(unsigned int type);   // of IOPlatformExpert.cpp, which calls it at the very end

static const uint64_t SYSTEM_OFF = 0x84000008, SYSTEM_RESET = 0x84000009;
static bool hypervisor;             // the instruction is hvc and not smc

static void call(uint64_t function)
{
    register uint64_t x0 __asm__("x0") = function;
    if (hypervisor) __asm__ volatile("hvc #0" : "+r"(x0) : : "x1", "x2", "x3", "memory");
    else __asm__ volatile("smc #0" : "+r"(x0) : : "x1", "x2", "x3", "memory");
}

// XNU asks for the restart after a panic only if nobody wants to debug it.
static int leave(unsigned int type)
{
    if (type == kPEHaltCPU) call(SYSTEM_OFF);
    else if (type == kPERestartCPU || type == kPEPanicRestartCPU) call(SYSTEM_RESET);
    return -1;                      // The firmware did not do it, or it is only a message.
}

bool MdrRestart::start(IOService *provider)
{
    if (!IOService::start(provider)) return false;
    IORegistryEntry *node = IORegistryEntry::fromPath("/psci", gIODTPlane);
    OSObject *value = node ? node->copyProperty("method") : nullptr;
    OSSafeReleaseNULL(node);
    auto *method = OSDynamicCast(OSData, value);
    const bool hvc = method && method->isEqualTo("hvc", 4), smc = method && method->isEqualTo("smc", 4);
    OSSafeReleaseNULL(value);
    if (PE_halt_restart || (!hvc && !smc)) {
        IOLog("MdrRestart: %s\n", PE_halt_restart ? "another driver restarts the machine" : "the device tree has no way");
        IOService::stop(provider);
        return false;
    }
    hypervisor = hvc;
    PE_halt_restart = leave;
    return true;
}
