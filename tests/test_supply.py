# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Run every supply sequence of the board and check each step against the device tree."""
import ctypes
import json
import re
import struct
import sys
import tempfile
import unittest

from sequence import HOST_FLAGS, INCLUDE, KITS, PACKAGE, ROOT, compile_all, shared_library
from tree import GPIO, board_tree

NO_RSC, NO_SLEEP, NO_GCC, NO_TLMM, NO_SPMI, AGAIN, NO_OWNER = (1 << i for i in range(7))
KINDS = "RAIL KEEP LEVEL PATH SWITCH LOW PIN START DOMAIN CLOCK RATE PHY RESET DEVICE PARK ENGINE".split()
ARC, VRM, BCM = 3, 4, 5
LEVELS = (0, 16, 48, 50, 52, 56, 64, 128, 144, 192, 256, 320, 384, 416, 448)
# Resource, unit and width of every bandwidth vote
BANDWIDTH = {"SN0": (600000, 32), "SN2": (600000, 32), "SN3": (200000, 8), "SH0": (600000, 32), "SH1": (1000, 4),
             "MC0": (1000, 4), "MM0": (600000, 32), "MM1": (1000, 4), "CN0": (1000, 4), "CN1": (1000, 4),
             "LP0": (600000, 32), "CO0": (1000, 4), "CE0": (600000, 32), **{f"QUP{i}": (1, 4) for i in range(1, 5)}}
BUFFERS = {"C8A_E0", "C1A_E0"}
# A failed call has no effect, one that was not confirmed, or one that comes later.
REFUSED, LOST, LATE = range(3)
BUSY, UNKNOWN = 3, 5


# The blocks that turn a node on. Nodes below it belong to the same blocks.
WIDE, FRONT, ULTRA, TELE = CAMERAS = ("/soc/geniqup@19c0000/i2c@1984000", "/soc/geniqup@8c0000/i2c@884000",
                                      "/soc/geniqup@8c0000/i2c@880000", "/soc/geniqup@19c0000/i2c@1988000")
MAIN_TOUCH = "/soc/geniqup@1ac0000/spi@1a80000/goodix_gt9926@0"
REAR_TOUCH = "/soc/geniqup@1ac0000/spi@1a84000/goodix_gt9615v@0"
HAPTIC = "/soc/geniqup@8c0000/i2c@890000/haptic_hv@5A"
TLMM = "/soc/pinctrl@f000000"
OWNERS = {
    "/soc/ufsphy_mem@1d80000": "UFS UFS_RESET UFS_SYMBOLS", "/soc/ufshc@1d84000": "UFS UFS_RESET UFS_SYMBOLS",
    "/soc/ssusb@a600000": "USB", "/soc/phy@fe3000": "USB USB_PHY", "/soc/phy@fe8000": "USB_SS USB_PIPE",
    "/soc/arbiter@c400000/spmi@c437000/qcom,pmih010x@7/eusb2-repeater@fd00": "USB",
    "/soc/pcie@1c00000": "PCIE PCIE_PIPE", "/soc/qcom,cnss-fig@b0000000": "WLAN", "/soc/bt_fig": "BT",
    "/soc/geniqup@19c0000/spi@1990000": "WLAN", "/soc/geniqup@19c0000/spi@1994000": "BT",
    **{f"/soc/{name}": "GMU" for name in (
        "qcom,kgsl-3d0@3d00000", "kgsl-smmu@3da0000", "qcom,gmu@3d37000", "qcom,kgsl-iommu@3da0000",
        "clock-controller@3d90000", "clock-controller@3d68024")},
    "/soc/qcom,vidc@2000000": "VIDEO", "/soc/clock-controller@20f0000": "VIDEO",
    "/soc/qcom,mdss_mdp@0": "DISPLAY",
    "/soc/qcom,dsi-display-primary": "PANEL1", "/soc/qcom,dsi-display-secondary": "PANEL2",
    WIDE: "CAMERA0", WIDE + "/qcom,ois0": "CAMERA0_OIS", FRONT: "CAMERA1", ULTRA: "CAMERA2", TELE: "CAMERA3",
    TELE + "/qcom,ois3": "CAMERA3_OIS_A CAMERA3_OIS_B",
    "/soc/geniqup@19c0000": "CAMERA0", "/soc/geniqup@8c0000": "CAMERA1", "/soc/clock-controller@1760000": "CAMERA0",
    "/soc/qcom,csid-lite0@92d3000": "IFE", "/soc/qcom,ife-lite0@92dc000": "IFE", "/soc/qcom,tpg13@93fd000": "TPG",
    **{f"/soc/qcom,csiphy{i}@{0x9523000 + 0x2000*i:X}": f"CSIPHY{i}" for i in range(1, 5)},
    "/soc/clock-controller@956d000": "ISP",
    "/soc/remoteproc-mss@04000000": "MODEM", "/soc/remoteproc-adsp@07000000": "ADSP",
    "/soc/remoteproc-cdsp@26300000": "CDSP", "/soc/remoteproc-soccp@a0480000": "SOCCP",
    "/soc/geniqup@1ac0000": "TOUCH1", MAIN_TOUCH.rsplit("/", 1)[0]: "TOUCH1", REAR_TOUCH.rsplit("/", 1)[0]: "TOUCH2",
    "/soc/geniqup@ac0000": "AMPS", "/soc/geniqup@ac0000/i2c@a8c000": "AMPS", HAPTIC.rsplit("/", 1)[0]: "HAPTIC",
    "/soc/geniqup@ac0000/i2c@a94000": "CHARGER"}
# Nothing turns these on yet.
LEFT_OUT = {
    "/soc/interconnect@f00000": "clocks for quality of service settings that the firmware made",
    "/soc/interconnect@16c0000": "the same",
    "/soc/spf_core_platform": "the firmware of the ADSP owns the audio core",
    "/soc/pcie@1c18000": "no device is connected"}
GCC, TCSR, GPUCC, VIDEOCC, MCLKCC, CAMCC, GXCC = (f"clock-controller@{at}" for at in (
    "100000", "3b13040", "3d90000", "20f0000", "1760000", "956d000", "3d68024"))
CRYSTAL, KIT_OWNS = "the crystal is always on", "the clock kit turns it on with the clocks that need it"
FIRMWARE = "the firmware of the GMU turns it on"
# What the clocks, resets and domains of the tree are in the kit, or why there is none
CLOCKS = {
    ("clock-controller", 0): CRYSTAL, ("clock-controller", 1): CRYSTAL, ("sleep_clk",): CRYSTAL,
    ("clock-controller", 4): "RAIL C8A_E0", ("clock-controller", 6): "RAIL C1A_E0",
    ("power-controller@c300000",): "debug only",
    (GCC, 168): "UFS_AXI", (GCC, 2): "UFS_AGGRE", (GCC, 167): "UFS_AHB", (GCC, 183): "UFS_UNIPRO",
    (GCC, 171): "UFS_ICE", (GCC, 174): "UFS_PHY_AUX", (TCSR, 2): "UFS_REF",
    (GCC, 181): "UFS_TX0", (GCC, 177): "UFS_RX0", (GCC, 179): "UFS_RX1",
    (GCC, 182): "PHY UFS_TX0", (GCC, 178): "PHY UFS_RX0", (GCC, 180): "PHY UFS_RX1",
    ("ufs_phy_tx_symbol_0_clk",): "PHY UFS_TX0", ("ufs_phy_rx_symbol_0_clk",): "PHY UFS_RX0",
    ("ufs_phy_rx_symbol_1_clk",): "PHY UFS_RX1",
    (GCC, 185): "USB_MASTER", (GCC, 12): "USB_CFG", (GCC, 1): "USB_AGGRE", (GCC, 187): "USB_UTMI",
    (GCC, 190): "USB_SLEEP", (TCSR, 3): "USB2_REF", (TCSR, 4): "USB3_REF", (GCC, 191): "USB_PHY_AUX",
    (GCC, 193): "USB_PHY_COM", (GCC, 194): "USB_PIPE", (GCC, 195): "PHY USB_PIPE",
    ("usb3_phy_wrapper_gcc_usb30_pipe_clk",): "PHY USB_PIPE",
    (GCC, 36): "GPU_MEMNOC", (GPUCC, 0): "GPU_AHB", (GPUCC, 3): "GPU_GMU", (GPUCC, 5): CRYSTAL,
    (GPUCC, 13): "GPU_SMMU", (GPUCC, 17): "GPU_HUB", (GPUCC, 20): "GPU_MXG_AHB", (GCC, 37): KIT_OWNS,
    (GCC, 38): KIT_OWNS,
    (GCC, 198): "VIDEO_AXI0C", (GCC, 197): "VIDEO_AXI0", (GCC, 196): "START VIDEOCC",
    **{(VIDEOCC, number): name for number, name in (
        (15, "VIDEO_CTL"), (19, "VIDEO_CTL_FREERUN"), (17, "VIDEO_CTL_CPU_FREERUN"), (18, "VIDEO_CTL_DEBUG"),
        (2, "VIDEO_CX_AXI0"), (9, "VIDEO_VPP_GATING"), (5, "VIDEO_CORE"), (13, "VIDEO_BITSTREAM"), (8, "VIDEO_VPP0"),
        (10, "VIDEO_VPP1"), (11, "VIDEO_APV"), (16, "RATE VIDEO_CTL"), (6, "RATE VIDEO_CORE"),
        (14, "RATE VIDEO_BITSTREAM"), (12, "RATE VIDEO_APV"))},
    (GCC, 5): "START MCLKCC", (GCC, 6): "START CAMCC", **{(MCLKCC, 2 + 2*i): f"CAMERA_MCLK{i}" for i in range(1, 5)},
    **{(CAMCC, number): name for number, name in (
        (58, "CAM_IFE_LITE_AHB"), (62, "CAM_IFE_LITE_CSID"), (61, "CAM_IFE_LITE_CPHY_RX"), (59, "CAM_IFE_LITE"),
        (11, "CAMNOC_RT_IFE_LITE"), (40, "CAM_CSID_CSIPHY_RX"), (63, "RATE CAM_IFE_LITE_CSID"),
        (60, "RATE CAM_IFE_LITE"))},
    **{(CAMCC, 41 + i): f"CAM_CSIPHY{i}" for i in range(1, 5)},
    **{(CAMCC, 26 + 2*i): f"CAM_CSI{i}PHYTIMER" for i in range(1, 5)},
    **{(CAMCC, 27 + 2*i): f"RATE CAM_CSI{i}PHYTIMER" for i in range(1, 5)},
    (CAMCC, 22): "RATE",   # one root that the PHYs and receivers share
    **{(GCC, number): "ENGINE" for number in range(153, 161)},   # the wrappers
    **{(GCC, number): "ENGINE " + name for number, name in (
        (131, "QUP3_SE1"), (133, "QUP3_SE2"), (117, "QUP2_SE1"), (115, "QUP2_SE0"), (137, "QUP3_SE4"),
        (139, "QUP3_SE5"), (103, "QUP1_SE3"), (107, "QUP1_SE5"), (123, "QUP2_SE4"), (143, "QUP4_SE0"),
        (145, "QUP4_SE1"))}}
