// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

#include "power/Supply.h"
#include "board/BoardData.inc"

// What the board tree connects. Resource names, ranges and pins are generated.
#define NAME(name, ...) RAIL_##name,
enum { MDR_RAILS(NAME) RAIL_UFS_CLOCK, RAIL_RADIO_CLOCK, RAILS };
#undef NAME
#define NAME(name, ...) LEVEL_##name,
enum { MDR_ARCS(NAME) LEVELS };
#undef NAME
#define NAME(name, ...) SWITCH_##name,
enum { MDR_SWITCHES(NAME) SWITCHES };
#undef NAME

#define ROW(name, resource, low, high, family, mode) {resource, {low, high, family}, (enum ArtMode)mode},
static const struct {
    const char *name;
    struct ArtRail rail;
    enum ArtMode mode;
} rails[] = {
    MDR_RAILS(ROW)
    // Buffers that pass the crystal on. They have no voltage.
    {"C8A_E0", {0, 0, ART_PLAIN}, ART_MODE_NONE},
    {"C1A_E0", {0, 0, ART_PLAIN}, ART_MODE_NONE}};
#undef ROW
_Static_assert(RAILS == MDR_SUPPLY_RAILS, "state of every rail");

#define ROW(name, resource, low, high) {resource, low, high},
static const struct { const char *name; uint16_t low, high; } levels[] = {MDR_ARCS(ROW)};
#undef ROW
_Static_assert(LEVELS == MDR_SUPPLY_LEVELS, "state of every level");

// Slave zero stands for the pins of the SoC.
#define ROW(name, ...) {__VA_ARGS__},
static const struct ArtPmicPin switches[] = {MDR_SWITCHES(ROW)};
#undef ROW

enum Kind {
    RAIL,      // at least low and at most high, in mV
    KEEP,      // the same rail follows later, but must go off at this point
    LEVEL,     // at least low
    PATH,      // average and peak bandwidth in kB/s
    SWITCH,    // an enable input, high while it has a user
    LOW,       // drive a switch low first in case the firmware left it on
    PIN,       // settings while on and while off
    START,     // a clock controller. It has no way back.
    DOMAIN, CLOCK,
    RATE,      // Hz and the level that the block has voted for
    PHY,       // take a clock from its PHY
    RESET,     // pulse of a length in us
    DEVICE,    // the same for the storage device, which stays in reset while off
    PARK,      // put that device into reset before any supply turns off. Turning on leaves it alone.
    ENGINE     // the clocks of a serial engine
};

// The waits after turning a step on and off are in units of 10 us.
struct Step { uint8_t kind, id; uint16_t settle, drain; uint32_t low, high; };
#define US(x) (((x) + 9) / 10)
#define MS(x) ((x) * 100)
#define GPIO(function, milliamps, pull, drive) ((function) | (milliamps) << 8 | (pull) << 16 | (drive) << 24)
enum {
    NONE = ART_PULL_NONE, DOWN = ART_PULL_DOWN, UP = ART_PULL_UP,
    IN = ART_PIN_INPUT, LO = ART_PIN_LOW, HI = ART_PIN_HIGH
};
#define MOST UINT32_MAX

// CX must not exceed MX.
#define MX_CX(level) {LEVEL, LEVEL_MX, 0, 0, level, 0}, {LEVEL, LEVEL_CX, 0, 0, level, 0}
// The smallest vote keeps the core clocks of a wrapper on. The level allows source
// clocks up to 75 MHz.
#define WRAPPER(number) MX_CX(64), {PATH, ART_QUP##number##_PATH, 0, 0, 1, 1}, \
    {PATH, ART_QUP_CONFIG_PATH, 0, 0, 1, 1}, {PATH, ART_QUP_PATH, 0, 0, 1, 1}

static const struct Step ufs[] = {
    MX_CX(256),
    {PATH, ART_UFS_PATH, 0, 0, 15286272, 0},
    {PATH, ART_UFS_CONFIG_PATH, 0, 0, 0, 1638400},
    // The PHY
    {RAIL, RAIL_L3F, 0, 0, 912, 912},
    {RAIL, RAIL_L3D, 0, 0, 1200, 1256},
    {RAIL, RAIL_L4D, 0, 0, 880, 880},
    // The storage device. Two of its rails have a parent.
    {PARK, 0, 0, US(10), 0, 0},
    {RAIL, RAIL_L17B, 0, 0, 2504, 2504},
    {RAIL, RAIL_L9B, 0, 0, 2504, 2504},
    {RAIL, RAIL_S3C, 0, 0, 1224, 1372},
    {RAIL, RAIL_L3G, 0, 0, 1200, 1200},
    {RAIL, RAIL_L4G, 0, 0, 1200, 1200},
    {RAIL, RAIL_L3I, 0, 0, 1200, 1304},
    {RAIL, RAIL_UFS_CLOCK, 0, 0, 1, 1},
    {START, ART_GCC, 0, 0, 0, 0},
    {START, ART_TCSR, 0, 0, 0, 0},
    {DOMAIN, ART_UFS_DOMAIN, 0, 0, 0, 0},
    {DOMAIN, ART_UFS_PHY_DOMAIN, 0, 0, 0, 0},
    {RATE, ART_UFS_AXI, 0, 0, 450000000, 256},
    {RATE, ART_UFS_UNIPRO, 0, 0, 403000000, 256},
    {RATE, ART_UFS_ICE, 0, 0, 450000000, 256},
    {RATE, ART_UFS_PHY_AUX, 0, 0, 19200000, 256},
    {CLOCK, ART_UFS_AXI, 0, 0, 0, 0},
    {CLOCK, ART_UFS_AGGRE, 0, 0, 0, 0},
    {CLOCK, ART_UFS_AHB, 0, 0, 0, 0},
    {CLOCK, ART_UFS_UNIPRO, 0, 0, 0, 0},
    {CLOCK, ART_UFS_ICE, 0, 0, 0, 0},
    {CLOCK, ART_UFS_PHY_AUX, 0, 0, 0, 0},
    {CLOCK, ART_UFS_REF, 0, 0, 0, 0}};

static const struct Step ufs_reset[] = {
    {RESET, ART_UFS_RESET, MS(1), 0, 200, 0},
    {DEVICE, 0, US(10), US(10), 10, 0}};

static const struct Step ufs_symbols[] = {
    {PHY, ART_UFS_TX0, 0, 0, 0, 0},
    {PHY, ART_UFS_RX0, 0, 0, 0, 0},
    {PHY, ART_UFS_RX1, 0, 0, 0, 0},
    {CLOCK, ART_UFS_TX0, 0, 0, 0, 0},
    {CLOCK, ART_UFS_RX0, 0, 0, 0, 0},
    {CLOCK, ART_UFS_RX1, 0, 0, 0, 0}};

