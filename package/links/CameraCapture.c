// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

#include "links/CameraCapture.h"

enum { NOT_SHARED = 2 };
enum { GAP_CLOCKS = 300, GAP_LINES = 100 };
enum { RESERVED = 1 << 20 };  // the vendor maps other memory at the first device addresses
static const struct {
    struct ArtCsiLink link;
    uint8_t power, phy;
    uint8_t shared;  // number of the camera on the always-on path
    uint8_t settle;
    uint32_t kbps;   // per lane or trio, the same in every mode
    bool epd;        // as the module file asks, in every mode
} sources[] = {
    {{3, true, 3, 0x210}, MDR_CAMERA0_BLOCK, MDR_CSIPHY3_BLOCK, NOT_SHARED, 20, 7880000, true},
    {{4, false, 4, 0x3210}, MDR_CAMERA1_BLOCK, MDR_CSIPHY4_BLOCK, 0, 42, 2395200, false},
    {{2, false, 4, 0x3210}, MDR_CAMERA2_BLOCK, MDR_CSIPHY2_BLOCK, 1, 42, 2395200, false},
    {{1, true, 3, 0x210}, MDR_CAMERA3_BLOCK, MDR_CSIPHY1_BLOCK, NOT_SHARED, 40, 6785000, false},
    {{ART_CSI_GENERATOR, false, 4, 0x3210}, MDR_TPG_BLOCK, MDR_TPG_BLOCK, NOT_SHARED, 0, 0,
     false}};
_Static_assert(sizeof(sources) / sizeof(*sources) == MDR_CAPTURE_SOURCES, "a source is missing");

// The front and ultrawide cameras can also belong to a path that runs while the
// image processor sleeps.
static bool claim(const struct MdrCapture *c, uint32_t part, bool on)
{
    const unsigned camera = sources[c->source].shared;
    return camera == NOT_SHARED || art_camera_path(&c->path, camera, part, !on);
}

static const struct ArtIo *phy(const struct MdrCapture *c)
{
    return &c->phys[sources[c->source].link.source - 1];
}

bool mdr_capture_open(struct MdrCapture *c, const struct MdrCaptureOwner *o)
{
    // Opening again would forget what is still on.
    if (!c || c->held) return false;
    c->supply = NULL;
    if (!o || !o->supply || !o->supply->rsc || !o->sleep_us || !o->smmu ||
        !art_io_bind(&c->generator, &o->generator) || !art_io_bind(&c->path, &o->path)) return false;
    for (unsigned i = 0; i < 4; ++i) if (!art_io_bind(&c->phys[i], &o->phys[i])) return false;
    if (!art_capture_open(&c->receiver, &o->receiver)) return false;
    c->sleep_us = o->sleep_us;
    c->smmu = o->smmu;
    c->supply = o->supply;
    return true;
}

static bool power(const struct MdrCapture *c)
{
    struct MdrSupply *s = c->supply;
    if (!mdr_supply_on(s, MDR_ISP_BLOCK) || !mdr_supply_on(s, MDR_IFE_BLOCK) ||
        !mdr_supply_on(s, sources[c->source].phy)) return false;
    // The master clock has to arrive when the supplies of the sensor rise.
    return c->source == MDR_CAPTURE_PATTERN ||
           (claim(c, ART_CAMERA_MCLK, true) && mdr_supply_on(s, sources[c->source].power));
}

bool mdr_capture_on(struct MdrCapture *c, unsigned source)
{
    if (!c || !c->supply || c->held || source >= MDR_CAPTURE_SOURCES ||
        !mdr_supply_is_off(c->supply, MDR_ISP_BLOCK) ||
        !mdr_supply_is_off(c->supply, sources[source].power)) return false;
    c->source = (uint8_t)source;
    c->held = true;
    c->ready = power(c);
    if (!c->ready) mdr_capture_off(c);
    return c->ready;
}

bool mdr_capture_start(struct MdrCapture *c, const struct MdrCaptureMode *m, const uint64_t *buffers,
                          unsigned count)
{
    if (!c || !c->ready || c->runs || !m || !buffers || !mdr_smmu_check(c->smmu, MDR_SMMU_CAMERA)) return false;
    for (unsigned i = 0; i < count; ++i) if (buffers[i] < RESERVED) return false;
    const uint32_t stride = ((uint32_t)m->width * m->bits / 8 + 15) & ~15u;
    const struct ArtCsiStream stream = {sources[c->source].link, m->channel, m->type, m->bits, m->width, m->height,
                                           stride, sources[c->source].epd};
    c->runs = true;
    // A PHY that still belongs to the other path is not touched, not even to stop it.
    if (!art_capture_start(&c->receiver, &stream, buffers, count) ||
        !claim(c, ART_CAMERA_PHY, true)) return false;
    c->fed = true;
    if (c->source == MDR_CAPTURE_PATTERN)
        return art_generator_start(&c->generator, &stream, 0, GAP_CLOCKS, GAP_LINES);
    return art_csiphy_start(phy(c), &stream.link, sources[c->source].kbps,
                               m->settle ? m->settle : sources[c->source].settle, c->sleep_us);
}

bool mdr_capture_stop(struct MdrCapture *c)
{
    if (!c || !c->supply) return false;
    if (!c->runs) return true;
    if (c->fed) c->fed = !(c->source == MDR_CAPTURE_PATTERN ? art_generator_stop(&c->generator)
                                                               : art_csiphy_stop(phy(c), c->sleep_us));
    // The receiver stops even if its source does not.
    if (!art_capture_stop(&c->receiver) || c->fed || !claim(c, ART_CAMERA_PHY, false)) return false;
    c->runs = false;
    return true;
}

bool mdr_capture_off(struct MdrCapture *c)
{
    if (!c || !c->supply || !mdr_capture_stop(c)) return false;
    c->ready = false;
    if (!c->held) return true;
    struct MdrSupply *s = c->supply;
    if (c->source != MDR_CAPTURE_PATTERN &&
        (!mdr_supply_off(s, sources[c->source].power) ||
         (mdr_supply_is_on(s, MDR_ISP_BLOCK) && !claim(c, ART_CAMERA_MCLK, false)))) return false;
    if (!mdr_supply_off(s, sources[c->source].phy) || !mdr_supply_off(s, MDR_IFE_BLOCK) ||
        !mdr_supply_off(s, MDR_ISP_BLOCK)) return false;
    c->held = false;
    return true;
}
