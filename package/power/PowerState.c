// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

#include "power/PowerState.h"
#include "board/BoardData.inc"

enum { FAULTS = 16 };  // more than the SMMU can record at once

static const struct MdrWindow windows[] = MDR_POWER_WINDOWS;
_Static_assert(sizeof(windows) / sizeof(*windows) == MDR_WINDOWS, "register blocks");

const struct MdrWindow *mdr_power_window(unsigned window)
{
    return window < MDR_WINDOWS ? &windows[window] : NULL;
}

bool mdr_power_open(struct MdrPower *p, const struct MdrPowerOwner *o)
{
    // Opening again would forget what is on.
    if (!p || p->supply.rsc || !o || art_rsc_open(&p->rsc, &o->rsc)) return false;
    struct MdrSupplyOwner owner = {
        .rsc = &p->rsc, .spmi = art_spmi_open(&p->spmi, &o->spmi) ? &p->spmi : NULL, .tlmm = o->tlmm,
        .cmd_db = o->cmd_db, .cmd_db_bytes = o->cmd_db_bytes, .sleep_us = o->sleep_us, .context = o->context};
    for (unsigned i = 0; i < ART_BLOCKS; ++i) owner.clocks[i] = o->clocks[i];
    return mdr_supply_open(&p->supply, &owner);
}

bool mdr_power_smmu(struct MdrPower *p, const ArmSmmu4KIo *io)
{
    if (!p || !p->supply.rsc || (!p->smmu.slots && !mdr_smmu_open(&p->smmu, io))) return false;
    // Without a route of the firmware there is nothing to keep, which their drivers find out.
    uint64_t tables;
    mdr_smmu_keep(&p->smmu, MDR_SMMU_UFS, &tables);
    mdr_smmu_keep(&p->smmu, MDR_SMMU_DISPLAY, &tables);
    // A recorded fault refuses every new route.
    for (unsigned i = 0; i < FAULTS; ++i) {
        struct MdrSmmuFault fault;
        if (!mdr_smmu_take_fault(&p->smmu, &fault)) return false;
        if (!fault.status) return true;
    }
    return false;
}