static const struct Step usb[] = {
    MX_CX(256),
    {PATH, ART_USB_PATH, 0, 0, 1000000, 1450000},
    {PATH, ART_USB_IPA_PATH, 0, 0, 0, 2400},
    {PATH, ART_USB_CONFIG_PATH, 0, 0, 0, 40000},
    {START, ART_GCC, 0, 0, 0, 0},
    {START, ART_TCSR, 0, 0, 0, 0},
    // The vendor driver resets the controller before its clocks run.
    {DOMAIN, ART_USB_DOMAIN, 0, 0, 0, 0},
    {RESET, ART_USB_RESET, US(10), 0, 1000, 0},
    {RATE, ART_USB_MASTER, 0, 0, 200000000, 256},
    {RATE, ART_USB_UTMI, 0, 0, 19200000, 256},
    {CLOCK, ART_USB_SLEEP, 0, 0, 0, 0},
    {CLOCK, ART_USB_CFG, 0, 0, 0, 0},
    {CLOCK, ART_USB_MASTER, 0, 0, 0, 0},
    {CLOCK, ART_USB_UTMI, 0, 0, 0, 0},
    {CLOCK, ART_USB_AGGRE, 0, 0, 0, 0},
    // An input that reports the orientation of the plug
    {PIN, 60, 0, 0, GPIO(0, 2, DOWN, IN), GPIO(0, 2, DOWN, IN)},
    // The high-speed PHY and its repeater
    {RAIL, RAIL_L4F, 0, 0, 880, 912},
    {RAIL, RAIL_L3D, 0, 0, 1200, 1256},
    {RAIL, RAIL_L4D, 0, 0, 880, 880},
    {RAIL, RAIL_L15B, 0, 0, 1800, 1800},
    {RAIL, RAIL_L5B, 0, 0, 3104, 3104},
    {CLOCK, ART_USB2_REF, US(1500), 0, 0, 0}};

static const struct Step usb_phy[] = {{RESET, ART_USB2_PHY_RESET, US(10), 0, 10, 0}};

static const struct Step usb_ss[] = {
    {RAIL, RAIL_L3D, 0, 0, 1200, 1256},
    {RAIL, RAIL_L4F, 0, 0, 880, 912},
    {DOMAIN, ART_USB_PHY_DOMAIN, 0, 0, 0, 0},
    {RESET, ART_USB3_PHY_RESET, US(10), 0, 10, 0},
    {RESET, ART_USB3_COMMON_RESET, US(10), 0, 10, 0},
    {RATE, ART_USB_PHY_AUX, 0, 0, 19200000, 256},
    {CLOCK, ART_USB_PHY_AUX, 0, 0, 0, 0},
    {CLOCK, ART_USB_PHY_COM, 0, 0, 0, 0},
    {CLOCK, ART_USB3_REF, 0, 0, 0, 0}};

static const struct Step usb_pipe[] = {
    {PHY, ART_USB_PIPE, 0, 0, 0, 0},
    {CLOCK, ART_USB_PIPE, 0, 0, 0, 0}};

static const struct Step pcie[] = {
    // PERST, CLKREQ and WAKE. A link that an earlier boot stage left up, which is not known,
    // gets the time to go down before the port is reset.
    {PIN, 102, MS(1), 0, GPIO(0, 2, DOWN, LO), GPIO(0, 2, DOWN, LO)},
    {PIN, 103, 0, 0, GPIO(1, 2, UP, IN), GPIO(0, 2, UP, IN)},
    {PIN, 104, 0, 0, GPIO(0, 2, UP, IN), GPIO(0, 2, UP, IN)},
    MX_CX(64),
    // Two lanes of the third generation need half of this.
    {PATH, ART_PCIE_LINK_PATH, 0, 0, 4000000, 0},
    {PATH, ART_PCIE_PATH, 0, 0, 4000000, 0},
    {START, ART_GCC, 0, 0, 0, 0},
    {START, ART_TCSR, 0, 0, 0, 0},
    // The device tree names no supply of this PHY, because other hardware votes for it
    // on Android. The reference board of the SoC feeds it from these two.
    {RAIL, RAIL_L1I, 0, 0, 880, 920},
    {RAIL, RAIL_L3D, 0, 0, 1200, 1256},
    {DOMAIN, ART_PCIE_DOMAIN, 0, 0, 0, 0},
    {DOMAIN, ART_PCIE_PHY_DOMAIN, 0, 0, 0, 0},
    {RATE, ART_PCIE_AUX, 0, 0, 19200000, 64},
    {RATE, ART_PCIE_PHY_AUX, 0, 0, 19200000, 64},
    {RATE, ART_PCIE_RCHNG, 0, 0, 100000000, 64},
    {CLOCK, ART_PCIE_REF, 0, 0, 0, 0},
    {CLOCK, ART_PCIE_LINK_XO, 0, 0, 0, 0},
    {CLOCK, ART_PCIE_AGGRE, 0, 0, 0, 0},
    {CLOCK, ART_PCIE_CNOC, 0, 0, 0, 0},
    {CLOCK, ART_PCIE_ANOC_AHB, 0, 0, 0, 0},
    {CLOCK, ART_PCIE_AUX, 0, 0, 0, 0},
    {CLOCK, ART_PCIE_CFG, 0, 0, 0, 0},
    {CLOCK, ART_PCIE_MASTER, 0, 0, 0, 0},
    {CLOCK, ART_PCIE_SLAVE, 0, 0, 0, 0},
    {CLOCK, ART_PCIE_SLAVE_Q2A, 0, 0, 0, 0},
    {CLOCK, ART_PCIE_PHY_AUX, 0, 0, 0, 0},
    {CLOCK, ART_PCIE_RCHNG, 0, 0, 0, 0},
    {RESET, ART_PCIE_RESET, MS(1), 0, 1000, 0},
    {RESET, ART_PCIE_PHY_RESET, MS(1), 0, 1000, 0}};

static const struct Step pcie_pipe[] = {
    {PHY, ART_PCIE_PIPE, 0, 0, 0, 0},
    {CLOCK, ART_PCIE_PIPE, 0, 0, 0, 0},
    {CLOCK, ART_PCIE_PIPE_DIV2, 0, 0, 0, 0}};

