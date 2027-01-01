// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

#include "links/StoragePort.h"

enum { RATE_B = 2 };

static bool submit(void *context, uint64_t generation, unsigned tag, uint32_t bytes)
{
    struct MdrStoragePort *p = context;
    const struct MdrStorageQueue *q = &p->queue;
    if (!generation || generation != p->generation) return false;
    p->clean(p->context, q->descriptors, MDR_STORAGE_PAGE);
    if (bytes) p->clean(p->context, q->data, MDR_STORAGE_PAGE);
    if (art_ufs_submit(&p->kit, tag, p->polls) != ART_UFS_DONE) return false;
    p->invalidate(p->context, q->descriptors, MDR_STORAGE_PAGE);
    if (bytes) p->invalidate(p->context, q->data, MDR_STORAGE_PAGE);
    return true;
}

static void sleep_ms(void *context, uint32_t ms)
{
    const struct MdrStoragePort *p = context;
    p->supply->sleep_us(p->supply->context, ms * 1000);
}

bool mdr_storage_open(struct MdrStoragePort *p, const struct MdrStoragePortOwner *o)
{
    // Opening again would forget what is on and a setting that a reset loses.
    if (!p || p->supply || !o || !o->supply || !o->supply->rsc || !o->smmu || !o->clean || !o->invalidate ||
        !art_ufs_open(&p->kit, &o->phy, &o->host, o->supply->sleep_us, o->supply->context)) return false;
    p->clean = o->clean;
    p->invalidate = o->invalidate;
    p->context = o->context;
    p->polls = o->host.polls;
    p->smmu = o->smmu;
    p->supply = o->supply;
    return true;
}

// A new generation ends every read that still refers to the last link.
static void attach(struct MdrStoragePort *p, const struct MdrStoragePages *m)
{
    p->queue = (struct MdrStorageQueue){
        .generation = ++p->generation, .descriptors_iova = m->descriptors_iova, .data_iova = m->data_iova,
        .descriptors = m->descriptors, .data = m->data, .submit = submit,
        .sleep_ms = sleep_ms, .context = p};
}

static bool adopt(struct MdrStoragePort *p, const struct MdrStoragePages *m, struct ArtUfsLink *link)
{
    if (!mdr_supply_on(p->supply, MDR_UFS_SYMBOLS_BLOCK) ||
        !art_ufs_adopt(&p->kit, m->descriptors_iova, link)) return false;
    attach(p, m);
    return mdr_queue_start(&p->queue, false);
}

// Until this is done the registers may not answer.
static bool reset(struct MdrStoragePort *p)
{
    p->resets = !mdr_supply_off(p->supply, MDR_UFS_RESET_BLOCK) ||
                !mdr_supply_on(p->supply, MDR_UFS_RESET_BLOCK);
    return !p->resets;
}

static bool restart(struct MdrStoragePort *p, const struct MdrStoragePages *m, struct ArtUfsLink *link)
{
    struct MdrSupply *s = p->supply;
    // Let a running controller finish its transfers. The reset ends those of one that
    // does not stop.
    art_ufs_stop(&p->kit);
    if (!art_ufs_save(&p->kit) || !mdr_supply_off(s, MDR_UFS_SYMBOLS_BLOCK) || !reset(p) ||
        !art_ufs_phy_start(&p->kit) || !mdr_supply_on(s, MDR_UFS_SYMBOLS_BLOCK) ||
        !art_ufs_link(&p->kit, m->descriptors_iova, link)) return false;
    attach(p, m);
    if (!mdr_queue_start(&p->queue, true)) return false;
    // A gear above a limit is refused without a change. After any other failure all are.
    unsigned gear = ART_UFS_GEARS;
    while (gear && !art_ufs_gear(&p->kit, gear)) --gear;
    link->gear = (uint8_t)gear;
    link->rate = RATE_B;
    // Show that requests still work at the new speed.
    return gear && mdr_queue_start(&p->queue, false);
}

// A wrong page would only show after the link of the firmware is gone.
static bool fits(const struct MdrStoragePages *m)
{
    const uintptr_t list = (uintptr_t)m->descriptors, data = (uintptr_t)m->data;
    return list && data && list != data && m->descriptors_iova && m->data_iova && m->descriptors_iova != m->data_iova &&
           !((list | data | m->descriptors_iova | m->data_iova) & (MDR_STORAGE_PAGE - 1));
}

bool mdr_storage_on(struct MdrStoragePort *p, const struct MdrStoragePages *m, struct ArtUfsLink *link)
{
    if (!p || !p->supply || p->held || !m || !fits(m) || !link || !mdr_supply_is_off(p->supply, MDR_UFS_BLOCK) ||
        !mdr_smmu_check(p->smmu, MDR_SMMU_UFS)) return false;
    const bool first = !p->tried;
    p->tried = p->held = true;
    p->runs = mdr_supply_on(p->supply, MDR_UFS_BLOCK);
    if (p->runs && ((first && adopt(p, m, link)) || restart(p, m, link))) return true;
    mdr_storage_off(p);
    return false;
}

// The reset ends the transfers of a controller that does not stop, even when asked
// again. It can then confirm that it is off.
static bool halt(struct MdrStoragePort *p)
{
    if (!p->resets && (art_ufs_stop(&p->kit) || art_ufs_stop(&p->kit))) return true;
    return art_ufs_save(&p->kit) && mdr_supply_off(p->supply, MDR_UFS_SYMBOLS_BLOCK) && reset(p) &&
           art_ufs_stop(&p->kit);
}

bool mdr_storage_off(struct MdrStoragePort *p)
{
    if (!p || !p->supply) return false;
    if (!p->held) return true;
    if (p->runs) {
        // The device loses its supplies either way, so a failure changes nothing.
        mdr_queue_power_down(&p->queue);
        p->queue.generation = 0;
        if (!halt(p)) return false;
        p->runs = false;
    }
    p->held = !mdr_supply_off(p->supply, MDR_UFS_SYMBOLS_BLOCK) ||
              !mdr_supply_off(p->supply, MDR_UFS_RESET_BLOCK) || !mdr_supply_off(p->supply, MDR_UFS_BLOCK);
    return !p->held;
}
