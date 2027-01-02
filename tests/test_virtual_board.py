# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Check the virtual board for the first start of XNU: against QEMU, the phone, ArmCpu, the patches and the real driver.

No XNU starts here. What needs QEMU or the source of XNU is skipped without them, see docs/virtual-board.md."""
from functools import cache
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import tempfile
import unittest

from sequence import ART, BOARD, GENERIC, INCLUDE, ROOT, compile_all, not_in_path
import board
import boot_layout
from boot_log import STAGES
from build import SOC, UNIXNU
import iokit
import kernel_boot
from kernel_boot import DRIVER, GIC, MEMORY, VIRT, WINDOW, adt, check_clock, cpu, encode, generate, private, timebase
import qemu
from tree import BOARD_DTS, Tree, board_tree, compile_dts, require
from unixnu.devicetree import physical, registers
from unixnu.util import Error

KERNEL_MIB = WINDOW >> 20
MISSING = not_in_path("ld.lld", "qemu-system-aarch64")

# What `-M virt,gic-version=3 -cpu max -m 2048` of QEMU 10.0.13 has. test_machine compares it with the QEMU at hand.
MACHINE = {
    "memory": [MEMORY], "cpus": [0], "psci": ["hvc"], "gic": "arm,gic-v3",
    "gic registers": [(0x8000000, 0x10000), (0x80a0000, 0xf60000)], "interrupt cells": 3,
    "timer": [(1, 13, 4), (1, 14, 4), (1, 11, 4), (1, 10, 4)],
    "serial": [(0x9000000, 0x1000)], "serial interrupt": [(0, 1, 4)],
    "serial clocks": [("uartclk", 24000000), ("apb_pclk", 24000000)]}
# The UFS controller that tools/kernel_boot.py adds as PCI function 00:01.0: its configuration, and a place for its
# registers, of which QEMU takes the first 0x2000 bytes.
STORAGE = [(0x4010008000, 0x1000), (0x10000000, 0x4000)]
# The registers of QEMU that change something when they are read or written, from the GIC to the last virtio device
DEVICES = (0x8000000, 0xa004000)
# Everything that may be in the tree. Any other name is a device that this board does not have.
KNOWN = {"xiaomi,madrid", "unixnu,madrid-virtual", "arm,armv8", "arm,psci-1.0", "arm,armv8-timer", "fixed-clock",
         "arm,gic-v3", "arm,pl011", "arm,primecell", "xiaomi,madrid-peripherals", "unixnu,madrid-virtual-storage",
         "unixnu,madrid-virtual-display"}
HEADERS = ("IOKit/IOBufferMemoryDescriptor.h", "IOKit/IODeviceTreeSupport.h", "IOKit/IOLib.h", "IOKit/IOService.h",
           "IOKit/IOTimerEventSource.h", "IOKit/IOWorkLoop.h", "kern/clock.h", "libkern/c++/OSData.h")
# "./unixnu fetch" puts the source here. It is only read.
XNU = Path(os.environ.get("MDR_XNU") or ROOT / "build/refer/xnu")


def overlap(one, other):
    return one[0] < other[0] + other[1] and other[0] < one[0] + one[1]


def triples(node, key="interrupts"):
    cells = node.cells(key)
    require(cells and len(cells) % 3 == 0, f"{node.name}: {key}")
    return list(zip(*[iter(cells)] * 3))


def resources(tree):
    """What a tree says about the machine, in the form of MACHINE. A missing property is an error."""
    def one(name):
        found = [node for node in tree.nodes.values() if name in node.strings("compatible") and node.enabled()]
        require(len(found) == 1, f"{len(found)} nodes with {name}")
        return found[0]

    gics = [node for node in tree.nodes.values() if "interrupt-controller" in node.properties
            and node.strings("compatible")[0] in ("arm,gic-v3", "arm,cortex-a15-gic")]
    require(len(gics) == 1, "no GIC")
    gic, timer, serial = gics[0], one("arm,armv8-timer"), one("arm,pl011")
    for node in (timer, serial):
        above = node
        while above and "interrupt-parent" not in above.properties:
            above = above.parent
        require(above and tree.reference(above, "interrupt-parent")[0] is gic, f"{node.name}: no way to the GIC")
    cpus = [node for path, node in tree.nodes.items() if path.startswith("/cpus/") and node.enabled()
            and node.strings("device_type") == ["cpu"] and node.strings("compatible")]
    memory = [node for node in tree.nodes.values() if node.strings("device_type") == ["memory"]]
    require(cpus and len(memory) == 1, "no CPU or not one memory")
    clocks = [clock.scalar("clock-frequency") for clock, _ in tree.references(serial, "clocks")]
    names = serial.strings("clock-names")
    require(names and len(names) == len(clocks), "serial clocks")
    return {"memory": registers(memory[0]), "cpus": [node.scalar("reg") for node in cpus],
            "psci": one("arm,psci-1.0").strings("method"), "gic": gic.strings("compatible")[0],
            "gic registers": registers(gic), "interrupt cells": gic.scalar("#interrupt-cells"),
            "timer": triples(timer), "serial": registers(serial), "serial interrupt": triples(serial),
            "serial clocks": list(zip(names, clocks))}


def phone_registers(tree):
    """Every register range of the phone that the CPU can reach, with the path of its node."""
    found = []
    for path, node in tree.nodes.items():
        if path.startswith("/soc/") and "reg" in node.properties:
            try:
                found += [(path, (physical(node.parent, base, size), size)) for base, size in registers(node) if size]
            except Error:
                continue   # the address on a bus such as SPI or SPMI
    return found


def windows(tree):
    return [tuple(int(value, 16) for value in row) for row in board.windows(tree)]


def check(tree, phone):
    """Refuse a virtual board that differs from QEMU, or that has anything of the phone but the one node."""
    root = tree["/"].strings("compatible")
    require("xiaomi,madrid" in root and "linux,dummy-virt" not in root, f"board {root}")
    forbidden = [*phone_registers(phone), *(("a window of the driver", row) for row in windows(phone))]
    for path, node in tree.nodes.items():
        names = set(node.strings("compatible"))
        require(names <= KNOWN, f"{path}: unknown {sorted(names - KNOWN)}")
        if "reg" not in node.properties or path.startswith("/cpus/") or node.strings("device_type") == ["memory"]:
            continue
        for base, size in registers(node):
            row = physical(node.parent, base, size), size
            hit = next((name for name, other in forbidden if overlap(row, other)), None)
            require(hit is None, f"{path}: {base:#x} belongs to the phone, {hit}")
    exported = {node.strings("unixnu,adt-name")[0]: node for node in tree.nodes.values()
                if "unixnu,adt-name" in node.properties}
    require(exported.keys() == {"intc", "uart0", "virtual-storage", "virtual-display", "madrid-peripherals"},
            f"exports {sorted(exported)}")
    require(registers(exported["virtual-storage"]) == STORAGE, "the storage of QEMU")
    here, there = tree["/peripherals"], phone["/peripherals"]
    require(here.enabled() and {**here.properties, "status": b"disabled\0"} == there.properties,
            "/peripherals differs from dts/madrid.dts")
    clock = [node["/cpus"].scalar("timebase-frequency") for node in (tree, phone)]
    require(clock[0] == clock[1], f"timebase: the phone has {clock[1]}, the tree {clock[0]}")
    found = resources(tree)
    for key, value in MACHINE.items():
        require(found[key] == value, f"{key}: QEMU has {value}, the tree {found[key]}")


@cache
def virtual():
    return boot_layout.read_adt(adt())


def check_references(nodes):
    """What IODTMapInterrupts and serial_init of XNU look up. They stop the kernel if it is missing."""
    handles = {value["AAPL,phandle"]: value for value in nodes.values() if "AAPL,phandle" in value}
    for path, properties in nodes.items():
        if "interrupts" in properties:
            parent = handles.get(properties.get("interrupt-parent"), {})
            require("interrupt-controller" in parent, f"{path}: no interrupt controller with this AAPL,phandle")
            width = 4 * int.from_bytes(parent["#interrupt-cells"], "little")
            require(len(properties["interrupts"]) % width == 0, f"{path}: interrupts")
    if "serial-device" in nodes["/defaults"]:
        port = handles.get(nodes["/defaults"]["serial-device"], {})
        require(port.get("compatible", b"").split(b"\0")[0] == b"arm,pl011", "/defaults: serial-device is no PL011")
        require(len(port["reg"]) == 16, "the serial port needs one register range")


def matches(nodes, name):
    """The nodes that an IONameMatch finds: IODTCompareNubName of XNU compares these four properties."""
    return [path for path, properties in nodes.items() if name.encode() in b"\0".join(
        properties.get(key, b"") for key in ("name", "compatible", "device_type", "model")).split(b"\0")]


@cache
def patches():
    """Every patch of the kernel in the order of UniXNU."""
    with tempfile.TemporaryDirectory() as folder:
        local = Path(folder) / "empty.toml"
        local.write_text("[build]\n", "ascii")
        options = ["status", "-D", str(ROOT), "--out", folder, "--config", str(local),
                   "--local-module", f"soc:sm8975={SOC}"]
        ctx = iokit.cli.Context(iokit.cli.parser().parse_args(options))
        return iokit.patches.plan(ctx, iokit.cli.feeds.resolve(ctx))


def apply(folder, rows, *options):
    for path in rows:
        done = subprocess.run(["git", "apply", *options, path], cwd=folder, capture_output=True, text=True)
        require(done.returncode == 0, f"{path.name}: {done.stderr}")


def map_gic(nodes):
    """The conditions of ArmCpu::mapGic in UniXNU. Returns the addresses and sizes of both parts."""
    bus, gic = nodes["/arm-io"]["ranges"], nodes["/arm-io/intc"]
    require(gic["compatible"] == b"arm,gic-v3\0", "ArmCpu takes a GICv3 only")
    require(len(bus) == 24 and len(gic["reg"]) == 32, "size of ranges or reg")
    child, parent, length = struct.unpack("<3Q", bus)
    dist, dist_size, redist, redist_size = struct.unpack("<4Q", gic["reg"])
    require(dist_size >= 0x10000 and redist_size >= 0x20000, "a part of the GIC is too small")
    for start, size in ((dist, dist_size), (redist, redist_size)):
        require(child <= start and start + size <= child + length, "the GIC is outside of arm-io")
    return [(parent + dist - child, dist_size), (parent + redist - child, redist_size)]


def personalities(text):
    """The whole entries of gIOKernelConfigTables in the parts of the file that a patch shows, as they are after it."""
    after = "\n".join(re.findall(r'^[+ ]\s*"(.*)"\s*$', text, re.M))
    return [dict(re.findall(r"'(\w+)'\s*=\s*'?([^';]+)'?;", entry)) for entry in re.findall(r"\{(.*?)\}", after, re.S)]


class VirtualBoard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.phone = board_tree()
        cls.tree = Tree(compile_dts(VIRT))

    def changed(self, *edits):
        """The virtual board with a few places of its source changed."""
        text = VIRT.read_text("utf8")
        for old, new in edits:
            self.assertEqual(text.count(old), 1, old)
            text = text.replace(old, new)
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "virt.dts"
            source.write_text(text, "utf8")
            return Tree(compile_dts(source))

    def test_accepted(self):
        check(self.tree, self.phone)

    def test_refused(self):
        """One wrong value at a time: registers of the phone, more devices, wrong names, and what QEMU has."""
        end = '        status = "okay";\n    };\n'
        other = ' {{ compatible = "{}"; {} }};\n'
        serial = "reg = <0 0x9000000 0 0x1000>;"
        for message, *edit in (
                ("belongs to the phone", serial, "reg = <0 0xa94000 0 0x1000>;"),
                ("belongs to the phone", serial, "reg = <0 0xc400000 0 0x1000>;"),
                ("belongs to the phone", "reg = <0 0x8000000 0 0x10000>,", "reg = <0 0x17000000 0 0x10000>,"),
                ("unknown.*madrid-charger", end, end + "charger" + other.format(
                    "xiaomi,madrid-charger", 'unixnu,adt-name = "madrid-charger"; status = "okay";')),
                ("unknown.*madrid-charger", end, end + "charger" + other.format(
                    "xiaomi,madrid-charger", 'status = "disabled";')),
                ("unknown.*ufshc", end, end + "ufs" + other.format("qcom,ufshc", "")),
                ("exports", end, end + "rtc" + other.format("arm,pl011", 'unixnu,adt-name = "rtc";')),
                ("exports", '        unixnu,adt-name = "uart0";\n', ""),
                ("board", '"xiaomi,madrid", ', ""),
                ("board", '"unixnu,madrid-virtual"', '"linux,dummy-virt"'),
                ("differs from dts/madrid", 'status = "okay"', 'status = "disabled"'),
                ("unknown.*madrid-peripheral'", '"xiaomi,madrid-peripherals"', '"xiaomi,madrid-peripheral"'),
                ("exports", 'adt-name = "madrid-peripherals"', 'adt-name = "peripherals"'),
                ("differs from dts/madrid", 'status = "okay"', 'reg = <0 0x10000000 0 0x1000>; status = "okay"'),
                ("timebase", "timebase-frequency = <19200000>", "timebase-frequency = <1000000000>"),
                ("timebase", "        timebase-frequency = <19200000>;\n", ""),
                ("memory: QEMU has", "0 0x80000000>", "0 0x40000000>"),
                ("no CPU", 'device_type = "cpu";', ""),
                ("cpus: QEMU has", "cpu@0 {", 'cpu@1 { device_type = "cpu"; compatible = "arm,armv8"; reg = <1>; };'
                                              "\n        cpu@0 {"),
                ("psci: QEMU has", '"hvc"', '"smc"'),
                ("gic registers: QEMU has", "0 0x80a0000", "0 0x80c0000"),
                ("0 nodes with arm,armv8-timer", 'compatible = "arm,armv8-timer";', ""),
                ("timer: QEMU has", "<1 11 4>", "<1 12 4>"),
                ("interrupts", "        interrupts = <1 13 4>, <1 14 4>, <1 11 4>, <1 10 4>;\n", ""),
                ("Missing interrupt-parent", "    interrupt-parent = <&intc>;\n", ""),
                ("serial: QEMU has", serial, "reg = <0 0x9040000 0 0x1000>;"),
                ("serial interrupt: QEMU has", "<0 1 4>", "<0 2 4>"),
                ("interrupts", "        interrupts = <0 1 4>;\n", ""),
                ("serial clocks", "        clocks = <&clk24mhz>, <&clk24mhz>;\n", ""),
                ("serial clocks: QEMU has", "<24000000>", "<19200000>"),
                ("the storage of QEMU", "<0x40 0x10008000 0 0x1000>", "<0x40 0x10010000 0 0x1000>"),
                ("the storage of QEMU", "<0 0x10000000 0 0x4000>", "<0 0x10000000 0 0x2000>"),
                ("belongs to the phone", "<0 0x10000000 0 0x4000>", "<0 0x1d84000 0 0x4000>")):
            with self.subTest(message, edit=edit), self.assertRaisesRegex((ValueError, Error), message):
                check(self.changed(edit), self.phone)

    def test_windows(self):
        """The driver maps addresses of the phone. None is a device of QEMU, and two are in its memory."""
        rows = windows(self.phone)
        self.assertEqual(len(rows), 14)
        devices = DEVICES[0], DEVICES[1] - DEVICES[0]
        self.assertFalse([row for row in rows if overlap(row, devices)])
        for row in MACHINE["gic registers"] + MACHINE["serial"]:
            self.assertTrue(devices[0] <= row[0] and row[0] + row[1] <= sum(devices))
        # XNU must not own these two, or the driver would map memory of the kernel once more, uncached.
        memory = [row for row in rows if overlap(row, MEMORY)]
        self.assertEqual(memory, [(0x81c60000, 0x20000), (0x82700000, 0x400000)])
        self.assertEqual([(row.base, row.size) for row in private()], memory)

    def test_apple_tree(self):
        """The board becomes a tree that has what ArmDTPlatform, ArmCpu, IOKit and the serial driver ask for."""
        nodes = virtual()
        plain = generate(VIRT, MEMORY)
        self.assertEqual(encode(boot_layout.read_adt(plain)), plain)
        check_references(nodes)
        for key, value in (("intc", "phandle"), ("uart0", "interrupt-parent")):
            path = f"/arm-io/{key}"
            row = {name: data for name, data in nodes[path].items() if value not in name}
            with self.subTest(path), self.assertRaisesRegex(ValueError, "no interrupt controller"):
                check_references({**nodes, path: row})
        # Without it AMFI panics, because the board has no power manager of Apple.
        self.assertEqual(nodes["/defaults"]["vmm-present"], struct.pack("<I", 1))
        self.assertEqual(nodes["/chosen"]["darwinboot-memory-size"], struct.pack("<Q", WINDOW))
        self.assertEqual({path for path in nodes if path.startswith("/arm-io/")},
                         {"/arm-io/intc", "/arm-io/uart0", "/arm-io/virtual-storage", "/arm-io/virtual-display",
                          "/arm-io/madrid-peripherals"})
        self.assertEqual(map_gic(nodes), MACHINE["gic registers"])
        self.assertEqual(nodes["/arm-io/madrid-peripherals"],
                         {"name": b"madrid-peripherals\0", "compatible": b"xiaomi,madrid-peripherals\0"})
        # IOMobileFramebuffer of iOS counts these nodes
        self.assertEqual(nodes["/arm-io/virtual-display"]["device_type"], b"display-subsystem\0")
        self.assertIn(b"xiaomi,madrid", nodes["/"]["compatible"].split(b"\0"))
        self.assertLessEqual({"/cpus/cpu0", "/defaults", "/options"}, nodes.keys())
        self.assertNotIn("/cpus/cpu1", nodes)
        first, chosen = nodes["/cpus/cpu0"], nodes["/chosen"]
        self.assertEqual((first["device_type"], first["reg"][:4]), (b"cpu\0", bytes(4)))
        self.assertEqual(timebase(plain), self.phone["/cpus"].scalar("timebase-frequency"))
        self.assertEqual(len(chosen["nvram-bank-size"]), 4)
        self.assertTrue(chosen["nvram-proxy-data"])
        base = struct.unpack("<3Q", nodes["/arm-io"]["ranges"])[1]
        serial = nodes["/arm-io/uart0"]
        self.assertEqual(struct.unpack("<2Q", serial["reg"]), (MACHINE["serial"][0][0] - base, 0x1000))
        self.assertEqual(struct.unpack("<3I", serial["interrupts"]), MACHINE["serial interrupt"][0])

    def test_interrupt_controller(self):
        """ArmCpu refuses the GICv2 of B1, and it uses the virtual timer, not the physical one of B1."""
        def changed(key, value):
            return {**virtual(), "/arm-io/intc": {**virtual()["/arm-io/intc"], key: value}}

        with self.assertRaisesRegex(ValueError, "GICv3 only"):
            map_gic(changed("compatible", b"arm,cortex-a15-gic\0"))
        for index, value in ((1, 0x1000), (3, 0x10000), (0, 1 << 40)):
            reg = list(struct.unpack("<4Q", virtual()["/arm-io/intc"]["reg"]))
            reg[index] = value
            with self.subTest(index=index), self.assertRaises(ValueError):
                map_gic(changed("reg", struct.pack("<4Q", *reg)))
        source = UNIXNU / "drivers/ArmCpu/ArmCpu.cpp"
        if not source.exists():
            self.skipTest("UniXNU has no drivers/ArmCpu, run tools/setup.py")
        text = source.read_text("utf8")
        self.assertIn('"arm,gic-v3", 11', text)
        enabled = re.search(r"kSgiPpiEnable = 1U \| \(1U << (\d+)\);", text)
        kind, number, _ = MACHINE["timer"][2]
        self.assertEqual((kind, 16 + number), (1, int(enabled[1])))

    def test_published_tree(self):
        """The phone still gets no device of this port: both nodes stay off and the kernel sees neither."""
        for name in ("/peripherals", "/charger"):
            self.assertEqual(self.phone[name].strings("status"), ["disabled"])
        nodes = self.published()
        # Only a virtual machine may say that it is one: programs of iOS can read this value, too.
        self.assertFalse({"serial-device", "vmm-present"} & nodes["/defaults"].keys())
        self.assertEqual([path for path in nodes if path.startswith("/arm-io/")], ["/arm-io/intc"])
        self.assertEqual(map_gic(nodes)[0][0], 0x17000000)
        self.assertFalse([path for path in nodes if "madrid" in path])
        for path in (BOARD_DTS, ROOT / "board.toml", *(ROOT / "configs").iterdir()):
            self.assertNotIn("virtual", path.read_text("utf8"), path)

    def published(self, **status):
        """The Apple device tree of the phone, here with some nodes switched on."""
        text = f'/include/ "{BOARD_DTS.as_posix()}"\n' + "".join(
            f'/ {{ {name} {{ status = "{value}"; }}; }};\n' for name, value in status.items())
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "board.dts"
            source.write_text(text, "utf8")
            return boot_layout.read_adt(generate(source, (1 << 32, 1 << 30)))

    def test_personality(self):
        """IOKit starts MdrPeripherals on the one node, and on no node of a tree that leaves it off."""
        rows = {path: personalities(path.read_text("utf8")) for path in patches()}
        found = {row["IOClass"]: row for path in rows for row in rows[path] if path.is_relative_to(UNIXNU)}
        self.assertEqual(found["ArmDTPlatform"]["IONameMatch"], "device-tree")
        self.assertEqual(found["ArmCpu"]["IOProviderClass"], "IOPlatformDevice")
        mine = [row for path in rows if path.is_relative_to(ROOT) for row in rows[path]
                if row.get("IOClass", "").startswith("Mdr")]
        for row in mine:
            # Without a name the battery would start on any node and read registers.
            name = {"MdrPeripherals": "madrid-peripherals", "MdrBattery": "madrid-charger",
                    "MdrVirtualStorage": "virtual-storage", "MdrVirtualDisplay": "virtual-display"}[row["IOClass"]]
            self.assertEqual((row["IOProviderClass"], row.get("IONameMatch")), ("IOPlatformDevice", name))
        self.assertEqual([row["IOClass"] for row in mine], ["MdrPeripherals", "MdrVirtualStorage", "MdrVirtualDisplay"])
        for node in ("virtual-storage", "virtual-display"):
            self.assertEqual(matches(virtual(), node), ["/arm-io/" + node])
            self.assertEqual(matches(self.published(charger="okay", peripherals="okay"), node), [])
        name = mine[0]["IONameMatch"]
        self.assertEqual(matches(virtual(), name), ["/arm-io/madrid-peripherals"])
        self.assertEqual(matches(self.published(), name), [])
        self.assertEqual(matches(self.published(charger="okay"), name), [])
        self.assertEqual(matches(self.published(peripherals="okay"), name), ["/arm-io/madrid-peripherals"])

    def test_patches(self):
        """The patches of this board come last and fit to what those of UniXNU leave. Class Xnu checks the source."""
        rows = patches()
        mine = [path for path in rows if not path.is_relative_to(UNIXNU)]
        self.assertEqual([path.name for path in mine], [
            "madrid-peripherals-personality.patch", "virtual-storage-personality.patch",
            "virtual-display-personality.patch", "pl011-serial-console.patch", "kernel-stack-shift.patch",
            "image4-without-monitor.patch", "platform-function-without-dext.patch", "lockdown-mode-public-state.patch",
            "spawn-attributes-of-ios-27.patch", "ram-log.patch"])
        self.assertEqual(rows[-len(mine):], mine)
        before = [line[1:] for line in mine[0].read_text("utf8").splitlines() if re.match(r'[ -]\s*"', line)]
        after = [line[1:] for line in (UNIXNU / "patches/xnu-12377/armvirt-platform-personality.patch").read_text(
            "utf8").splitlines() if re.match(r'[ +]\s*"', line)]
        self.assertEqual(len(before), 6)
        self.assertIn("\n".join(before), "\n".join(after))
        # UniXNU makes this header, so it needs no source of XNU.
        header = "pexpert/pexpert/arm64/BCM2837.h"
        with tempfile.TemporaryDirectory() as folder:
            apply(folder, [path for path in rows if header in path.read_text("utf8")], f"--include={header}")
            self.assertEqual((Path(folder) / header).read_text("utf8").count("#define PL011_UART\n"), 1)


class Driver(unittest.TestCase):
    """The real iokit/Peripherals.cpp on stand-ins for IOKit. An access to any register ends the program."""
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(temp.cleanup)
        out = Path(temp.name)
        for name in HEADERS:
            header = out / "xnu" / name
            header.parent.mkdir(parents=True, exist_ok=True)
            header.touch()
        cls.program = out / "start.exe"
        objects = compile_all([*BOARD, *ART, *GENERIC], ["-O1"], out)
        subprocess.run(["clang++", "-std=c++17", "-O1", "-Wall", "-Wextra", "-Werror", f"-I{out / 'xnu'}",
                        *(f"-I{path}" for path in INCLUDE), ROOT / "tests/virtual_board/start.cpp", *objects,
                        "-o", cls.program], check=True)
        cls.windows = [f"window {base:#x} {size:#x}" for base, size in windows(board_tree())]

    def start(self, case, compatible=None):
        name = (compatible or virtual()["/"]["compatible"]).hex()
        done = subprocess.run([self.program, case, name], capture_output=True, text=True, timeout=30)
        self.assertEqual(done.stderr, "")
        return done.returncode, done.stdout.splitlines()

    def test_idle(self):
        """It starts, says that there is no touch controller, and never looks again. It reads no register."""
        code, lines = self.start("idle")
        started = "start 1, registered 1, stopped 0, timer 1"
        self.assertEqual((code, lines), (0, [*self.windows, started, DRIVER, "next 0"]))
        self.assertTrue(dict(STAGES)["board"].search(DRIVER))

    def test_other_board(self):
        """The name of the board in the root node decides, and a refusal leaves no line in the log."""
        for name in (b"linux,dummy-virt\0", b"xiaomi,madrid2\0", b"unixnu,madrid-virtual\0", b"xiaomi,madrid"):
            self.assertEqual(self.start("idle", name), (0, ["start 0, registered 0, stopped 0, timer 0"]), name)

    def test_no_mapping(self):
        self.assertEqual(self.start("no-map"), (0, [*self.windows[:5], "start 0, registered 0, stopped 1, timer 0"]))

    def test_registers_are_noticed(self):
        """With a charger the driver would read the phone's power tables, so the virtual board may not have one."""
        code, lines = self.start("borrow")
        self.assertNotEqual(code, 0)
        self.assertEqual(lines[-1], "next 0")