// The PMIC lines of the radio chip start and stop its own regulators. S1J feeds
// its core last and for longest.
static const struct Step wlan[] = {
    {LOW, SWITCH_WLAN_EN, MS(1), 0, 0, 0},
    {KEEP, RAIL_S1J, 0, 0, 692, 1000},
    {RAIL, RAIL_L1G, 0, 0, 1200, 1200},
    {RAIL, RAIL_L3K, 0, 0, 1256, 1256},
    {RAIL, RAIL_L2G, 0, 0, 1800, 1800},
    {RAIL, RAIL_S2J, 0, 0, 892, 1100},
    {RAIL, RAIL_S4C, 0, 0, 1876, 2000},
    {RAIL, RAIL_S3C, 0, 0, 1328, 1372},
    {RAIL, RAIL_S1J, 0, 0, 692, 1000},
    {RAIL, RAIL_RADIO_CLOCK, MS(1), 0, 1, 1},
    {PIN, 18, 0, 0, GPIO(1, 2, NONE, IN), GPIO(1, 2, NONE, IN)},
    {PIN, 19, 0, 0, GPIO(1, 2, NONE, IN), GPIO(1, 2, NONE, IN)},
    // Tell the chip that the host starts.
    {PIN, 204, 0, 0, GPIO(0, 4, DOWN, HI), GPIO(0, 4, DOWN, LO)},
    {PIN, 204, 0, 0, GPIO(0, 4, DOWN, LO), GPIO(0, 4, DOWN, LO)},
    {SWITCH, SWITCH_WLAN_EN, MS(1), MS(2), 0, 0},
    {PATH, ART_PCIE_LINK_PATH, 0, 0, 180000, 2130000},
    {PATH, ART_PCIE_PATH, 0, 0, 180000, 6220000},
    WRAPPER(3),
    {ENGINE, ART_QUP3_SE4, 0, 0, 0, 0},
    {PIN, 20, 0, 0, GPIO(1, 6, NONE, IN), GPIO(0, 6, NONE, IN)},
    {PIN, 21, 0, 0, GPIO(1, 6, DOWN, IN), GPIO(0, 6, DOWN, LO)},
    {PIN, 22, 0, 0, GPIO(1, 6, DOWN, IN), GPIO(0, 6, DOWN, LO)},
    {PIN, 23, 0, 0, GPIO(1, 6, UP, IN), GPIO(0, 2, UP, IN)}};

static const struct Step bt[] = {
    {LOW, SWITCH_BT_EN, MS(100), 0, 0, 0},
    {RAIL, RAIL_L2G, 0, 0, 1800, 1800},
    {RAIL, RAIL_L1G, 0, 0, 1200, 1200},
    {RAIL, RAIL_L6K, 0, 0, 1800, 2000},
    {RAIL, RAIL_S2J, 0, 0, 892, 1100},
    {RAIL, RAIL_S4C, 0, 0, 1876, 2000},
    {RAIL, RAIL_S3C, 0, 0, 1328, 1372},
    {RAIL, RAIL_S1J, 0, 0, 892, 1000},
    {RAIL, RAIL_RADIO_CLOCK, MS(1), 0, 1, 1},
    {PIN, 18, 0, 0, GPIO(1, 2, NONE, IN), GPIO(1, 2, NONE, IN)},
    {SWITCH, SWITCH_BT_EN, MS(50), MS(100), 0, 0},
    WRAPPER(3),
    {ENGINE, ART_QUP3_SE5, 0, 0, 0, 0},
    {PIN, 24, 0, 0, GPIO(1, 6, NONE, IN), GPIO(0, 6, DOWN, IN)},
    {PIN, 25, 0, 0, GPIO(1, 6, DOWN, IN), GPIO(0, 6, DOWN, LO)},
    {PIN, 26, 0, 0, GPIO(1, 6, DOWN, IN), GPIO(0, 6, DOWN, LO)},
    {PIN, 27, 0, 0, GPIO(1, 6, UP, IN), GPIO(0, 2, UP, IN)}};

// Enough to start the firmware of the GMU, which then asks for everything else.
static const struct Step gmu[] = {
    MX_CX(192),
    {LEVEL, LEVEL_GMXC, 0, 0, 48, 0},  // behind the MXG domain
    {PATH, ART_GPU_PATH, 0, 0, 0, 2136718},
    {PATH, ART_GPU_SMMU_PATH, 0, 0, 0, 2136718},
    {START, ART_GCC, 0, 0, 0, 0},
    {START, ART_GPUCC, 0, 0, 0, 0},
    {DOMAIN, ART_GPU_CX_DOMAIN, 0, 0, 0, 0},
    {DOMAIN, ART_GPU_MXG_DOMAIN, 0, 0, 0, 0},
    {RATE, ART_GPU_GMU, 0, 0, 556000000, 192},
    {RATE, ART_GPU_HUB, 0, 0, 150000000, 192},
    {CLOCK, ART_GPU_AHB, 0, 0, 0, 0},
    {CLOCK, ART_GPU_MEMNOC, 0, 0, 0, 0},
    {CLOCK, ART_GPU_SMMU, 0, 0, 0, 0},
    {CLOCK, ART_GPU_GMU, 0, 0, 0, 0},
    {CLOCK, ART_GPU_HUB, 0, 0, 0, 0},
    {CLOCK, ART_GPU_MXG_AHB, 0, 0, 0, 0}};

static const struct Step video[] = {
    MX_CX(256),
    {LEVEL, LEVEL_MMCX, 0, 0, 256, 0},
    {LEVEL, LEVEL_MXC, 0, 0, 256, 0},
    {PATH, ART_VIDEO_CONFIG_PATH, 0, 0, 1000, 0},
    {PATH, ART_VIDEO_CACHE_PATH, 0, 0, 15000000, 0},
    {PATH, ART_VIDEO_PATH, 0, 0, 15000000, 0},
    {START, ART_GCC, 0, 0, 0, 0},
    {START, ART_VIDEOCC, 0, 0, 0, 0},
    // The vendor driver resets these after it has turned everything off.
    {RESET, ART_VIDEO_AXI0C_RESET, 0, 0, 400, 0},
    {RESET, ART_VIDEO_CTL_FREERUN_RESET, 0, 0, 400, 0},
    {RATE, ART_VIDEO_CTL, 0, 0, 782000000, 256},
    {RATE, ART_VIDEO_CORE, 0, 0, 533000000, 256},
    {RATE, ART_VIDEO_BITSTREAM, 0, 0, 533000000, 256},
    {RATE, ART_VIDEO_APV, 0, 0, 533000000, 256},
    {DOMAIN, ART_VIDEO_CTL_DOMAIN, 0, 0, 0, 0},
    {CLOCK, ART_VIDEO_CTL, 0, 0, 0, 0},
    {CLOCK, ART_VIDEO_AXI0C, 0, 0, 0, 0},
    {CLOCK, ART_VIDEO_CTL_FREERUN, 0, 0, 0, 0},
    {CLOCK, ART_VIDEO_CTL_DEBUG, 0, 0, 0, 0},
    {DOMAIN, ART_VIDEO_CX_DOMAIN, 0, 0, 0, 0},
    {CLOCK, ART_VIDEO_CX_AXI0, 0, 0, 0, 0},
    {DOMAIN, ART_VIDEO_MM_DOMAIN, 0, 0, 0, 0},
    {CLOCK, ART_VIDEO_CTL_CPU_FREERUN, 0, 0, 0, 0},
    {DOMAIN, ART_VIDEO_CORE_DOMAIN, 0, 0, 0, 0},
    {DOMAIN, ART_VIDEO_VPP0_DOMAIN, 0, 0, 0, 0},
    {DOMAIN, ART_VIDEO_VPP1_DOMAIN, 0, 0, 0, 0},
    {CLOCK, ART_VIDEO_AXI0, 0, 0, 0, 0},
    {CLOCK, ART_VIDEO_CORE, 0, 0, 0, 0},
    {CLOCK, ART_VIDEO_BITSTREAM, 0, 0, 0, 0},
    {CLOCK, ART_VIDEO_VPP0, 0, 0, 0, 0},
    {CLOCK, ART_VIDEO_VPP1, 0, 0, 0, 0},
    {CLOCK, ART_VIDEO_VPP_GATING, 0, 0, 0, 0},
    {DOMAIN, ART_VIDEO_APV_DOMAIN, 0, 0, 0, 0},
    {CLOCK, ART_VIDEO_APV, 0, 0, 0, 0}};

