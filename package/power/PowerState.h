// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// What every peripheral shares: the application RSC, the PMIC bus, the supply table
// and the apps SMMU. There is one instance per boot, and its owner serializes every
// call that gets it or anything inside it.
#pragma once
#include "power/SmmuOwner.h"
#include "power/Supply.h"

#ifdef __cplusplus
extern "C" {
#endif

// Register blocks that the owner maps, and the memory of the command database
enum MdrWindowId {
    MDR_RSC_WINDOW,  // DRV 2
    MDR_SPMI_WINDOW, MDR_GCC_WINDOW, MDR_TLMM_WINDOW, MDR_SMMU_WINDOW,
    MDR_QUP4_WINDOW,  // the wrapper of both touch engines
    MDR_TOUCH1_WINDOW, MDR_TOUCH2_WINDOW,
    MDR_CHARGER_WINDOW,  // the I2C engine of the charge pump and the fuel gauge
    MDR_CMD_DB_WINDOW,
    MDR_SMEM_WINDOW, MDR_LOCKS_WINDOW, MDR_IPCC_WINDOW,  // what all processors share
    MDR_AOSS_WINDOW,  // the mailbox of the always-on processor
    MDR_WINDOWS
};
struct MdrWindow { uint32_t address, bytes; };
const struct MdrWindow *mdr_power_window(unsigned window);

struct MdrPowerOwner {
    struct ArtIo rsc, spmi;
    struct ArtIo clocks[ART_BLOCKS];  // the GCC is required
    struct ArtIo tlmm;
    const uint8_t *cmd_db;  // needed during open only
    size_t cmd_db_bytes;
    void (*sleep_us)(void *context, uint32_t us);  // at least us
    void *context;
};

// Start with zeroed storage and never move it.
struct MdrPower {
    struct ArtRsc rsc;
    struct ArtSpmi spmi;
    struct MdrSupply supply;
    struct MdrSmmu smmu;
};

// Identify the RSC and the PMIC bus and look up every resource. Nothing is written and
// nothing is switched. Without an answer from the PMIC bus, supply.spmi is NULL and the
// blocks that switch a PMIC pin stay off. It can be repeated after false.
bool mdr_power_open(struct MdrPower *power, const struct MdrPowerOwner *owner);

// Take over the apps SMMU for the first peripheral that cannot work without it. What the
// firmware left for storage and the display is kept and its recorded faults are taken.
// It can be repeated, also after false.
bool mdr_power_smmu(struct MdrPower *power, const ArmSmmu4KIo *io);

#ifdef __cplusplus
}
#endif