RESETS = {
    (GCC, 31): "UFS", ("ufshc@1d84000", 0): "the controller resets its PHY by a register", (GCC, 32): "USB",
    (GCC, 26): "USB2_PHY", (GCC, 35): "USB3_PHY", (GCC, 33): "USB3_COMMON", (GCC, 6): "PCIE", (GCC, 9): "PCIE_PHY",
    (GCC, 40): "VIDEO_AXI0C", (VIDEOCC, 9): "VIDEO_CTL_FREERUN"}
DOMAINS = {
    (GCC, 5): "UFS", (GCC, 4): "UFS_PHY", (GCC, 6): "USB", (GCC, 7): "USB_PHY", (GCC, 1): "PCIE_PHY",
    (GPUCC, 0): "GPU_CX", (GPUCC, 1): "GPU_CX", (GPUCC, 2): "GPU_CX", (GPUCC, 3): "GPU_MXG", (GXCC, 0): FIRMWARE,
    (CAMCC, 7): "CAM_TITAN_TOP", **{(VIDEOCC, number): "VIDEO_" + name for number, name in enumerate(
        ("CX", "MM", "CORE", "VPP0", "VPP1", "APV", "CTL"))}}
# From port to port. Two blocks use the one between the system cache and the memory.
PATHS = {
    (65, 514): "UFS", (3, 545): "UFS_CONFIG", (4003, 4512): "PCIE", (1, 514): "GPU_SMMU", (20, 514): "GPU",
    (3, 529): "VIDEO_CONFIG", (6, 514): "VIDEO MODEM", (39, 553): "VIDEO_CACHE", (59, 561): "PCIE_LINK",
    (33, 514): "PCIE",
    (13, 514): "CAMERA", (66, 514): "USB", (66, 526): "USB_IPA", (3, 546): "USB_CONFIG", (25, 514): "ADSP",
    (31, 514): "CDSP", (58, 514): "SOCCP", (3, 542): "SOCCP_CONFIG", (55, 514): "CRYPTO",
    **{(50 + i, 574 + i): f"QUP{i}" for i in range(1, 5)}, **{(3, 535 + i): "QUP_CONFIG" for i in range(1, 5)},
    **{(port, 514): "QUP" for port in (57, 8, 9, 10)}}
# Supplies that no block turns on
SUPPLIES = {("/soc/qcom,cnss-fig@b0000000", "wcal-pbs-supply"):
                "a service of the PMIC that the vendor driver does not use",
            ("/soc/clock-controller@3d68024", "vdd_gfx-supply"): FIRMWARE,
            (TELE + "/qcom,ois3", "cam_v_custom3-supply"):
                "3.3 V on L5M, which the sensors use at 1.8 V. The vendor driver skips it except on early boards."}
# What a setting of the camera sequences stands for in the device tree
SETTINGS = {"VANA": "cam_vana", "VDIG": "cam_vdig", "VIO": "cam_vio", "VAF": "cam_vaf", "BOB": "cam_bob",
            "BOB2": "cam_bob2", **{f"CUSTOM_REG{i}": f"cam_v_custom{i}" for i in (1, 2, 3)}}
# The devices of the tele module disagree about VIO. The others of the board can keep that
# supply on, so the wide camera does not turn it off as early.
LOOSE = {("tele", "eeprom", "up"), ("tele", "eeprom", "down"), ("tele", "actuator", "up"), ("tele", "actuator", "down"),
         ("wide", "sensor", "down"), ("wide", "eeprom", "down")}
# Pins without a step
PINS = {**{pin: "an interrupt of a driver to come" for pin in (16, 84, 97, 98, 179)},
        89: "the reset of the power supply in the main panel, which no block drives yet",
        155: "only read by a driver to come", 156: "only read by a driver to come", 226: "DEVICE"}

TREE = None   # the device tree of the board


def setUpModule():
    global TREE
    TREE = board_tree()


def short(header, kind, suffix=""):
    """Enumerators of a header in their order, without the common parts and the count at the end."""
    text = re.sub(r"//.*", "", header.read_text("utf8"))
    names = [name.strip() for name in re.search(rf"enum {kind} {{(.*?)}}", text, re.S)[1].split(",") if name.strip()]
    return [re.sub(f"^(ART|MDR)_|{suffix}$", "", name) for name in names[:-1]]


def listed(entry):
    """Entries of a table that ends with a null."""
    found = []
    while value := entry(len(found)):
        found.append(value)
    return found


def regulators(kind):
    """Regulator nodes of the tree by the name of their resource."""
    return {node.strings("qcom,resource-name")[0]: node for node in TREE.nodes.values()
            if node.strings("compatible") == [f"qcom,rpmh-{kind}-regulator"]}


def bank(node):
    """The number of a pin controller in the switch table."""
    path = TREE.path(node)
    return 0 if path == TLMM else node.parent.cells("reg")[0] + 32 * ("/spmi@c437000/" in path)
def supply(node):
    """Kind and name of what feeds the users of a regulator."""
    if "gpio" in node.properties:
        provider, (pin, _) = TREE.reference(node, "gpio")
        return "SWITCH", (bank(provider), pin)
    name, = node.parent.strings("qcom,resource-name")
    return "LEVEL" if node.parent.strings("compatible") == ["qcom,rpmh-arc-regulator"] else "RAIL", name


class Step(ctypes.Structure):
    _fields_ = [("kind", ctypes.c_uint8), ("id", ctypes.c_uint8), ("settle", ctypes.c_uint16),
                ("drain", ctypes.c_uint16), ("low", ctypes.c_uint32), ("high", ctypes.c_uint32)]


class PmicPin(ctypes.Structure):
    _fields_ = [(name, ctypes.c_uint8) for name in ("slave", "pin", "supply", "strength")]


EVENT = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32)