// A coprocessor owns the clocks of the display. This holds what the running image
// needs, with bandwidth for two full layers on both panels at 120 Hz.
static const struct Step display[] = {
    MX_CX(256),
    {LEVEL, LEVEL_MXC, 0, 0, 256, 0},
    {LEVEL, LEVEL_DCX, 0, 0, 256, 0},
    {PATH, ART_DISPLAY_CONFIG_PATH, 0, 0, 0, 140000},
    {PATH, ART_DISPLAY_PATH, 0, 0, 3601429, 3601429}};

// The display driver releases the reset. TE stays connected.
static const struct Step panel1[] = {
    {PIN, 210, 0, 0, GPIO(0, 8, NONE, LO), GPIO(0, 2, DOWN, LO)},
    {PIN, 86, 0, 0, GPIO(1, 2, DOWN, IN), GPIO(1, 2, DOWN, IN)},
    {RAIL, RAIL_L12B, 0, 0, 1800, 1800},
    {RAIL, RAIL_L13B, MS(1), MS(3), 3000, 3000},
    {SWITCH, SWITCH_DISPLAY_PANEL_DVDD, MS(18), MS(3), 0, 0}};

static const struct Step panel2[] = {
    {PIN, 54, 0, 0, GPIO(0, 8, NONE, LO), GPIO(0, 2, DOWN, LO)},
    {PIN, 87, 0, 0, GPIO(1, 2, DOWN, IN), GPIO(1, 2, DOWN, IN)},
    {SWITCH, SWITCH_DISPLAY_PANEL_VDDIO_SEC, MS(3), MS(11), 0, 0},
    {SWITCH, SWITCH_DISPLAY_PANEL_VDDD_SEC, MS(3), MS(8), 0, 0},
    {SWITCH, SWITCH_DISPLAY_PANEL_VCI_SEC, MS(10), MS(3), 0, 0}};

// Order, voltages and waits of the vendor module files, see data/camera-power.json.
// Sensor, EEPROM and lens motor share their supplies, so each wait is the longest of
// the three. A switch also needs 100 us to ramp up. The vendor turns L5M of the wide
// camera off before three other supplies. Any other camera keeps it on at that point,
// so the plain reverse order is no new condition.
#define RAMP US(100)
#define BUS_PINS(sda, scl) {PIN, sda, 0, 0, GPIO(1, 2, NONE, IN), GPIO(0, 2, NONE, IN)}, \
    {PIN, scl, 0, 0, GPIO(1, 2, NONE, IN), GPIO(0, 2, NONE, IN)}
