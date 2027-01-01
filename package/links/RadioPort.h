// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// The root port of the radio chip: power, link, identity and its first BAR.
// Nothing calls this yet and the device tree nodes stay disabled.
#pragma once
#include "power/SmmuOwner.h"
#include "power/Supply.h"
#include "ArtLinks/Pcie.h"

#ifdef __cplusplus
extern "C" {
#endif

// The owner serializes every call that uses the supply or the SMMU. Both must
// outlive the MdrRadioPort.
struct MdrRadioPortOwner {
    struct MdrSupply *supply;
    struct MdrSmmu *smmu;
    struct ArtPcieAccess port;
};

// What a successful start found
struct MdrRadioPortRadio {
    struct ArtPcieLink link;  // the phone has two lanes at speed 3, but less also works. It can change later.
    uint8_t revision;
    uint32_t bar, bar_bytes;     // CPU and bus address of the registers
};

// Start with zeroed storage. A driver of the radio chip reaches its configuration
// space and MSIs through port while the radio is on. Everything else is private.
struct MdrRadioPort {
    struct ArtPcie port;
    struct MdrSupply *supply;  // NULL while closed
    struct MdrSmmu *smmu;
    bool held, runs, ready;       // something may be on, the port may run, and the radio has answered
    bool resets;                  // the port is being reset
};

enum { MDR_PCIE_RADIO = 1 << 8 };  // bus 1, device 0, function 0

// No register is accessed.
bool mdr_radio_open(struct MdrRadioPort *pcie, const struct MdrRadioPortOwner *owner);

// Power the port and the radio chip, train the link and check that the chip is the
// expected one. Its registers then answer at radio->bar, but it cannot reach memory
// yet. It needs the blocks PCIE, PCIE_PIPE and WLAN of the supply for itself. A failure
// is undone before returning as far as the hardware confirms it. radio keeps the state
// of the link in that case. After false turn it off until that succeeds, then it can be
// turned on again.
bool mdr_radio_on(struct MdrRadioPort *pcie, struct MdrRadioPortRadio *radio);

// Let the chip reach the pages that mdr_smmu_map gave to MDR_SMMU_PCIE. Their
// device addresses must lie between 0x88000000 and 0xb0000000. Refused without that
// route.
bool mdr_radio_dma(struct MdrRadioPort *pcie);

// Take the link down and turn everything off. A port that does not confirm it is reset
// without its pipe clocks. The first step that is not confirmed stops the sequence.
// False means that the chip may still reach its pages and that something may still be
// on, so call again. True if it was off.
bool mdr_radio_off(struct MdrRadioPort *pcie);

#ifdef __cplusplus
}
#endif