@unittest.skipUnless(shutil.which("qemu-system-aarch64"), "needs qemu-system-aarch64")
class Qemu(unittest.TestCase):
    """The machine itself, stopped before its first instruction."""
    def machine(self, model=None):
        machine = qemu.Machine(None, cpu=model or cpu(adt()), gic=GIC)
        machine.command.append("-S")
        return machine

    def dump(self, gic):
        with tempfile.TemporaryDirectory() as folder:
            blob = Path(folder) / "virt.dtb"
            command = qemu.command(None, cpu=cpu(adt()), gic=gic)
            command[command.index("-M") + 1] += f",dumpdtb={blob}"
            subprocess.run([*command, "-display", "none"], check=True, capture_output=True, timeout=30)
            return resources(Tree(blob.read_bytes()))

    def test_machine(self):
        self.assertEqual(self.dump(GIC), MACHINE)
        older = self.dump(2)
        self.assertEqual({key for key in MACHINE if older[key] != MACHINE[key]}, {"gic", "gic registers", "timer"})

    def test_clock(self):
        """XNU gets the rate from the device tree and counts with the register, so a difference stops the command."""
        with self.machine() as machine:
            check_clock(machine, adt())
            nodes = virtual()
            other = {**nodes["/cpus/cpu0"], "timebase-frequency": struct.pack("<I", 10 ** 9)}
            with self.assertRaisesRegex(ValueError, "the CPU has 19200000 Hz, the device tree 1000000000 Hz"):
                check_clock(machine, encode({**nodes, "/cpus/cpu0": other}))
        # The CPU as QEMU has it
        with self.machine("max") as machine, self.assertRaisesRegex(ValueError, "the CPU has 1000000000 Hz"):
            check_clock(machine, adt())

    def test_registers(self):
        """Values that the device tree of QEMU lacks, and what is behind the windows of the driver."""
        with self.machine() as machine:
            ask = lambda line: machine.ask("human-monitor-command", **{"command-line": line})
            # GICD_PIDR2, which ArmCpu reads before it takes the controller
            self.assertEqual(int(ask("xp /1wx 0x800ffe8").split()[1], 16) >> 4 & 15, GIC)
            view = next(part for part in ask("info mtree -f").split("FlatView #") if 'AS "memory"' in part)
        rows = [(int(start, 16), int(end, 16) - int(start, 16) + 1, name) for start, end, name in re.findall(
            r"^\s+([0-9a-f]{16})-([0-9a-f]{16}) \(prio .*?\): (\S+)", view, re.M)]
        behind = {name for window in windows(board_tree()) for *row, name in rows if overlap(window, row)}
        self.assertEqual(behind, {"virt.flash0", "gpex_mmio_window", "mach-virt.ram"})
        stateful = [row for row in rows if DEVICES[0] <= row[0] < DEVICES[1]]
        self.assertEqual(max(start + size for start, size, _ in stateful), DEVICES[1])