#define HELD(pin, drain) {PIN, pin, 0, drain, GPIO(0, 2, NONE, LO), GPIO(0, 2, DOWN, LO)}
#define MASTER_CLOCK(number, pin, settle, drain) {START, ART_GCC, 0, 0, 0, 0}, {START, ART_MCLKCC, 0, 0, 0, 0}, \
    {RATE, ART_CAMERA_MCLK##number, 0, 0, 19200000, 64}, \
    {PIN, pin, 0, 0, GPIO(1, 2, NONE, IN), GPIO(1, 2, DOWN, IN)}, \
    {CLOCK, ART_CAMERA_MCLK##number, settle, drain, 0, 0}
// The clock also stops before the reset, which the step in front of it asserts.
#define RELEASED(pin, settle) {PIN, pin, settle, 0, GPIO(0, 2, NONE, HI), GPIO(0, 2, NONE, HI)}

static const struct Step camera0[] = {
    HELD(112, 0),
    // Selects the interface of the sensor.
    {PIN, 73, 0, 0, GPIO(0, 2, NONE, HI), GPIO(0, 2, DOWN, LO)},
    {RAIL, RAIL_B2B, 0, 0, 3200, 3200},
    {SWITCH, SWITCH_CAMERA_WIDE_TELE_VAF, MS(10) + RAMP, MS(1), 0, 0},
    {RAIL, RAIL_S8F, MS(1), 0, 1000, 1000},
    {RAIL, RAIL_L5M, MS(3), MS(1), 1800, 1800},
    {SWITCH, SWITCH_CAMERA_WIDE_AVDD, MS(1) + RAMP, 0, 0, 0},
    {SWITCH, SWITCH_CAMERA_WIDE_AVDD1, MS(1) + RAMP, 0, 0, 0},
    {SWITCH, SWITCH_CAMERA_WIDE_DVDD, RAMP, 0, 0, 0},
    WRAPPER(3),
    {ENGINE, ART_QUP3_SE1, 0, 0, 0, 0},
    BUS_PINS(8, 9),
    HELD(112, 0),
    MASTER_CLOCK(1, 90, MS(1), 0),
    RELEASED(112, MS(12))};

static const struct Step camera0_ois[] = {
    {RAIL, RAIL_L11B, 0, MS(1), 1200, 1200},
    {SWITCH, SWITCH_CAMERA_WIDE_OIS, MS(10) + RAMP, MS(1), 0, 0}};

static const struct Step camera1[] = {
    HELD(7, 0),
    {RAIL, RAIL_B2B, MS(1), MS(1), 3200, 3200},
    {RAIL, RAIL_L4M, MS(5), MS(1), 2808, 2808},
    {RAIL, RAIL_L3M, MS(1), MS(1), 2800, 2800},
    {RAIL, RAIL_L5M, MS(5), MS(1), 1800, 1800},
    {RAIL, RAIL_L1M, MS(1), MS(1), 1104, 1104},
    WRAPPER(2),
    {ENGINE, ART_QUP2_SE1, 0, 0, 0, 0},
    BUS_PINS(4, 5),
    HELD(7, MS(1)),
    MASTER_CLOCK(4, 93, MS(1), MS(1)),
    RELEASED(7, MS(10))};

static const struct Step camera2[] = {
    HELD(3, 0),
    {RAIL, RAIL_B2B, MS(1), MS(1), 3200, 3200},
    {RAIL, RAIL_B1B, MS(1), MS(1), 3600, 3600},  // for the lens motor only
    {RAIL, RAIL_L14B, MS(5), MS(1), 2800, 2800},
    {RAIL, RAIL_L6M, MS(1), MS(1), 2800, 2800},
    {RAIL, RAIL_L5M, MS(5), MS(3), 1800, 1800},
    {RAIL, RAIL_L2M, MS(1), MS(1), 1104, 1104},
    WRAPPER(2),
    {ENGINE, ART_QUP2_SE0, 0, 0, 0, 0},
    BUS_PINS(0, 1),
    HELD(3, MS(1)),
    MASTER_CLOCK(2, 91, MS(1), MS(1)),
    RELEASED(3, MS(10))};

// This sensor leaves its reset before the clock starts.
static const struct Step camera3[] = {
    HELD(114, 0),
    {RAIL, RAIL_B2B, MS(1), MS(2), 3200, 3200},
    {SWITCH, SWITCH_CAMERA_WIDE_TELE_VAF, MS(10) + RAMP, MS(1), 0, 0},
    {RAIL, RAIL_S4C, MS(1), MS(1), 1952, 1952},
    {SWITCH, SWITCH_CAMERA_TELE_DOVDD, MS(1) + RAMP, MS(1), 0, 0},
    {RAIL, RAIL_L5M, MS(3), MS(1), 1800, 1800},
    {SWITCH, SWITCH_CAMERA_TELE_AVDD, MS(1) + RAMP, MS(1), 0, 0},
    {RAIL, RAIL_L18B, MS(1), MS(1), 1024, 1024},
    WRAPPER(3),
    {ENGINE, ART_QUP3_SE2, 0, 0, 0, 0},
    BUS_PINS(12, 13),
    {PIN, 114, MS(1), MS(1), GPIO(0, 2, NONE, HI), GPIO(0, 2, NONE, LO)},
    MASTER_CLOCK(3, 92, MS(13), MS(3))};

// The lens of the tele camera has one of two stabilizers. The device tree also asks for
// 3.3 V on L5M, where the sensors need 1.8 V. The vendor driver leaves out that step
// except on early boards. The first stabilizer does not use the reset.
static const struct Step camera3_ois_a[] = {
    {RAIL, RAIL_B1B, MS(1), MS(1), 3600, 3600},
    {SWITCH, SWITCH_CAMERA_TELE_OIS_IOVDD, MS(1) + RAMP, MS(1), 0, 0},
    {RAIL, RAIL_L7M, MS(1), 0, 3300, 3300},
    {SWITCH, SWITCH_CAMERA_TELE_OIS, MS(25) + RAMP, MS(1), 0, 0}};

static const struct Step camera3_ois_b[] = {
    HELD(192, 0),
    {RAIL, RAIL_B1B, MS(1), MS(1), 3600, 3600},
    {RAIL, RAIL_L7M, 0, 0, 3300, 3300},
    {SWITCH, SWITCH_CAMERA_TELE_OIS_IOVDD, RAMP, MS(1), 0, 0},
    {SWITCH, SWITCH_CAMERA_TELE_OIS, MS(2) + RAMP, MS(1), 0, 0},
    {PIN, 192, MS(1), MS(1), GPIO(0, 2, NONE, HI), GPIO(0, 2, NONE, LO)}};

// The camera subsystem at the level that lets the PHYs receive 2.5 Gbit/s per lane.
// The firmware leaves the limits of its memory ports in place.
static const struct Step isp[] = {
    MX_CX(64),
    {LEVEL, LEVEL_MMCX, 0, 0, 64, 0},
    {LEVEL, LEVEL_MXC, 0, 0, 64, 0},
    {PATH, ART_CAMERA_CONFIG_PATH, 0, 0, 0, 1},
    {PATH, ART_CAMERA_PATH, 0, 0, 3000000, 3000000},
    {START, ART_GCC, 0, 0, 0, 0},
    {START, ART_CAMCC, 0, 0, 0, 0},
    {CLOCK, ART_CAMERA_HF_AXI, 0, 0, 0, 0},
    {CLOCK, ART_CAMERA_SF_AXI, 0, 0, 0, 0},
    {DOMAIN, ART_CAM_TITAN_TOP_CX_DOMAIN, 0, 0, 0, 0},
    {DOMAIN, ART_CAM_TITAN_TOP_DOMAIN, 0, 0, 0, 0},
    {RATE, ART_CAM_TOP_AHB, 0, 0, 80000000, 64},
    {RATE, ART_CAM_TOP_FAST_AHB, 0, 0, 300000000, 64},
    {RATE, ART_CAMNOC_RT_AXI, 0, 0, 400000000, 64},
    {CLOCK, ART_CAM_TOP_AHB, 0, 0, 0, 0},
    {CLOCK, ART_CAM_CORE_AHB, 0, 0, 0, 0},
    {CLOCK, ART_CAM_TOP_FAST_AHB, 0, 0, 0, 0},
    {CLOCK, ART_CAMNOC_RT_AXI, 0, 0, 0, 0},
    {CLOCK, ART_CAMNOC_NRT_AXI, 0, 0, 0, 0},
    {CLOCK, ART_CAM_TITAN_MNOC_HF, 0, 0, 0, 0},
    {CLOCK, ART_CAM_TITAN_MNOC_SF, 0, 0, 0, 0}};

static const struct Step ife[] = {
    {RATE, ART_CAM_IFE_LITE_CPHY_RX, 0, 0, 480000000, 64},
    {RATE, ART_CAM_IFE_LITE_CSID, 0, 0, 480000000, 64},
    {RATE, ART_CAM_IFE_LITE, 0, 0, 400000000, 64},
    {CLOCK, ART_CAM_IFE_LITE_AHB, 0, 0, 0, 0},
    {CLOCK, ART_CAM_IFE_LITE_CSID, 0, 0, 0, 0},
    {CLOCK, ART_CAM_IFE_LITE_CPHY_RX, 0, 0, 0, 0},
    {CLOCK, ART_CAM_IFE_LITE, 0, 0, 0, 0},
    {CLOCK, ART_CAMNOC_RT_IFE_LITE, 0, 0, 0, 0}};

static const struct Step tpg[] = {
    {RATE, ART_CAM_CSID_CSIPHY_RX, 0, 0, 480000000, 64},
    {CLOCK, ART_CAM_CSID_CSIPHY_RX, 0, 0, 0, 0}};

#define CSIPHY(number, rail, low, high) static const struct Step csiphy##number[] = { \
    {RAIL, RAIL_L3D, 0, 0, 1200, 1256}, \
    {RAIL, rail, 0, 0, low, high}, \
    {RATE, ART_CAM_CSIPHY##number, 0, 0, 480000000, 64}, \
    {RATE, ART_CAM_CSI##number##PHYTIMER, 0, 0, 400000000, 64}, \
    {CLOCK, ART_CAM_CSIPHY##number, 0, 0, 0, 0}, \
    {CLOCK, ART_CAM_CSI##number##PHYTIMER, 0, 0, 0, 0}}
CSIPHY(1, RAIL_L1I, 880, 920);
CSIPHY(2, RAIL_L4D, 880, 880);
CSIPHY(3, RAIL_L1I, 880, 920);
CSIPHY(4, RAIL_L4D, 880, 880);

static const struct Step modem[] = {
    MX_CX(384),
    {LEVEL, LEVEL_MSS, 0, 0, 320, 0},
    {PATH, ART_MODEM_PATH, 0, 0, MOST, MOST},
    {PATH, ART_CRYPTO_PATH, 0, 0, MOST, MOST}};

static const struct Step adsp[] = {
    {LEVEL, LEVEL_LMX, 0, 0, 384, 0},
    {LEVEL, LEVEL_LCX, 0, 0, 384, 0},
    {PATH, ART_ADSP_PATH, 0, 0, MOST, MOST},
    {PATH, ART_CRYPTO_PATH, 0, 0, MOST, MOST}};

static const struct Step cdsp[] = {
    MX_CX(384),
    {LEVEL, LEVEL_MXC, 0, 0, 384, 0},
    {LEVEL, LEVEL_NSP, 0, 0, 256, 0},
    {PATH, ART_CDSP_PATH, 0, 0, MOST, MOST},
    {PATH, ART_CRYPTO_PATH, 0, 0, MOST, MOST}};

static const struct Step soccp[] = {
    MX_CX(64),
    {PATH, ART_SOCCP_PATH, 0, 0, MOST, MOST},
    {PATH, ART_SOCCP_CONFIG_PATH, 0, 0, MOST, MOST}};

// Published Goodix code waits 3 ms after IOVDD and 15 ms after AVDD. The Madrid
// drivers wait 0 and 15 ms for the main controller and 3 and 15 ms for the rear
// one, and at most 3 and 10 ms after turning them off.
static const struct Step touch1[] = {
    {LOW, SWITCH_TOUCH_AVDD, MS(13), 0, 0, 0},
    WRAPPER(4),
    {RAIL, RAIL_L10B, MS(3), 0, 1800, 1800},
    {SWITCH, SWITCH_TOUCH_AVDD, MS(15), MS(3), 0, 0},
    {ENGINE, ART_QUP4_SE0, 0, 0, 0, 0}};

static const struct Step touch2[] = {
    {LOW, SWITCH_TOUCH_AVDD_SECOND, MS(13), 0, 0, 0},
    WRAPPER(4),
    {SWITCH, SWITCH_TOUCH_IOVDD_SECOND, MS(3), 0, 0, 0},
    {SWITCH, SWITCH_TOUCH_AVDD_SECOND, MS(15), MS(3), 0, 0},
    {ENGINE, ART_QUP4_SE1, 0, 0, 0, 0}};

static const struct Step amps[] = {
    WRAPPER(1),
    {RAIL, RAIL_L15B, MS(3), 0, 1800, 1800},
    {ENGINE, ART_QUP1_SE3, 0, 0, 0, 0}};

// The battery feeds the haptic driver directly.
static const struct Step haptic[] = {
    WRAPPER(2),
    {ENGINE, ART_QUP2_SE4, 0, 0, 0, 0}};

// The battery feeds the charge pump and the gauge.
static const struct Step charger[] = {
    WRAPPER(1),
    {ENGINE, ART_QUP1_SE5, 0, 0, 0, 0},
    {PIN, 52, 0, 0, GPIO(1, 2, ART_PULL_I2C, IN), GPIO(0, 2, NONE, IN)},
    {PIN, 53, 0, 0, GPIO(1, 2, ART_PULL_I2C, IN), GPIO(0, 2, NONE, IN)},
    {PIN, 67, 0, 0, GPIO(0, 2, NONE, IN), GPIO(0, 2, NONE, IN)}};

enum { NOTHING = MDR_BLOCKS };
#define BLOCK(steps, parent) {steps, sizeof(steps) / sizeof(*(steps)), parent}
static const struct { const struct Step *steps; uint8_t count, parent; } blocks[MDR_BLOCKS] = {
    [MDR_UFS_BLOCK] = BLOCK(ufs, NOTHING),
    [MDR_UFS_RESET_BLOCK] = BLOCK(ufs_reset, MDR_UFS_BLOCK),
    [MDR_UFS_SYMBOLS_BLOCK] = BLOCK(ufs_symbols, MDR_UFS_BLOCK),
    [MDR_USB_BLOCK] = BLOCK(usb, NOTHING),
    [MDR_USB_PHY_BLOCK] = BLOCK(usb_phy, MDR_USB_BLOCK),
    [MDR_USB_SS_BLOCK] = BLOCK(usb_ss, MDR_USB_BLOCK),
    [MDR_USB_PIPE_BLOCK] = BLOCK(usb_pipe, MDR_USB_SS_BLOCK),
    [MDR_PCIE_BLOCK] = BLOCK(pcie, NOTHING),
    [MDR_PCIE_PIPE_BLOCK] = BLOCK(pcie_pipe, MDR_PCIE_BLOCK),
    [MDR_WLAN_BLOCK] = BLOCK(wlan, NOTHING),
    [MDR_BT_BLOCK] = BLOCK(bt, NOTHING),
    [MDR_GMU_BLOCK] = BLOCK(gmu, NOTHING),
    [MDR_VIDEO_BLOCK] = BLOCK(video, NOTHING),
    [MDR_DISPLAY_BLOCK] = BLOCK(display, NOTHING),
    [MDR_PANEL1_BLOCK] = BLOCK(panel1, NOTHING),
    [MDR_PANEL2_BLOCK] = BLOCK(panel2, NOTHING),
    [MDR_CAMERA0_BLOCK] = BLOCK(camera0, NOTHING),
    [MDR_CAMERA0_OIS_BLOCK] = BLOCK(camera0_ois, MDR_CAMERA0_BLOCK),
    [MDR_CAMERA1_BLOCK] = BLOCK(camera1, NOTHING),
    [MDR_CAMERA2_BLOCK] = BLOCK(camera2, NOTHING),
    [MDR_CAMERA3_BLOCK] = BLOCK(camera3, NOTHING),
    [MDR_CAMERA3_OIS_A_BLOCK] = BLOCK(camera3_ois_a, MDR_CAMERA3_BLOCK),
    [MDR_CAMERA3_OIS_B_BLOCK] = BLOCK(camera3_ois_b, MDR_CAMERA3_BLOCK),
    [MDR_ISP_BLOCK] = BLOCK(isp, NOTHING),
    [MDR_IFE_BLOCK] = BLOCK(ife, MDR_ISP_BLOCK),
    [MDR_TPG_BLOCK] = BLOCK(tpg, MDR_ISP_BLOCK),
    [MDR_CSIPHY1_BLOCK] = BLOCK(csiphy1, MDR_ISP_BLOCK),
    [MDR_CSIPHY2_BLOCK] = BLOCK(csiphy2, MDR_ISP_BLOCK),
    [MDR_CSIPHY3_BLOCK] = BLOCK(csiphy3, MDR_ISP_BLOCK),
    [MDR_CSIPHY4_BLOCK] = BLOCK(csiphy4, MDR_ISP_BLOCK),
    [MDR_MODEM_BLOCK] = BLOCK(modem, NOTHING),
    [MDR_ADSP_BLOCK] = BLOCK(adsp, NOTHING),
    [MDR_CDSP_BLOCK] = BLOCK(cdsp, NOTHING),
    [MDR_SOCCP_BLOCK] = BLOCK(soccp, NOTHING),
    [MDR_TOUCH1_BLOCK] = BLOCK(touch1, NOTHING),
    [MDR_TOUCH2_BLOCK] = BLOCK(touch2, NOTHING),
    [MDR_AMPS_BLOCK] = BLOCK(amps, NOTHING),
    [MDR_HAPTIC_BLOCK] = BLOCK(haptic, NOTHING),
    [MDR_CHARGER_BLOCK] = BLOCK(charger, NOTHING)};

// Every pin of the SoC that the kernel may touch. The drivers of the touch
// controllers, amplifiers, haptic motor and charger set those in the last four lines.
static const uint8_t pins[] = {
    0, 1, 3, 4, 5, 7, 8, 9, 12, 13, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 52, 53, 54, 60, 67, 73, 86, 87, 90,
    91, 92, 93, 102, 103, 104, 111, 112, 113, 114, 121, 159, 172, 178, 188, 189, 192, 193, 204, 210, 215, 216,
    28, 29, 30, 31, 48, 49, 50, 51, MDR_TOUCH_GPIOS,
    44, 45, 106, 107, 142, 151, 171, 184,
    208, 209, 222,
    105};

// What the finished steps of all blocks ask of one resource.
struct Need { unsigned users; uint32_t low, high, sum, peak; };

static struct Need need(const struct MdrSupply *s, unsigned kind, unsigned id)
{
    struct Need n = {0, 0, MOST, 0, 0};
    for (unsigned block = 0; block < MDR_BLOCKS; ++block) {
        for (unsigned i = 0; i < s->done[block]; ++i) {
            const struct Step *step = &blocks[block].steps[i];
            if ((step->kind != kind && (step->kind != KEEP || kind != RAIL)) || step->id != id) continue;
            ++n.users;
            if (step->low > n.low) n.low = step->low;
            if (step->high < n.high) n.high = step->high;
            n.sum = step->low > MOST - n.sum ? MOST : n.sum + step->low;
            if (step->high > n.peak) n.peak = step->high;
        }
    }
    return n;
}

// Several blocks can use it, so the firmware may have left it on for one of them.
static bool shared(unsigned kind, unsigned id)
{
    unsigned users = 0;
    for (unsigned block = 0; block < MDR_BLOCKS; ++block) {
        bool uses = false;
        for (unsigned i = 0; i < blocks[block].count; ++i)
            uses = uses || (blocks[block].steps[i].kind == kind && blocks[block].steps[i].id == id);
        users += uses;
    }
    return users > 1;
}

// Send a vote unless it is confirmed already.
static bool vote(struct MdrSupply *s, const struct ArtCommand *commands, unsigned count, unsigned value,
                 uint16_t *sent)
{
    if (!count) return false;
    if (*sent == value + 1) return true;
    // A request that is not confirmed can still take effect.
    *sent = 0;
    if (art_rsc_vote(s->rsc, commands, count) != ART_RSC_OK) return false;
    *sent = (uint16_t)(value + 1);
    return true;
}

static bool rail(struct MdrSupply *s, unsigned id)
{
    const struct Need n = need(s, RAIL, id);
    struct ArtResource resource;
    resource.address = s->rails[id];
    resource.kind = ART_VRM;
    struct ArtCommand commands[ART_VRM_COMMANDS];
    unsigned count;
    if (!n.users) {
        if (!s->released && shared(RAIL, id)) return true;
        count = art_vrm_off(&resource, commands);
    } else if (!rails[id].rail.min_uv) {
        count = art_buffer_on(&resource, commands);
    } else {
        // The lowest voltage that suits everyone
        if (n.low > n.high) return false;
        count = art_vrm_on(&resource, &rails[id].rail, n.low * 1000, rails[id].mode, commands);
    }
    return vote(s, commands, count, n.low, &s->rails_sent[id]);
}

static uint32_t highest(const struct MdrSupply *s, unsigned id)
{
    return s->levels[id].level_count ? s->levels[id].levels[s->levels[id].level_count - 1] : 0;
}

static bool level(struct MdrSupply *s, unsigned id)
{
    const struct Need n = need(s, LEVEL, id);
    const struct ArtResource *resource = &s->levels[id];
    uint32_t want = n.low > resource->levels[0] ? n.low : resource->levels[0];
    if (!s->released && shared(LEVEL, id)) {
        if (!n.users && id != LEVEL_MX) return true;
        want = highest(s, id);
    }
    // MX must not drop below CX, whose level is unknown until a vote is confirmed.
    if (id == LEVEL_MX && !s->levels_sent[LEVEL_CX]) want = highest(s, id);
    if (id == LEVEL_MX && s->mx_floor > want) want = s->mx_floor;
    if (id == LEVEL_CX && s->cx_floor > want) want = s->cx_floor;
    struct ArtCommand command;
    const unsigned count = art_arc_vote(resource, want, levels[id].high, want, &command);
    return vote(s, &command, count, count ? command.value : 0, &s->levels_sent[id]);
}

static bool set_pin(const struct MdrSupply *s, unsigned pin, uint32_t settings)
{
    const struct ArtPin config = {(uint8_t)settings, (uint8_t)(settings >> 8),
                                     (enum ArtPull)(settings >> 16 & 255), (enum ArtDrive)(settings >> 24)};
    return art_pin_set(&s->tlmm, pin, &config);
}

static bool set_switch(const struct MdrSupply *s, unsigned id, bool on)
{
    if (!switches[id].slave) return set_pin(s, switches[id].pin, GPIO(0, 2, NONE, on ? HI : LO));
    return s->spmi && art_pmic_pin_drive(s->spmi, &switches[id], on);
}

static bool pulse(struct MdrSupply *s, const struct Step *step)
{
    const bool device = step->kind == DEVICE;
    if (!(device ? art_ufs_device_reset(&s->tlmm, true) : art_reset(&s->clocks, step->id, true))) return false;
    s->sleep_us(s->context, step->low);
    return device ? art_ufs_device_reset(&s->tlmm, false) : art_reset(&s->clocks, step->id, false);
}

// The step counts as done while it turns on and no longer while it turns off.
static bool apply(struct MdrSupply *s, const struct Step *step, bool on)
{
    struct Need n;
    switch (step->kind) {
    case RAIL: return rail(s, step->id);
    case KEEP: return on || rail(s, step->id);
    case LEVEL: return level(s, step->id);
    case PATH:
        n = need(s, PATH, step->id);
        return art_bandwidth_set(&s->bandwidth, step->id, n.sum, n.peak);
    case SWITCH: return set_switch(s, step->id, need(s, SWITCH, step->id).users);
    case LOW: return !on || need(s, SWITCH, step->id).users || set_switch(s, step->id, false);
    case PIN: return set_pin(s, step->id, on ? step->low : step->high);
    case START: return !on || art_clocks_start(&s->clocks, step->id);
    case DOMAIN: return on ? art_domain_on(&s->clocks, step->id) : art_domain_off(&s->clocks, step->id);
    case CLOCK: return on ? art_clock_on(&s->clocks, step->id) : art_clock_off(&s->clocks, step->id);
    // A rate without a clock keeps its PLL running, which needs the levels.
    case RATE: return on ? art_clock_rate(&s->clocks, step->id, step->low, step->high)
                         : art_clock_forget(&s->clocks, step->id);
    case PHY: return art_clock_from_phy(&s->clocks, step->id, on);
    case RESET: return !on || pulse(s, step);
    case DEVICE: return on ? pulse(s, step) : art_ufs_device_reset(&s->tlmm, true);
    case PARK: return true;
    default: return on ? art_qup_on(&s->qup, step->id) : art_qup_off(&s->qup, step->id);
    }
}

// A step that cannot work cannot be undone either.
static bool possible(const struct MdrSupply *s, const struct Step *step)
{
    switch (step->kind) {
    case RAIL: case KEEP: return s->rails[step->id];
    case LEVEL: return s->levels[step->id].level_count;
    case SWITCH: case LOW: return !switches[step->id].slave || s->spmi;
    default: return true;
    }
}

static void wait(const struct MdrSupply *s, unsigned tens)
{
    if (tens) s->sleep_us(s->context, tens * 10u);
}

bool mdr_supply_open(struct MdrSupply *s, const struct MdrSupplyOwner *o)
{
    if (!s || s->rsc || !o || !o->rsc || !o->sleep_us || !art_tlmm_open(&s->tlmm, &o->tlmm, pins, sizeof(pins)) ||
        !art_qup_open(&s->qup, &o->clocks[ART_GCC])) return false;
    for (unsigned i = 0; i < RAILS; ++i) {
        struct ArtResource found;
        const bool ok = !art_cmd_db_find(o->cmd_db, o->cmd_db_bytes, rails[i].name, &found) &&
                        found.kind == ART_VRM;
        s->rails[i] = ok ? found.address : 0;
    }
    // Only an ARC resource has levels.
    for (unsigned i = 0; i < LEVELS; ++i)
        if (art_cmd_db_find(o->cmd_db, o->cmd_db_bytes, levels[i].name, &s->levels[i])) s->levels[i].level_count = 0;
    // These two refuse to open twice, so nothing may fail after them.
    if (!s->bandwidth.rsc && !art_bandwidth_open(&s->bandwidth, o->rsc, o->cmd_db, o->cmd_db_bytes)) return false;
    if (!art_clocks_open(&s->clocks, o->clocks)) return false;
    s->spmi = o->spmi;
    s->sleep_us = o->sleep_us;
    s->context = o->context;
    s->rsc = o->rsc;
    return true;
}

bool mdr_supply_is_on(const struct MdrSupply *s, unsigned block)
{
    return s && s->rsc && block < MDR_BLOCKS && s->ready[block];
}

bool mdr_supply_is_off(const struct MdrSupply *s, unsigned block)
{
    return s && s->rsc && block < MDR_BLOCKS && !s->done[block];
}

// Whether the kit has undone a clock or domain that failed. It cannot while the registers
// do not answer. No other block uses the same one.
static bool undone(const struct MdrSupply *s, const struct Step *step)
{
    return step->kind == CLOCK ? art_clock_idle(&s->clocks, step->id)
                               : step->kind == DOMAIN && art_domain_idle(&s->clocks, step->id);
}

bool mdr_supply_on(struct MdrSupply *s, unsigned block)
{
    if (!s || !s->rsc || block >= MDR_BLOCKS || s->done[block] ||
        (blocks[block].parent != NOTHING && !mdr_supply_is_on(s, blocks[block].parent))) return false;
    for (unsigned i = 0; i < blocks[block].count; ++i) if (!possible(s, &blocks[block].steps[i])) return false;
    while (s->done[block] < blocks[block].count) {
        const struct Step *step = &blocks[block].steps[s->done[block]++];
        if (!apply(s, step, true)) {
            if (undone(s, step)) {
                --s->done[block];
                // A clock may have run for a moment.
                wait(s, step->drain);
            }
            mdr_supply_off(s, block);
            return false;
        }
        wait(s, step->settle);
    }
    s->ready[block] = true;
    return true;
}

// The first supply may fall before a start has reached all of them.
static bool park(struct MdrSupply *s, unsigned block)
{
    for (unsigned i = 0; i < s->done[block]; ++i) {
        const struct Step *step = &blocks[block].steps[i];
        if (step->kind != PARK) continue;
        if (!art_ufs_device_reset(&s->tlmm, true)) return false;
        wait(s, step->drain);
    }
    return true;
}

bool mdr_supply_off(struct MdrSupply *s, unsigned block)
{
    if (!s || !s->rsc || block >= MDR_BLOCKS) return false;
    for (unsigned i = 0; i < MDR_BLOCKS; ++i) if (blocks[i].parent == block && s->done[i]) return false;
    s->ready[block] = false;
    if (!park(s, block)) return false;
    while (s->done[block]) {
        const struct Step *step = &blocks[block].steps[--s->done[block]];
        if (!apply(s, step, false)) {
            ++s->done[block];
            return false;
        }
        if (step->kind != PARK) wait(s, step->drain);
    }
    return true;
}

bool mdr_supply_reset(struct MdrSupply *s, unsigned block)
{
    if (!s || !s->rsc || block >= MDR_BLOCKS) return false;
    for (unsigned asserted = 2; asserted--;) {
        unsigned longest = 0;
        for (unsigned i = 0; i < s->done[block]; ++i) {
            const struct Step *step = &blocks[block].steps[i];
            if (step->kind != RESET) continue;
            if (!art_reset(&s->clocks, step->id, asserted)) return false;
            const unsigned tens = asserted ? US(step->low) : step->settle;
            if (tens > longest) longest = tens;
        }
        wait(s, longest);
    }
    return true;
}

bool mdr_supply_release(struct MdrSupply *s, uint32_t mx_floor, uint32_t cx_floor)
{
    if (!s || !s->rsc || cx_floor < levels[LEVEL_CX].low || cx_floor > mx_floor || mx_floor > highest(s, LEVEL_MX) ||
        cx_floor > highest(s, LEVEL_CX)) return false;
    // MX rises before CX. The firmware may have left it below the new level.
    if (mx_floor > s->mx_floor) s->mx_floor = mx_floor;
    if (!level(s, LEVEL_MX)) return false;
    s->mx_floor = mx_floor;
    s->cx_floor = cx_floor;
    s->released = true;
    bool ok = art_bandwidth_release(&s->bandwidth);
    // A level or rail that the database lacks has no vote to drop.
    for (unsigned i = 0; i < LEVELS; ++i)
        if (i != LEVEL_MX && shared(LEVEL, i) && s->levels[i].level_count) ok = level(s, i) && ok;
    ok = level(s, LEVEL_MX) && ok;
    for (unsigned i = 0; i < RAILS; ++i) if (shared(RAIL, i) && s->rails[i]) ok = rail(s, i) && ok;
    return ok;
}