def database(without=(), levels=None):
    """A command database with every resource of the board at invented addresses."""
    arc = []
    for name in sorted(regulators("arc")):
        values = (levels or {}).get(name, LEVELS)
        arc.append((name, struct.pack(f"<{len(values)}H", *values)))
    vrm = [(name, b"") for name in sorted(regulators("vrm")) + sorted(BUFFERS)]
    bcm = [(name, struct.pack("<IH", *row)) for name, row in BANDWIDTH.items()]
    area, records, addresses = bytearray(), b"", {}
    for kind, entries in ((ARC, arc), (VRM, vrm), (BCM, bcm)):
        entries = [entry for entry in entries if entry[0] not in without]
        heads, aux, rows = len(area), bytearray(), b""
        for i, (name, value) in enumerate(entries):
            address = kind << 16 | (i + 1) * 16
            addresses[address] = name
            rows += struct.pack("<8s3I2H", name.encode(), 0, 0, address, len(value), len(aux))
            aux += value
        area += rows + aux
        records += struct.pack("<8H", kind, heads, heads + 24 * len(entries), len(entries), 0x100, 0, 0, 0)
    return struct.pack("<2I", 1, 0x0c0330db) + records.ljust(128, b"\0") + bytes(8) + bytes(area), addresses


class Board:
    """Takes every call of the kit, keeps what is on and checks what depends on it."""
    current = None   # the one that the library calls, which has room for a single board
    callback = EVENT(lambda *values: Board.current.event(*values))

    def __init__(self, lib, facts, flags=0, **options):
        self.lib, self.facts = lib, facts
        self.db, self.addresses = database(**options)
        self.errors, self.trace = [], []
        self.calls, self.fail, self.how, self.dead = 0, 0, REFUSED, False
        self.released = self.turning_on = False
        self.block = None
        self.now, self.changes = 0, []   # in us, what goes on or off
        self.batch, self.late = [], None
        self.rails, self.levels, self.bandwidth = {}, {}, {}   # only what was voted for
        self.switches, self.pins, self.domains, self.clocks, self.rates = {}, {}, {}, {}, {}
        self.phys, self.resets, self.engines, self.started = set(), set(), {}, set()
        self.held, self.held_at = None, 0   # whether the storage device is in reset, and since when
        self.asserted = {}   # when each reset began
        self.half = set()  # clocks and domains that can only be turned off
        self.resetting = False
        Board.current = self
        self.opened = lib.test_open(self.callback, self.db, len(self.db), flags)

    def rule(self, ok, text):
        if not ok and len(self.errors) < 5:
            self.errors.append(f"{self.facts.names[self.block] if self.block is not None else None}: {text}")

    def event(self, what, a, b, c):
        try:
            return self.take(what.decode(), a, b, c)
        except Exception as error:   # it would be lost in the callback
            self.errors.append(repr(error))
            return 0

    def take(self, what, a, b, c):
        if what == "sleep":
            self.rule(a and not b, "sleep")
            self.trace.append((self.lib.test_done(self.block), a))
            self.now += a
            return 1
        if what == "command":
            self.batch.append((a, b))
            return 1
        if what == "idle":
            return not (self.domains if b else self.clocks).get(a)
        self.calls += 1
        late, self.late = self.late, None
        if late:
            getattr(self, late[0])(*late[1])
        batch, self.batch = self.batch, []
        failed = self.dead or self.calls == self.fail
        values = (batch,) if what == "vote" else (a, b, c)
        counted = what in ("clock", "domain")
        if counted:
            # Only the first user can fail to start and only the last one to stop. The kit
            # withdraws a failed start, except when its registers stopped answering.
            count = (self.clocks if what == "clock" else self.domains).get(a, 0)
            half = (what, a) in self.half
            failed = failed and count == (0 if b and not half else 1)
            if half:
                if b:   # another block left it like this
                    return 0
                if not failed:
                    self.half.remove((what, a))
            elif failed and (not b or self.how != REFUSED):
                self.half.add((what, a))
                if b:
                    getattr(self, what)(a, b, c)
        elif failed and self.how == LATE:
            self.late = what, values
        if not failed or (self.how == LOST and not counted):
            getattr(self, what)(*values)
            # The storage device goes into reset again before the step that was not confirmed.
            self.check(what == "device" and not self.turning_on)
        if what == "vote":
            return 0 if not failed else BUSY if self.how == REFUSED else UNKNOWN
        return not failed

    def change(self, key, value):
        self.changes.append((key, value, self.now))

    # What is on

    def vote(self, batch):
        names = {self.addresses.get(address & ~15) for address, _ in batch}
        self.rule(len(names) == 1, f"mixed vote {names}")
        name, = names
        kind = batch[0][0] >> 16
        if kind == BCM:
            self.rule(len(batch) == 1, "bandwidth vote")
            self.bandwidth[name] = batch[0][1]
        elif kind == ARC:
            (_, at), = batch
            shared = len(self.facts.users["LEVEL", name]) > 1
            if not self.released and shared:
                self.rule(at == len(LEVELS) - 1, f"{name} lowered before the release")
            self.levels[name] = LEVELS[at]
            self.rule(self.levels.get("cx.lvl", 0) <= self.levels.get("mx.lvl", 0), "CX above MX")
            for clock, hz in self.rates.items():
                if name in self.facts.clock_levels(clock):
                    self.rule(LEVELS[at] >= self.facts.levels_of(clock, hz), f"{name} too low for clock {clock}")
        elif name in BUFFERS:
            (address, value), = batch
            self.change(name, value)
            self.rule(value or self.parked(name), f"{name} off below a running storage device")
            self.rule(address & 15 == 4 and value <= 1, "buffer")
            self.rails[name] = 1 if value else None
        else:
            values = {address & 15: value for address, value in batch}
            on = values[4]
            self.change(name, values[0] if on else 0)
            self.rule([address & 15 for address, _ in batch][-1] == 4, "enable comes last")
            if not on:
                self.rule(self.parked(name), f"{name} off below a running storage device")
                self.rule(len(batch) == 1 and (self.released or len(self.facts.users["RAIL", name]) == 1),
                          f"{name} off before the release")
                self.rails[name] = None
                for child in self.facts.children.get(name, ()):
                    self.rule(not self.rails.get(child), f"{name} off below {child}")
            else:
                low, high = self.facts.ranges[name]
                self.rule(low <= values[0] <= high, f"{name} at {values[0]} mV")
                self.rule((8 in values) == (name in self.facts.moded) and values.get(8, 7) in (5, 7), name + " mode")
                for parent in self.facts.parents.get(name, ()):
                    self.rule(self.rails.get(parent), f"{name} on without {parent}")
                self.rails[name] = values[0]

    def parked(self, name):
        """The storage device is in reset for long enough, or does not lose this supply."""
        return (self.block != self.facts.block("UFS") or name not in self.facts.storage or
                self.held and self.now - self.held_at >= 10)

    def drive(self, key, high):
        self.change(key, high)
        self.switches[key] = high

    def pin(self, number, settings, _):
        self.rule(number in self.facts.pins, f"pin {number} is not listed")
        function, milliamps, drive = settings & 255, settings >> 8 & 255, settings >> 24
        self.rule(not function or not drive, f"pin {number}")
        if (0, number) in self.facts.switched:
            self.rule((function, milliamps, settings >> 16 & 255) == (0, 2, 0) and drive, f"switch {number}")
            self.drive((0, number), drive == 2)
        else:
            self.change(number, drive - 1 if drive else None)
            self.pins[number] = settings

    def pmic(self, at, high, setting):
        key = at >> 8, at & 255
        self.rule((setting >> 8, setting & 255) == self.facts.switched[key], f"PMIC pin {key}")
        self.drive(key, bool(high))

    def start(self, block, *_):
        for name in self.facts.controllers[block]:
            self.rule(self.levels.get(name, 0) >= 48, f"controller {block} without {name}")
        self.started.add(block)

    def domain(self, domain, on, _):
        count = self.domains.get(domain, 0) + (1 if on else -1)
        self.rule(count >= 0, f"domain {domain} count")
        self.rule(self.facts.domain_block(domain) in self.started, f"domain {domain} before its controller")
        self.domains[domain] = count

    def rate(self, clock, hz, level):
        needed = self.facts.levels_of(clock, hz)
        for name in self.facts.clock_levels(clock):
            self.rule(self.levels.get(name, 0) >= level >= needed, f"clock {clock} at {hz} Hz without {name}")
        self.rates[clock] = hz

    def forget(self, clock, *_):
        self.rule(not self.clocks.get(clock), f"clock {clock} runs without a rate")
        self.rates.pop(clock, None)

    def clock(self, clock, on, _):
        name = self.facts.clocks[clock]
        count = self.clocks.get(clock, 0) + (1 if on else -1)
        self.rule(count >= 0, f"{name} count")
        self.rule(self.facts.clock_block(clock) in self.started, f"{name} before its controller")
        if on:
            self.rule(clock in self.rates or name not in self.facts.rated, f"{name} without a rate")
            self.rule(clock in self.phys or name not in self.facts.symbols, f"{name} without its PHY")
        self.change(name, self.rates.get(clock, 1) if on else 0)
        self.clocks[clock] = count

    def phy(self, clock, on, _):
        self.rule(self.facts.clocks[clock] in self.facts.symbols and not self.clocks.get(clock), f"PHY of {clock}")
        (self.phys.add if on else self.phys.discard)(clock)

    def reset(self, reset, asserted, _):
        (self.resets.add if asserted else self.resets.discard)(reset)
        if asserted:
            self.asserted[reset] = self.now
        else:
            self.rule(self.now - self.asserted.get(reset, self.now) >= self.facts.pulses[reset], f"reset {reset}")

    def device(self, _, asserted, __):
        self.rule(asserted or self.held and self.now - self.held_at >= 10, "short reset of the storage device")
        self.held, self.held_at = bool(asserted), self.now if asserted and not self.held else self.held_at

    def engine(self, engine, on, _):
        if on:
            wrapper = self.facts.engines[engine][:4]
            self.rule(self.bandwidth.get(wrapper, 0) >> 29 & 1, f"{wrapper} without bandwidth")
            self.rule(min(self.levels.get(name, 0) for name in ("mx.lvl", "cx.lvl")) >= 64, "engine level")
        self.engines[engine] = on

    def holds(self, kind, number, low, high):
        """A step that was taken is still in effect."""
        if kind == "RAIL":
            volts = self.rails.get(self.facts.rail_names[number])
            return bool(volts) and low <= volts <= high
        if kind == "LEVEL":
            return self.levels.get(self.facts.level_names[number], 0) >= low
        if kind == "SWITCH":
            return self.switches.get(self.facts.switch_keys[number]) is True
        if kind == "PIN":
            return self.pins.get(number) == low
        if kind == "PATH":
            value = self.lib.test_path(number)
            return value >> 32 >= low and value & 0xffffffff >= high
        if kind == "DOMAIN":
            return self.domains.get(number, 0) > 0
        if kind == "CLOCK":
            return self.clocks.get(number, 0) > 0
        if kind == "RATE":
            return self.rates.get(number) == low
        if kind == "PHY":
            return number in self.phys
        if kind == "RESET":
            return number not in self.resets or self.resetting
        if kind == "DEVICE":
            return self.held is False
        if kind == "ENGINE":
            return bool(self.engines.get(number))
        return True   # KEEP, LOW and START

    def check(self, again):
        """Every finished step of every block holds while another one is taken."""
        for block, steps in enumerate(self.facts.steps):
            done = self.lib.test_done(block)
            if block == self.block and (self.turning_on or again) and done:
                done -= 1
            for i, (kind, number, low, high, *_) in enumerate(steps[:done]):
                # Two steps may set one pin. The later one leaves it in its second setting
                # until the earlier one is undone as well.
                if kind == "PIN" and any(s[:2] == (kind, number) for s in steps[i+1:done + 1]):
                    continue
                left = next((s[3] for s in steps[done:] if s[:2] == (kind, number)), None) if kind == "PIN" else None
                if not self.holds(kind, number, low, high) and (left is None or self.pins.get(number) != left):
                    self.rule(False, f"{self.facts.names[block]} lost step {i} {kind} {number}")

    def on(self, block):
        self.block, self.turning_on, self.trace = block, True, []
        return self.lib.test_on(block)

    def off(self, block):
        self.block, self.turning_on, self.trace = block, False, []
        return self.lib.test_off(block)

    def pulse(self, block):
        """Reset a block that is on."""
        self.block, self.trace, self.resetting = block, [], True
        ok = self.lib.test_reset(block)
        self.resetting = False
        return ok

    def release(self, mx=64, cx=64):
        self.block, self.released = None, True
        return self.lib.test_release(mx, cx)

    def state(self):
        """What is on, without requests that only the firmware made."""
        quiet = {name: value for name, value in self.bandwidth.items() if value >> 29 & 1}
        return ({k: v for k, v in self.rails.items() if v}, {k: v for k, v in self.levels.items() if v}, quiet,
                {k for k, v in self.switches.items() if v}, {k for k, v in self.domains.items() if v},
                {k for k, v in self.clocks.items() if v}, {k for k, v in self.engines.items() if v}, set(self.phys),
                dict(self.rates))


