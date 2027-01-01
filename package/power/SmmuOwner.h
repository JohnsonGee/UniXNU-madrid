// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Owner of the apps SMMU at 0x2e00000, which storage, display, touch, PCIe, the
// camera and USB share.
// Routes that the firmware left stay as they are. Every other client gets an
// unused context bank that reaches nothing but its listed pages. Only USB reaches
// all of DRAM. power/PowerState.h opens it for the first client.
#pragma once
#include "ArmSmmu4KStreams.h"
#include <stdbool.h>

#ifdef __cplusplus
extern "C" {
#endif

enum {
    MDR_SMMU_UFS,      // stream 0x60
    MDR_SMMU_DISPLAY,  // streams 0x400 and 0x402, for both panels
    MDR_SMMU_TOUCH,    // stream 0x123 of QUP wrapper 4
    MDR_SMMU_PCIE,     // streams 0x1000 of the root port and 0x1001 of the radio chip
    MDR_SMMU_CAMERA,   // stream 0x1800, frames that the image processor writes
    MDR_SMMU_USB,      // stream 0x40 of the USB controller
    MDR_SMMU_CLIENTS
};

// Private to the owner
struct MdrSmmuLeft {  // a route of the firmware
    unsigned count, slot[2];
    uint32_t match[2], route, type, width, control;
    uint64_t root;
};
struct MdrSmmuRoute {
    unsigned state;
    struct MdrSmmuLeft left;
    ArmSmmu4KConfig map;
    ArmSmmu4KResult tables;
    ArmSmmu4KContextConfig translation;
    ArmSmmu4KStreamState streams;
};
// Start with zeroed storage and never move it.
struct MdrSmmu {
    ArmSmmu4KIo io;
    unsigned slots, first, banks;  // match registers, 0 until open, and the range of usable context banks
    size_t contexts;               // offset of the first context bank
    uint32_t tried[8];             // context banks that this owner has written
    struct MdrSmmuRoute routes[MDR_SMMU_CLIENTS];
};

// Pages for one client. The mapping lasts until the next reboot. Ranges that the CPU
// reaches through its caches are writeback and inner shareable, which the vendor tree
// asks for from PCIe and the camera. Otherwise the client cleans and invalidates them.
struct MdrSmmuPages {
    const ArmSmmu4KRange *ranges;  // sorted, with device addresses below 4 GiB
    size_t count;
    // Contiguous, aligned to 4 KiB and outside the ranges. Three pages are enough
    // for 2 MiB of device addresses that do not cross a 2 MiB boundary.
    uint64_t *tables;
    uint64_t tables_physical;
    size_t table_pages;
    // Cache maintenance to the point of coherency. Table walks bypass the CPU caches.
    void (*clean)(void *context, void *data, size_t bytes);
    void *context;
};

struct MdrSmmuFault {
    unsigned client;    // MDR_SMMU_CLIENTS for a stream without a route
    uint32_t status;    // 0 if nothing was pending
    uint32_t syndrome;
    uint16_t stream;
    uint64_t address;
};

// Call this once per boot. The caller serializes every call that gets this SMMU
// and keeps its interrupts masked, because faults are polled.
//
// Streams without a route must be reported instead of passing unchecked. If the
// firmware did not ask for that, it is switched on here, but only when every stream
// of storage and the display has a route. Otherwise they may depend on passing.
bool mdr_smmu_open(struct MdrSmmu *smmu, const ArmSmmu4KIo *io);

// Use the route that the firmware left for a client. Nothing is written. *tables
// is 0 if device addresses equal physical ones. Otherwise it is the root of the
// tables of the firmware, whose memory must then stay reserved. Fails if there is
// no usable route, which leaves mdr_smmu_map, or if only one of two streams has one,
// which mdr_smmu_map refuses as well.
bool mdr_smmu_keep(struct MdrSmmu *smmu, unsigned client, uint64_t *tables);

// Route a client to its pages while it is idle. This is refused while the
// firmware has a route for it or a stream fault is pending. After a failure keep
// the tables and the pages reserved until the next reboot, because the SMMU may
// still use them. A later attempt succeeds only if it does not.
bool mdr_smmu_map(struct MdrSmmu *smmu, unsigned client, const struct MdrSmmuPages *pages);

// The same for the USB controller, whose stock driver gives it physical addresses.
// Each range covers whole GiB of cached DRAM below 64 GiB and appears at its own
// address. The tables of pages take one page.
bool mdr_smmu_map_memory(struct MdrSmmu *smmu, const struct MdrSmmuPages *pages);

// Check the route before a client starts. A pending fault fails for a mapped
// client until it is taken.
bool mdr_smmu_check(const struct MdrSmmu *smmu, unsigned client);

// Report and clear one fault. Repeat until the status is 0. Take the faults left
// by the firmware before the first map. Contexts of the firmware are not read.
bool mdr_smmu_take_fault(struct MdrSmmu *smmu, struct MdrSmmuFault *fault);

#ifdef __cplusplus
}
#endif