class Xnu(unittest.TestCase):
    """The pinned source of XNU with every patch. Only its serial driver and its device tree reader run, in QEMU."""
    @classmethod
    def setUpClass(cls):
        commit = iokit.pins()["xnu"]
        if subprocess.run(["git", "-C", XNU, "cat-file", "-e", f"{commit}^{{commit}}"], capture_output=True).returncode:
            raise unittest.SkipTest(f"no source of XNU {commit[:12]} in {XNU}, see MDR_XNU")
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(temp.cleanup)
        cls.out = Path(temp.name)
        cls.tree = cls.out / "xnu"
        cls.tree.mkdir()
        source = subprocess.run(["git", "-C", XNU, "archive", commit, "iokit", "pexpert", "osfmk", "bsd", "libkern",
                                 "config", "makedefs", "security", "san", "libsa", "EXTERNAL_HEADERS", "libsyscall",
                                 "tools", "Makefile"], check=True, capture_output=True).stdout
        subprocess.run(["tar", "-x", "-C", cls.tree], input=source, check=True)
        apply(cls.tree, patches())

    def test_kernel_table(self):
        table = (self.tree / "iokit/KernelConfigTables.cpp").read_text("utf8")
        rows = personalities(re.sub("^", " ", table, flags=re.M))
        self.assertEqual([row["IOClass"] for row in rows][:7], [
            "ArmCpu", "ArmVirtPlatform", "ArmDTPlatform", "MdrPeripherals", "MdrVirtualStorage", "MdrVirtualDisplay",
            "IOPanicPlatform"])

    def test_start(self):
        """What the command relies on: the names of a boot argument and a property, and the wait for a disk."""
        def source(path):
            return (self.tree / path).read_text("utf8")
        name, _, scale = next(word for word in kernel_boot.ARGUMENTS.split() if "scale" in word).partition("=")
        self.assertIn(f'PE_parse_boot_argn("{name}", &boot_arg,', source("osfmk/kern/machine.c"))
        self.assertIn("uint64_t boot_arg = 0;", source("osfmk/kern/machine.c"))
        self.assertGreater(int(scale), 1)
        key = kernel_boot.NEEDED["com.apple.kernel"]
        self.assertIn(f'"{key}", &value, &size) == kSuccess &&\n\t    size == sizeof(int)',
                      source("osfmk/arm64/machine_routines.c"))
        wait = re.findall(r"#define ROOTDEVICETIMEOUT +(\d+)", source("iokit/bsddev/IOKitBSDInit.cpp"))
        self.assertLess(kernel_boot.SETTLE + 10, min(map(int, wait)))

    def test_spawn_attributes(self):
        """libsystem_kernel of iOS 27.0.1 stores the attributes of a new process at these places, seen in its code."""
        text = (self.tree / "bsd/sys/spawn_internal.h").read_text("utf8")
        struct = re.search(r"^typedef struct _posix_spawnattr \{.+?^\} \*_posix_spawnattr_t;", text, re.M | re.S)[0]
        places = {"apptype": 0x24, "jetsam_flags": 0x40, "thread_limit": 0x5c, "platform": 0x6c, "options": 0x80,
                  "port_soft_limit": 0x84, "filedesc_soft_limit": 0x8c, "crash_behavior": 0x94,
                  "crash_behavior_deadline": 0xa0, "launch_type": 0xa8, "sec_flags": 0xac, "crash_count": 0xb4,
                  "throttle_timeout": 0xb8, "kqworkloop_soft_limit": 0xbc, "kqworkloop_hard_limit": 0xc0,
                  "conclave_mem_limit": 0xc4, "ports": 0xc8, "conclave_id": 0xf8}
        code = ["#include <stdbool.h>", "#include <stddef.h>", "#include <stdint.h>", "#define NBINPREFS 4",
                "typedef int pid_t, cpu_type_t, cpu_subtype_t, task_role_t; typedef uint32_t sigset_t;",
                "typedef void *_posix_spawn_port_actions_t, *_posix_spawn_mac_policy_extensions_t;", struct]
        code += [f'_Static_assert(offsetof(struct _posix_spawnattr, psa_{name}) == {at}, "{name}");'
                 for name, at in places.items()]
        code.append('_Static_assert(sizeof(struct _posix_spawnattr) == 0x100, "size");')
        subprocess.run(["clang", "--target=aarch64-none-elf", "-ffreestanding", "-fsyntax-only", "-x", "c", "-"],
                       input="\n".join(code), text=True, check=True)

    def port(self, tree, header=None):
        """What comes out of the serial port if the driver of XNU gets this Apple device tree."""
        stand = self.out / "stand"
        shutil.rmtree(stand, ignore_errors=True)
        real = ("pexpert/device_tree.h", "pexpert/arm/pl011.h", "pexpert/arm64/BCM2837.h")
        files = [self.tree / "pexpert" / name for name in ("arm/pe_serial.c", "gen/device_tree.c", *real)]
        include = re.compile(r"^\s*#\s*include <(.+?)>", re.M)
        names = {name for path in files for name in include.findall(path.read_text("utf8"))}
        for name in names - set(real) - {"stdint.h", "stdbool.h", "stddef.h"}:
            (stand / name).parent.mkdir(parents=True, exist_ok=True)
            (stand / name).touch()
        (stand / "pexpert/arm64/board_config.h").write_text("#include <pexpert/arm64/BCM2837.h>\n", "ascii")
        if header is not None:
            (stand / "pexpert/arm64/BCM2837.h").write_text(header, "utf8")
        objects = []
        for source in (ROOT / "tests/handoff/Start.S", ROOT / "tests/virtual_board/serial.c"):
            objects.append(self.out / f"{source.stem}.o")
            subprocess.run(["clang", "--target=aarch64-none-elf", "-mgeneral-regs-only", "-mstrict-align",
                            "-ffreestanding", "-fno-stack-protector", "-fpie", "-O2", "-D__APPLE_API_PRIVATE",
                            f"-I{stand}", f"-I{self.tree / 'pexpert'}", f"-I{self.tree}", "-c", source,
                            "-o", objects[-1]], check=True)
        binary, script, base, size = self.out / "serial.bin", self.out / "serial.ld", 0x48000000, 1 << 20
        # The driver has a table of functions, so the program is linked for the address where QEMU puts it.
        script.write_text(f"SECTIONS {{ . = {base:#x}; .text : {{ *(.text.start) *(.text*) }}"
                          f" .rodata : {{ *(.rodata*) }} .data : {{ *(.data*) }} .bss (NOLOAD) : {{ *(.bss*) }}"
                          f" stack_top = {base + size:#x};"
                          " /DISCARD/ : { *(.comment .note* .eh_frame*) } }\n", "ascii")
        subprocess.run(["ld.lld", "-T", script, "--oformat=binary", *objects, "-o", binary], check=True)
        # movz x0, #hi16(data), lsl #16; b _start
        data = struct.pack("<II", 0xd2a00000 | (base + size) >> 16 << 5, 0x14000001) + binary.read_bytes().ljust(
            size, b"\0") + struct.pack("<Q", len(tree)) + tree
        binary.write_bytes(data)
        machine = qemu.Machine(None, cpu=cpu(adt()), gic=GIC)
        path = str(binary).replace(",", ",,")
        machine.command += ["-device", f"loader,file={path},addr={base - 8:#x},cpu-num=0,force-raw=on"]
        with machine:
            return machine.wait(r"XNU pe_serial.c: ready|STOP: .+", seconds=10)

    @unittest.skipIf(MISSING, f"missing: {', '.join(MISSING)}")
    def test_serial_port(self):
        """The driver finds the port in the Apple device tree of the virtual board and prints."""
        self.assertEqual(self.port(adt()), "XNU pe_serial.c: ready")
        nodes = virtual()
        handle = {**nodes["/arm-io/uart0"]}
        del handle["AAPL,phandle"]
        self.assertIn("Unable to find a devicetree node", self.port(encode({**nodes, "/arm-io/uart0": handle})))
        # The phone names no serial port, so its kernel does not look for one.
        self.assertEqual(self.port(generate(BOARD_DTS, (1 << 32, 1 << 30))), "STOP: no serial device")
        header = (self.tree / "pexpert/pexpert/arm64/BCM2837.h").read_text("utf8").replace("#define PL011_UART\n", "")
        self.assertIn("Unable to find serial device driver", self.port(adt(), header))


if __name__ == "__main__":
    unittest.main()