class Facts:
    """The tables of the driver, and the device tree as an independent source."""

    def __init__(self, lib):
        self.nodes = TREE.nodes
        # The regulators of every node that is not one itself
        self.feeds = {path: {key: TREE.reference(node, key)[0] for key in node.properties if key.endswith("-supply")}
                      for path, node in TREE.nodes.items() if "regulator-name" not in node.properties}
        power = KITS / "ArtPower"
        self.names = short(PACKAGE / "power/Supply.h", "MdrBlock", "_BLOCK")
        self.clocks, self.paths = short(power / "Clock.h", "ArtClock"), short(power / "Bandwidth.h", "ArtPath", "_PATH")
        self.domains = short(power / "Clock.h", "ArtDomain", "_DOMAIN")
        self.resets = short(power / "Clock.h", "ArtReset", "_RESET")
        self.engines = short(power / "Qup.h", "ArtEngine")
        self.rail_names = [name.decode() for name in listed(lib.test_rail)]
        self.level_names = [name.decode() for name in listed(lib.test_level)]
        rows = [row.contents for row in listed(lib.test_switch)]
        self.switch_keys = [(row.slave, row.pin) for row in rows]
        self.switched = {(row.slave, row.pin): (row.supply, row.strength) for row in rows}
        self.pins = [pin - 1 for pin in listed(lambda i: (lib.test_pin(i) + 1) % 256)]
        self.steps = [[self.step(lib.test_step(block, i).contents) for i in range(lib.test_count(block))]
                      for block in range(len(self.names))]
        self.parent = [lib.test_parent(block) for block in range(len(self.names))]
        self.users = {}
        for block, steps in enumerate(self.steps):
            for kind, number, *_ in steps:
                name = {"RAIL": self.rail_names, "LEVEL": self.level_names}.get(kind)
                self.users.setdefault((kind, name[number] if name else number), set()).add(block)
        self.pulses = {number: low for steps in self.steps for kind, number, low, *_ in steps if kind == "RESET"}
        # Voltages, modes and parents from the device tree
        self.ranges, self.moded, self.parents, self.children = {}, set(), {}, {}
        for name, node in regulators("vrm").items():
            self.ranges[name] = (max(child.scalar("regulator-min-microvolt") for child in node.children) // 1000,
                                 min(child.scalar("regulator-max-microvolt") for child in node.children) // 1000)
            if "qcom,regulator-type" in node.properties:
                self.moded.add(name)
            for child in node.children:
                for parent, _ in TREE.references(child, "vin-supply"):
                    self.parents.setdefault(name, set()).add(supply(parent)[1])
                    self.children.setdefault(supply(parent)[1], set()).add(name)
        # What feeds the storage device, with the parents and its reference clock
        used = {self.rail_names[number] for kind, number, *_ in self.steps[self.block("UFS")] if kind == "RAIL"}
        fed = {supply(node)[1] for node in self.feeds["/soc/ufshc@1d84000"].values()}
        self.storage = used & {*fed, *(parent for name in fed for parent in self.parents.get(name, ())), *BUFFERS}
        cx_mx = ("mx.lvl", "cx.lvl")
        everything = (*cx_mx, "mmcx.lvl", "mxc.lvl")
        self.controllers = [cx_mx, cx_mx, cx_mx, everything, cx_mx, everything]
        self.symbols = {"UFS_TX0", "UFS_RX0", "UFS_RX1", "USB_PIPE", "PCIE_PIPE"}
        # The lowest level of each rate, from the vendor clock drivers
        self.rated = {"UFS_AXI": {450000000: 256}, "UFS_UNIPRO": {403000000: 256}, "UFS_ICE": {450000000: 256},
                      "UFS_PHY_AUX": {19200000: 56}, "USB_MASTER": {200000000: 256}, "USB_UTMI": {19200000: 56},
                      "USB_PHY_AUX": {19200000: 56}, "PCIE_AUX": {19200000: 56}, "PCIE_PHY_AUX": {19200000: 56},
                      "PCIE_RCHNG": {100000000: 56}, "GPU_GMU": {556000000: 192}, "GPU_HUB": {150000000: 50},
                      "VIDEO_CTL": {782000000: 256}, "VIDEO_CORE": {533000000: 256},
                      "VIDEO_BITSTREAM": {533000000: 256}, "VIDEO_APV": {533000000: 256},
                      **{f"CAMERA_MCLK{i}": {19200000: 56} for i in range(1, 5)},
                      "CAM_TOP_AHB": {80000000: 64}, "CAM_TOP_FAST_AHB": {300000000: 64},
                      "CAMNOC_RT_AXI": {400000000: 64}, "CAM_IFE_LITE_CPHY_RX": {480000000: 64},
                      "CAM_IFE_LITE_CSID": {480000000: 64}, "CAM_IFE_LITE": {400000000: 56},
                      "CAM_CSID_CSIPHY_RX": {480000000: 64},
                      **{f"CAM_CSIPHY{i}": {480000000: 64} for i in range(1, 5)},
                      **{f"CAM_CSI{i}PHYTIMER": {400000000: 52} for i in range(1, 5)}}

    def step(self, s):
        return KINDS[s.kind], s.id, s.low, s.high, s.settle * 10, s.drain * 10

    def block(self, name):
        return self.names.index(name)

    @staticmethod
    def place(name):
        if name in ("UFS_REF", "USB2_REF", "USB3_REF", "PCIE_REF"):
            return 1
        first = name.split("_")[0]
        if first in ("CAM", "CAMNOC"):
            return 5
        return 4 if first == "CAMERA" else 2 if first == "GPU" else 3 if first == "VIDEO" else 0

    def clock_block(self, clock):
        name = self.clocks[clock]
        return 0 if name.endswith("_AXI") and name[:4] == "CAME" or name in (
            "VIDEO_AXI0", "VIDEO_AXI0C", "GPU_MEMNOC") else self.place(name)

    def domain_block(self, domain):
        return self.place(self.domains[domain])

    def clock_levels(self, clock):
        multimedia = self.clocks[clock].startswith(("VIDEO", "CAM_", "CAMNOC"))
        return self.controllers[3] if multimedia else ("mx.lvl", "cx.lvl")

    def levels_of(self, clock, hz):
        return self.rated[self.clocks[clock]][hz]


class Supply(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        flags = ["-O1", *HOST_FLAGS, "-fsanitize=undefined", "-fsanitize-trap=undefined"]
        sources = [KITS / "ArtPower/Rpmh.c", KITS / "ArtPower/Bandwidth.c", ROOT / "tests/supply_kit.c"]
        library = shared_library(folder.name, "supply", compile_all(sources, flags, folder.name, INCLUDE))
        cls.lib = lib = ctypes.CDLL(str(library))
        if sys.platform == "win32":
            def unload():   # or the directory cannot be removed
                free = ctypes.WinDLL("kernel32").FreeLibrary
                free.argtypes = [ctypes.c_void_p]
                free(lib._handle)
            cls.addClassCleanup(unload)
        for name in ("open", "on", "off", "is_on", "is_off", "reset", "release", "null"):
            getattr(lib, "test_" + name).restype = ctypes.c_bool
        lib.test_open.argtypes = [EVENT, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_uint]
        lib.test_step.restype = ctypes.POINTER(Step)
        lib.test_switch.restype = ctypes.POINTER(PmicPin)
        lib.test_rail.restype = lib.test_level.restype = ctypes.c_char_p
        lib.test_path.restype = ctypes.c_uint64
        cls.facts = Facts(lib)

    def board(self, released=True, **options):
        board = Board(self.lib, self.facts, **options)
        self.assertTrue(board.opened)
        if released:
            self.assertTrue(board.release())
        return board

    def ok(self, board, done=True):
        self.assertEqual(board.errors, [])
        self.assertTrue(done)

    def ancestors(self, block):
        """The blocks that have to be on first, in their order."""
        parent = self.facts.parent[block]
        return [] if parent == len(self.facts.names) else [*self.ancestors(parent), parent]

    def test_alone(self):
        """Each block turns on and off by itself, before and after the release."""
        for released in (False, True):
            for block, name in enumerate(self.facts.names):
                with self.subTest(name, released=released):
                    board = self.board(released)
                    chain = self.ancestors(block)
                    for parent in chain:
                        self.ok(board, board.on(parent))
                    before = board.state()
                    self.assertEqual((self.lib.test_is_on(block), self.lib.test_is_off(block)), (False, True))
                    self.ok(board, board.on(block))
                    self.assertEqual((self.lib.test_is_on(block), self.lib.test_is_off(block)), (True, False))
                    steps = self.facts.steps[block]
                    for i, (kind, _, low, _, settle, _) in enumerate(steps):
                        pulse = low if kind in ("RESET", "DEVICE") else 0
                        self.assertEqual(sum(us for at, us in board.trace if at == i + 1), settle + pulse, i)
                    calls = board.calls
                    self.assertFalse(board.on(block))   # it is on already
                    self.assertEqual(board.calls, calls)
                    for parent in chain:
                        self.assertFalse(board.off(parent))   # still needed
                    self.assertEqual(board.calls, calls)
                    self.ok(board, board.off(block))
                    for i, (kind, *_, drain) in enumerate(steps):
                        place = len(steps) if kind == "PARK" else i   # that one goes first
                        self.assertEqual(sum(us for at, us in board.trace if at == place), drain, i)
                    self.assertTrue(board.off(block))
                    if released:
                        self.assertEqual(board.state(), before)
                    for parent in reversed(chain):
                        self.ok(board, board.off(parent))

    def test_resets(self):
        """A block that is on can be reset. All resets are held at once and for long enough."""
        pulsed = set()
        for block, name in enumerate(self.facts.names):
            wanted = [(number, low, settle) for kind, number, low, _, settle, _ in self.facts.steps[block]
                      if kind == "RESET"]
            board = self.board()
            self.ok(board, board.pulse(block))   # nothing is on
            for parent in (*self.ancestors(block), block):
                self.ok(board, board.on(parent))
            before, calls, seen = board.state(), board.calls, []
            reset = board.reset
            board.reset = lambda *values: (seen.append(values[:2]), reset(*values))
            with self.subTest(name):
                self.ok(board, board.pulse(block))
                self.assertEqual(seen, [(number, on) for on in (1, 0) for number, *_ in wanted])
                self.assertEqual(sum(us for _, us in board.trace),
                                 max((low for _, low, _ in wanted), default=0) +
                                 max((settle for *_, settle in wanted), default=0))
                self.assertEqual((board.state(), board.calls), (before, calls + len(seen)))
                pulsed.update({name} if wanted else ())
                count = len(seen)
                for how in (REFUSED, LOST, LATE):
                    for at in range(1, count + 1):
                        board.how, board.fail = how, board.calls + at
                        self.assertFalse(board.pulse(block))
                        self.ok(board, board.pulse(block))
                        self.assertEqual((board.state(), board.resets), (before, set()))
        self.assertLessEqual({"USB", "USB_PHY", "USB_SS", "PCIE", "UFS_RESET"}, pulsed)
        # The storage device is in reset before its supplies fall, also if it never was before.
        board, ufs = self.board(), self.facts.block("UFS")
        self.ok(board, board.on(ufs))
        self.assertIsNone(board.held)
        device = board.device
        board.device = lambda *values: (self.assertTrue(board.holds("RAIL", self.facts.rail_names.index("L17B_E0"),
                                                                   2504, 2504)), device(*values))
        self.ok(board, board.off(ufs))
        self.assertTrue(board.held)

    def test_waits(self):
        """Waits that the kit or the other chip needs, apart from the table"""
        f = self.facts
        rail = f.rail_names.index
        for block, kind, number, pulse, settle, drain in (
                ("UFS", "PARK", 0, 0, 0, 10), ("UFS_RESET", "DEVICE", 0, 10, 10, 0),
                ("UFS_RESET", "RESET", f.resets.index("UFS"), 200, 1000, 0),
                ("USB", "RESET", f.resets.index("USB"), 1000, 10, 0),
                ("USB", "CLOCK", f.clocks.index("USB2_REF"), 0, 1500, 0),   # see art_usb2_phy_free
                ("USB_PHY", "RESET", f.resets.index("USB2_PHY"), 5, 0, 0),
                ("PCIE", "PIN", 102, 0, 1000, 0),
                ("PCIE", "RESET", f.resets.index("PCIE"), 1000, 1000, 0),
                ("PCIE", "RESET", f.resets.index("PCIE_PHY"), 1000, 1000, 0),
                ("PANEL1", "RAIL", rail("L13B_E0"), 0, 1000, 3000)):
            found = [step for step in f.steps[f.block(block)] if step[:2] == (kind, number)]
            with self.subTest(block, kind=kind, number=number):
                (_, _, low, _, after, before), = found
                self.assertGreaterEqual((low if kind in ("RESET", "DEVICE") else 0), pulse)
                self.assertGreaterEqual(after, settle)
                self.assertGreaterEqual(before, drain)

    def test_waits_after_a_failed_clock(self):
        """A camera clock that did not start may have run, so the sensor gets its time as well."""
        f, seen = self.facts, 0
        for block, steps in enumerate(f.steps):
            for i, (kind, number, *_, drain) in enumerate(steps):
                if kind != "CLOCK" or not drain:
                    continue
                with self.subTest(f.names[block], step=i):
                    calls = []
                    for at in (None, *(REFUSED, LOST, LATE)):
                        board = self.board()
                        for parent in self.ancestors(block):
                            self.ok(board, board.on(parent))
                        if at is None:
                            clock = board.clock
                            board.clock = lambda which, *more: (calls.append(board.calls) if which == number else None,
                                                                clock(which, *more))
                            self.ok(board, board.on(block))
                            continue
                        board.how, board.fail = at, calls[0]
                        self.assertFalse(board.on(block))
                        if not self.lib.test_is_off(block):
                            self.ok(board, board.off(block))
                        self.assertEqual(sum(us for done, us in board.trace if done == i), steps[i - 1][4] + drain)
                        seen += 1
        self.assertEqual(seen, 9)

    def test_clocks_have_one_block(self):
        """The supply takes any clock or domain that is not idle after a failed start for its own."""
        for (kind, number), blocks in self.facts.users.items():
            if kind in ("CLOCK", "DOMAIN"):
                self.assertEqual(len(blocks), 1, (kind, number))
        for steps in self.facts.steps:
            counted = [step[:2] for step in steps if step[0] in ("CLOCK", "DOMAIN")]
            self.assertEqual(len(counted), len(set(counted)))

    def test_together(self):
        """All blocks run at once. None of them loses anything while the others stop."""
        for released in (False, True):
            board = self.board(released)
            empty = board.state()
            everything = range(len(self.facts.names))
            for block in everything:
                self.ok(board, board.on(block))
            if not released:
                self.ok(board, board.release())
            full = board.state()
            for block in everything:
                chain = [b for b in everything if block == b or block in self.ancestors(b)]
                for child in reversed(chain):
                    self.ok(board, board.off(child))
                for child in chain:
                    self.ok(board, board.on(child))
                self.assertEqual(board.state(), full)
            for block in reversed(everything):
                self.ok(board, board.off(block))
            if released:
                self.assertEqual(board.state(), empty)
            self.assertEqual([name for name, volts in board.rails.items() if volts], [])

    def test_failures(self):
        """Any call can fail. The block goes off or says that it did not, and recovers."""
        everything = range(len(self.facts.names))
        for block, name in enumerate(self.facts.names):
            children = [b for b in everything if block in self.ancestors(b)]
            for crowded in (False, True):
                board = self.board()
                for other in everything if crowded else self.ancestors(block):
                    if other != block and other not in children:
                        self.ok(board, board.on(other))
                before = board.state()
                first = board.calls
                self.ok(board, board.on(block))
                middle = board.calls
                self.ok(board, board.off(block))
                starts, stops = middle - first, board.calls - middle
                for how in (REFUSED, LOST, LATE):
                    for at in range(1, starts + 1):
                        with self.subTest(name, crowded=crowded, how=how, start=at):
                            board.how, board.fail = how, board.calls + at
                            board.held = False   # the firmware left the storage device running
                            self.assertFalse(board.on(block))
                            self.assertFalse(self.lib.test_is_on(block))
                            self.ok(board, board.off(block))
                            self.assertEqual(board.state(), before)
                            self.ok(board, board.on(block))
                            self.ok(board, board.off(block))
                    for at in range(1, stops + 1):
                        with self.subTest(name, crowded=crowded, how=how, stop=at):
                            board.held = False
                            self.ok(board, board.on(block))
                            board.how, board.fail = how, board.calls + at
                            self.assertFalse(board.off(block))
                            self.assertFalse(self.lib.test_is_on(block) or self.lib.test_is_off(block))
                            calls = board.calls
                            self.assertFalse(board.on(block))   # finish turning it off first
                            for parent in self.ancestors(block):
                                self.assertFalse(board.off(parent))
                            self.assertEqual(board.calls, calls)
                            self.ok(board, board.off(block))
                            self.assertEqual(board.state(), before)

    def owners(self, path):
        """Blocks of a node with everything they need, or None if it was left out."""
        if any(path == node or path.startswith(node + "/") for node in LEFT_OUT):
            return None
        node = max((node for node in OWNERS if path == node or path.startswith(node + "/")), key=len)
        own = [self.facts.block(name) for name in OWNERS[node].split()]
        return sorted({block for one in own for block in (one, *self.ancestors(one))})

    def steps(self, blocks):
        """Kind and name of every step in these blocks."""
        f = self.facts
        named = {"RAIL": f.rail_names, "LEVEL": f.level_names, "PATH": f.paths, "DOMAIN": f.domains, "RESET": f.resets,
                 "CLOCK": f.clocks, "RATE": f.clocks, "PHY": f.clocks, "ENGINE": f.engines, "SWITCH": f.switch_keys,
                 "START": ("GCC", "TCSR", "GPUCC", "VIDEOCC", "MCLKCC", "CAMCC")}
        return {(kind, named[kind][number] if kind in named else number)
                for block in blocks for kind, number, *_ in f.steps[block]}

    def test_supplies(self):
        """Every supply of the tree is on while its consumer runs, or has a reason."""
        unused = set(SUPPLIES)
        for path, entries in self.facts.feeds.items():
            blocks = self.owners(path) if entries else None
            if blocks is None:
                continue
            steps = self.steps(blocks)
            for key, regulator in entries.items():
                with self.subTest(path, key=key):
                    if (path, key) in SUPPLIES:
                        unused.remove((path, key))
                        continue
                    wanted = supply(regulator)
                    self.assertIn(wanted, steps)
                    least = TREE[path].scalar(key.removesuffix("-supply") + "-min-microvolt", 0) // 1000
                    values = [step[2] for block in blocks for step in self.facts.steps[block]
                              if step[0] == "RAIL" and ("RAIL", self.facts.rail_names[step[1]]) == wanted]
                    self.assertTrue(all(value >= least for value in values))
        self.assertEqual(unused, set())

    def test_connections(self):
        """The same for clocks, resets, domains, bandwidth and single pins."""
        used, count = set(), 0
        for path, node in self.facts.nodes.items():
            found = []
            for key, kind, table in (("clocks", "CLOCK", CLOCKS), ("resets", "RESET", RESETS),
                                     ("power-domains", "DOMAIN", DOMAINS), ("interconnects", "PATH", PATHS)):
                items = [(provider.name, *numbers) for provider, numbers in TREE.references(node, key) if provider]
                if kind == "PATH":
                    items = [(a[1], b[1]) for a, b in zip(items[::2], items[1::2], strict=True)]
                found += [(kind, table, item) for item in items]
            if not found:
                continue
            blocks = self.owners(path)
            steps = self.steps(blocks) if blocks is not None else ()
            for kind, table, item in found:
                with self.subTest(path, kind=kind, item=item):
                    if blocks is None and item not in table:
                        continue
                    # The sensors name the domain of the image processor, but only its blocks need it.
                    if item == (CAMCC, 7) and "/i2c@" in path:
                        continue
                    used.add((kind, item))
                    words = table[item].split()
                    if blocks is None or (len(words) > 1 and not words[0].isupper()):
                        continue
                    count += 1
                    if kind == "PATH":
                        # A shared one is a step of the block with the name of its user.
                        own = [word for word in words if len(words) == 1 or self.facts.block(word) in blocks]
                        self.assertEqual(len(own), 1)
                        self.assertIn((kind, own[0]), steps)
                    elif words in (["ENGINE"], ["RATE"]):
                        self.assertIn(words[0], {kind for kind, _ in steps})
                    else:
                        self.assertIn(tuple(words) if len(words) > 1 else (kind, words[0]), steps)
        self.assertEqual({(kind, item) for kind, table in (("CLOCK", CLOCKS), ("RESET", RESETS), ("DOMAIN", DOMAINS),
                                                           ("PATH", PATHS)) for item in table} - used, set())
        self.assertGreater(count, 90)

    def test_camera_rates(self):
        """Each camera has its PHY, and the blocks of the subsystem run at the rates of the vendor tree."""
        f = self.facts
        used = [node.scalar("csiphy-sd-index") for node in f.nodes.values() if "csiphy-sd-index" in node.properties]
        self.assertEqual(sorted({f"CSIPHY{i}" for i in used}), [name for name in f.names if name[:6] == "CSIPHY"])
        for path, node in f.nodes.items():
            if path not in OWNERS or "clock-cntl-level" not in node.properties:
                continue
            with self.subTest(path):
                _, block = self.owners(path)
                # The tree has one row of rates for each level, and the blocks run at the one of 64.
                names, rates = node.strings("clock-names"), node.cells("clock-rates")
                row = node.strings("clock-cntl-level").index("lowsvs") * len(names)
                wanted = {name.removesuffix("_src"): hz
                          for name, hz in zip(names, rates[row:row + len(names)], strict=True) if hz}
                found = {f.clocks[number]: low for kind, number, low, *_ in f.steps[block] if kind == "RATE"}
                self.assertEqual(set(wanted.values()) - set(found.values()), set())
                self.assertEqual({step[3] for step in f.steps[block] if step[0] == "RATE"}, {LEVELS[6]})

    def test_pins(self):
        """Every pin of the tree has a step, a driver or a reason, and none is reserved."""
        taken = {number for steps in self.facts.steps for kind, number, *_ in steps if kind == "PIN"}
        owned = taken | {pin for slave, pin in self.facts.switch_keys if not slave}
        for path, node in self.facts.nodes.items():
            for key in node.properties:
                if not GPIO.fullmatch(key) or self.skipped(path):
                    continue
                for provider, (pin, *_) in TREE.references(node, key):
                    with self.subTest(path, key=key, pin=pin):
                        if bank(provider):
                            if key != "qcom,bt-fmd-clk-gpio":   # finds the phone while it is off
                                self.assertIn((bank(provider), pin), self.facts.switch_keys)
                        elif pin not in PINS:
                            self.assertIn(pin, self.facts.pins)
        self.assertLessEqual(owned - PINS.keys(), set(self.facts.pins))
        # The vendor tree reserves these for the secure world.
        self.assertFalse(set(self.facts.pins) & {*range(36, 44), 74, 119, 120, 144, 145})
        self.assertEqual(len(set(self.facts.pins)), len(self.facts.pins))

    def test_unused_hardware(self):
        """Parts that the kernel must leave alone have no supply, active node or pin."""
        f = self.facts
        # The secure world owns the bus of the fingerprint sensor, so its supplies stay off.
        self.assertFalse({"L8B_E0", "L16B_E0"} & set(f.rail_names))
        # The second PCIe port has no device. Its usual pins reset the rear touch controller and the haptic motor.
        self.assertFalse(f.nodes["/soc/pcie@1c18000"].enabled())
        pins = [TREE.reference(f.nodes[path], key)[1][0]
                for path, key in ((REAR_TOUCH, "goodix,reset-gpio"), (HAPTIC, "reset-gpio"))]
        self.assertEqual(pins, [221, 222])
        self.assertFalse({221, 222} & {number for steps in f.steps for kind, number, *_ in steps if kind == "PIN"})

    def skipped(self, path):
        return any(path == node or path.startswith(node + "/") for node in LEFT_OUT)

    def test_rules(self):
        """Every table entry suits the hardware and the steps before it."""
        f = self.facts
        for block, steps in enumerate(f.steps):
            chain = self.ancestors(block)
            self.assertLess(f.parent[block], len(f.names) + 1)
            levels = {f.level_names[number]: low for parent in chain
                      for kind, number, low, *_ in f.steps[parent] if kind == "LEVEL"}
            seen = []
            for kind, number, low, high, settle, _ in steps:
                with self.subTest(f.names[block], kind=kind, number=number):
                    if kind == "LEVEL":
                        name = f.level_names[number]
                        levels[name] = low
                        self.assertIn(low, LEVELS)
                        self.assertLessEqual(levels.get("cx.lvl", 0), levels.get("mx.lvl", 0))
                    elif kind in ("RAIL", "KEEP"):
                        name = f.rail_names[number]
                        if name in BUFFERS:
                            self.assertEqual((low, high), (1, 1))
                        else:
                            least, most = f.ranges[name]
                            self.assertTrue(least <= low <= high <= most)
                    elif kind == "RATE":
                        self.assertEqual(high, min(levels[name] for name in f.clock_levels(number)))
                    elif kind in ("LOW", "SWITCH"):
                        # A switch that the firmware left on goes off before its parents may.
                        self.assertTrue(kind == "SWITCH" or settle and not [k for k, *_ in seen if k != "PIN"])
                    self.assertNotIn((kind, number), [step for step in seen if step[0] != "PIN"])
                    seen.append((kind, number))
        # Shared rails allow all their users at once.
        for (kind, name), blocks in f.users.items():
            if kind == "RAIL":
                rows = [step for block in blocks for step in f.steps[block]
                        if step[0] == "RAIL" and f.rail_names[step[1]] == name]
                self.assertLessEqual(max(row[2] for row in rows), min(row[3] for row in rows), name)

    def test_radio(self):
        """The core of the radio chip gets its supply last and keeps it for longest."""
        wlan, bt = self.facts.block("WLAN"), self.facts.block("BT")
        board = self.board()
        empty = board.state()
        board.changes.clear()
        enable = 41, 8

        def changes():
            """Supplies and the enable input since the last call"""
            rows = [(key, bool(value)) for key, value, _ in board.changes
                    if key == enable or str(key).endswith(("E0", "E1"))]
            board.changes.clear()
            return rows
        self.ok(board, board.on(wlan))
        rails = ["L1G_E0", "L3K_E1", "L2G_E0", "S2J_E1", "S4C_E0", "S3C_E0"]
        self.assertEqual(changes(), [(key, key != enable) for key in (enable, *rails, "S1J_E1", "C1A_E0")]
                         + [(enable, True)])
        self.assertEqual(board.rails["S1J_E1"], 692)
        self.ok(board, board.off(wlan))
        self.assertEqual(changes(), [(key, False) for key in (enable, "C1A_E0", *reversed(rails), "S1J_E1")])
        # Bluetooth needs a higher voltage, which drops again without it.
        for first, second in ((wlan, bt), (bt, wlan)):
            self.ok(board, board.on(first) and board.on(second))
            self.assertEqual((board.rails["S1J_E1"], board.rails["S4C_E0"]), (892, 1876))
            self.ok(board, board.off(bt))
            self.assertEqual(board.rails["S1J_E1"], 692)
            self.ok(board, board.on(bt) and board.off(wlan))
            self.assertEqual(board.rails["S1J_E1"], 892)
            self.ok(board, board.off(bt))
            self.assertEqual(board.state(), empty)

    def camera(self, path):
        """What each setting of a camera device switches, its value while on and its time to ramp up."""
        node, found = self.facts.nodes[path], {}
        volts = dict(zip(node.strings("regulator-names"), node.cells("rgltr-min-voltage"), strict=True))
        for setting, name in SETTINGS.items():
            if name not in volts:
                continue
            regulator = self.facts.feeds[path][name + "-supply"]
            kind, key = supply(regulator)
            if kind == "SWITCH":
                found[setting] = key, True, regulator.scalar("regulator-enable-ramp-delay")
            else:
                found[setting] = key, volts[name] // 1000, 0
        if "gpio-reset" in node.properties:
            pins = [pin for _, (pin, _) in TREE.references(node, "gpios")]
            for setting, key in (("RESET", "gpio-reset"), ("CUSTOM_GPIO1", "gpio-custom1")):
                if key in node.properties:
                    found[setting] = pins[node.scalar(key)], 1, 0
            if "clocks" in node.properties:
                _, (clock,) = TREE.reference(node, "clocks")
                found["MCLK"] = f"CAMERA_MCLK{clock // 2 - 1}", node.scalar("clock-rates"), 0
        return found

    def test_cameras(self):
        """The order, voltages and waits of the vendor module files"""
        f, stored = self.facts, json.loads((ROOT / "data/camera-power.json").read_bytes())["sequences"]
        checked = 0
        for path, slot in zip(CAMERAS, ("wide", "front", "ultra", "tele"), strict=True):
            for child in f.nodes[path].children:
                node, role = f"{path}/{child.name}", re.fullmatch(r"qcom,(?:cam-)?([a-z]+)\d", child.name)[1]
                blocks = [f.block(name) for name in OWNERS.get(node, OWNERS[path]).split()]
                # One block serves all modules, or each module has its own.
                groups = stored[slot][role]
                self.assertIn(len(blocks), (1, len(groups)))
                for block, group in zip(blocks * (len(groups) // len(blocks)), groups, strict=True):
                    with self.subTest(slot, role=role, variants=group["variants"]):
                        checked += self.order(node, block, group, (slot, role))
        self.assertEqual(checked, 176)

    def test_camera_pins(self):
        """The pin states of the vendor tree while a camera runs and after it stopped"""
        f, checked = self.facts, 0
        for path, node in f.nodes.items():
            if "pinctrl-0" not in node.properties or path not in OWNERS and path.rsplit("/", 1)[0] not in OWNERS:
                continue
            for block in (f.block(name) for name in (OWNERS.get(path) or OWNERS[path.rsplit("/", 1)[0]]).split()):
                if not f.names[block].startswith("CAMERA"):
                    continue
                # The last step of a pin turns it on and the first turns it off.
                steps = {}
                for kind, number, on, off, *_ in f.steps[block]:
                    if kind == "PIN":
                        steps[number] = on, steps.get(number, (on, off))[1]
                for state in (0, 1):
                    for pins, _ in TREE.references(node, f"pinctrl-{state}"):
                        mux, config = ({child.name: child for child in pins.children}[key]
                                       for key in ("mux", "config"))
                        function, = mux.strings("function")
                        pull = 1 if "bias-pull-down" in config.properties else 0
                        for pin in config.strings("pins"):
                            settings = steps.get(int(pin[4:]))
                            if settings is None:   # the stabilizer without a reset
                                self.assertEqual((f.names[block], pin), ("CAMERA3_OIS_A", "gpio192"))
                                continue
                            with self.subTest(f.names[block], pin=pin, state=state):
                                number, strength, pulls, level = settings[state].to_bytes(4, "little")
                                # The first function of each of these pins is its clock or bus line.
                                wanted = int(function != "gpio")
                                self.assertEqual((number, strength, pulls),
                                                 (wanted, config.scalar("drive-strength"), pull))
                                if "output-low" in config.properties:
                                    self.assertEqual(level, 1)
                                checked += 1
        self.assertEqual(checked, 54)

    def order(self, node, block, group, where):
        parts, board = self.camera(node), self.board()
        # The sensor of a stabilizer is on already.
        for parent in self.ancestors(block):
            self.ok(board, board.on(parent))
        board.changes, runs = [], {}
        for key, switch in (("up", board.on), ("down", board.off)):
            self.ok(board, switch(block))
            runs[key], board.changes = (board.changes, board.now), []
        checked = 0
        for key, (rows, end) in runs.items():
            times = []
            for setting, value, delay in group[key]:
                if (node, SETTINGS.get(setting, "") + "-supply") in SUPPLIES:
                    continue
                name, on, ramp = parts[setting]
                # A reset can be asserted again while it is low. The first time counts.
                index = [(what, state) for what, state, _ in rows].index((name, on if key == "up" else 0))
                if value > 1:
                    self.assertEqual(value, on if setting == "MCLK" else on * 1000)
                following = rows[index + 1][2] if index + 1 < len(rows) else end
                self.assertGreaterEqual(following - rows[index][2], delay * 1000 + ramp * (key == "up"), setting)
                if setting != "VIO" or (*where, key) not in LOOSE:
                    times.append(index)
                checked += 1
            self.assertEqual(times, sorted(times))
        return checked

    def test_firmware_state(self):
        """An enable input that the firmware left high goes low first, unless another block uses it."""
        f = self.facts
        for block, steps in enumerate(f.steps):
            for i, (kind, number, *_, settle, _) in enumerate(steps):
                if kind != "LOW":
                    continue
                with self.subTest(f.names[block]):
                    board = self.board()
                    key = f.switch_keys[number]
                    board.switches[key] = True
                    seen, drive = [], board.drive
                    board.drive = lambda at, high: (drive(at, high), seen.append((at, high)))
                    self.ok(board, board.on(block))
                    self.assertEqual([high for at, high in seen if at == key], [False, True])
                    self.assertIn((i + 1, settle), board.trace)

    def test_release(self):
        """Shared votes stay at their highest until the release, which can be repeated."""
        f = self.facts
        touch, display = f.block("TOUCH1"), f.block("DISPLAY")
        shared = [name for (kind, name), users in f.users.items() if kind == "LEVEL" and len(users) > 1]
        self.assertEqual(sorted(shared), ["cx.lvl", "mmcx.lvl", "mx.lvl", "mxc.lvl"])
        board = self.board(released=False)
        self.assertFalse(board.on(len(f.names)) or board.off(len(f.names)) or self.lib.test_is_on(len(f.names)) or
                         self.lib.test_is_off(len(f.names)) or self.lib.test_reset(len(f.names)))
        for floors in ((0, 64), (64, 0), (64, 128)):
            calls = board.calls
            self.assertFalse(self.lib.test_release(*floors))
            self.assertEqual(board.calls, calls)
        self.ok(board, board.on(touch) and board.on(display))
        self.assertEqual((board.levels["mx.lvl"], board.levels["cx.lvl"], board.levels["dcx.lvl"]), (448, 448, 256))
        self.ok(board, board.off(touch) and board.off(display))
        self.assertEqual((board.levels["mx.lvl"], board.levels["cx.lvl"], board.levels["dcx.lvl"]), (448, 448, 0))
        self.ok(board, board.on(display) and board.release(320, 128))
        self.assertEqual((board.levels["mx.lvl"], board.levels["cx.lvl"]), (320, 256))
        self.ok(board, board.off(display))
        self.assertEqual((board.levels["mx.lvl"], board.levels["cx.lvl"]), (320, 128))
        self.ok(board, board.release(200, 100))   # the next listed levels
        self.assertEqual((board.levels["mx.lvl"], board.levels["cx.lvl"]), (256, 128))
        for floors in ((500, 64), (449, 64), (500, 500), (64, 47)):
            self.assertFalse(self.lib.test_release(*floors))   # above the highest level or below the board's range
        for floors in ((64, 64), (320, 320), (448, 448), (128, 48), (128, 64)):
            self.ok(board, board.release(*floors))
            self.assertEqual((board.levels["mx.lvl"], board.levels["cx.lvl"]), floors)

        for running in ((), (touch, display)):
            reference = self.board(released=False)
            for block in running:
                self.ok(reference, reference.on(block))
            first = reference.calls
            self.ok(reference, reference.release())
            for how in (REFUSED, LOST, LATE):
                for at in range(1, reference.calls - first + 1):
                    with self.subTest(running=running, how=how, at=at):
                        board = self.board(released=False)
                        for block in running:
                            self.ok(board, board.on(block))
                        board.how, board.fail = how, board.calls + at
                        self.assertFalse(board.release())
                        self.ok(board, board.release())
                        self.assertEqual(board.state(), reference.state())

    def test_refusals(self):
        """Nothing is switched without an owner or a resource."""
        f = self.facts
        self.assertFalse(self.lib.test_null())
        for flag in (NO_RSC, NO_SLEEP, NO_GCC, NO_TLMM, NO_OWNER):
            board = Board(self.lib, f, flag)
            self.assertFalse(board.opened)
            for call in (self.lib.test_on, self.lib.test_off, self.lib.test_is_on):
                self.assertFalse(call(f.block("TOUCH1")))
            self.assertFalse(self.lib.test_release(64, 64))
            self.assertEqual(board.calls, 0)
            # The next attempt can still succeed.
            if flag != NO_OWNER:
                self.assertTrue(self.lib.test_open(board.callback, board.db, len(board.db), AGAIN))
                self.ok(board, board.on(f.block("TOUCH1")))
                self.assertFalse(self.lib.test_open(board.callback, board.db, len(board.db), AGAIN))
                self.ok(board, board.off(f.block("TOUCH1")))
        self.assertFalse(Board(self.lib, f, without=("SN0",)).opened)

        board = self.board()
        for block in (f.block(name) for name in ("UFS_SYMBOLS", "USB_SS", "USB_PIPE", "PCIE_PIPE")):
            calls = board.calls
            self.assertFalse(board.on(block))   # its parent is off
            self.assertEqual(board.calls, calls)

        # Without the bus of the PMIC only the blocks that switch one of its pins fail.
        board = self.board(flags=NO_SPMI)
        for block in range(len(f.names)):
            chain, pmic = [*self.ancestors(block), block], False
            for one in chain:
                pmic |= any(kind in ("SWITCH", "LOW") and f.switch_keys[number][0] for kind, number, *_ in f.steps[one])
                self.assertEqual(board.on(one), not pmic, f.names[one])
            for one in reversed(chain):
                self.ok(board, board.off(one))

        # A level that the database does not reach fails, and so does its release.
        board = self.board(levels={"lmx.lvl": LEVELS[:12]})
        self.assertFalse(board.on(f.block("ADSP")))
        self.ok(board, board.off(f.block("ADSP")))
        self.assertEqual(board.state(), self.board().state())
        board = self.board(released=False, levels={"cx.lvl": LEVELS[:-1]})
        self.assertFalse(board.release(448, 417))
        self.ok(board, board.release(448, 416))

        # The same for a rail or level that the database lacks.
        for name, kind in [(name, "RAIL") for name in f.rail_names] + [(name, "LEVEL") for name in f.level_names]:
            if name in ("mx.lvl", "cx.lvl") or (kind, name) not in f.users:
                continue
            with self.subTest(name):
                board = self.board(without=(name,))
                for block in range(len(f.names)):
                    if self.ancestors(block):
                        continue
                    needed = block in f.users[kind, name]
                    self.assertEqual(board.on(block), not needed, f.names[block])
                    self.ok(board, board.off(block) or needed)


if __name__ == "__main__":
    unittest.main()
