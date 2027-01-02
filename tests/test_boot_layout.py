# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Invented 1 GiB test bank above 4 GiB. No address, image size or display mode is a phone reading."""
from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch

import sequence   # finds the tools
from boot_layout import add_handles, build, encode_adt, generate_adt, read_adt, write
from build import ROOT, UNIXNU
from memory_map import Region, inventory
from test_memory_map import blob, memory, wide
from tree import BOARD_DTS, Tree, compile_dts
from unixnu import cli
from unixnu.devicetree import generate, node

BANK, CAPACITY, PAGE = 1 << 32, 1 << 30, 1 << 14
INTC = "/soc/interrupt-controller@17000000"
ARGS, TREE = BANK + 0x523c000, BANK + 0x5240000
PLAN = """
kind = "synthetic"
source = "test_boot_layout.py: synthetic handoff A"
environment = "main"

[kernel]
source = "made-up loaded VM span, not file length"
base = 0x104004000
size = 0x1234567
virtual_base = 0xffff000000004000
window_size = 0x10000000

[framebuffer]
source = "synthetic 800x600 GOP with row padding"
base = 0x132000000
size = 0x400000
width = 800
height = 600
stride = 3328
format = "BGRX8888"

[[firmware]]
source = "test firmware"
base = 0x131000000
size = 0x40000

[log]
source = "last page of test bank"
base = 0x13fffc000
size = 0x4000

[[dynamic]]
source = "synthetic allocator result A"
request = "/reserved-memory/pool:size"
base = 0x120200000
size = 0x200000
alignment = 0x200000

[sidecars]
GpuAddon = 0x4000
TrustCache = 0x5000
RAMDisk = 0x2000000
"""


def synthetic():
    pool = ("pool", {"size": wide(2 << 20), "alignment": wide(2 << 20),
                     "alloc-ranges": wide(BANK + 0x20000000, 64 << 20)}, [])
    fixed = ("fixed", {"reg": wide(BANK + 0x30001040, 0x4090), "no-map": b""}, [])
    return blob(pool, fixed, nodes=[memory(wide(BANK, CAPACITY))], reservations=[(BANK, PAGE)])


def iokit_interrupts(nodes):
    """The controllers and arguments that IODTMapInterruptsSharing of XNU ac9718fb finds for every node.

    A LookupError stands for what the kernel does not survive. This follows IODeviceTreeSupport.cpp and not the check in
    the tool. UniXNU writes no interrupt-map, so that branch is missing."""
    known = [(row["AAPL,phandle"], path) for path, row in nodes.items()
             if path != "/" and "#interrupt-cells" in row and "AAPL,phandle" in row]
    found = {}
    for path, row in nodes.items():
        rest, parents = row.get("interrupts", b""), row.get("interrupt-parent", b"")
        while rest:
            at = 4 * len(found.get(path, ()))
            if len(parents) >= 4:
                handle = parents[at:at + 4] if at + 4 <= len(parents) else parents[:4]
                parent = next((name for value, name in known if value == handle), None)
            else:
                parent = None if "interrupt-controller" in row else path.rpartition("/")[0] or "/"
            if parent is None:
                raise LookupError(f"{path}: IODTGetICellCounts reads a null pointer")
            if "interrupt-controller" not in nodes[parent]:
                raise LookupError(f"{path}: IODTMapOneInterrupt never returns")
            count, = struct.unpack("<I", nodes[parent]["#interrupt-cells"])
            name = "IOInterruptController%08X" % struct.unpack("<I", nodes[parent]["AAPL,phandle"])
            found.setdefault(path, []).append((name, struct.unpack_from(f"<{count}I", rest)))
            rest = rest[4 * count:]
    return found


class Layout(unittest.TestCase):
    def setUp(self):
        self.found = inventory(synthetic())
        self.plan = tomllib.loads(PLAN)

    def reject(self, message, *, found=None, **changes):
        with self.assertRaisesRegex(ValueError, message):
            build(found or self.found, {**self.plan, **changes})

    def test_real_adt_and_place_image(self):
        before = deepcopy(self.found)
        report, data = build(self.found, self.plan)
        self.assertEqual(before, self.found)
        self.assertEqual(report["kind"], "synthetic")
        self.assertEqual(report["adt_sha256"], sha256(data).hexdigest())
        rows = report["ranges"]
        self.assertEqual(rows["boot_args"]["base"], ARGS)
        self.assertEqual(rows["boot_args"]["size"], 0x480)
        self.assertEqual((rows["device_tree"]["base"], rows["device_tree"]["size"]), (TREE, len(data)))
        self.assertEqual(report["device_tree_virtual"], 0xffff000001240000)
        self.assertEqual(rows["RAMDisk"]["base"], TREE + PAGE)
        self.assertEqual(rows["TrustCache"]["base"], TREE + PAGE + 0x2000000)
        self.assertEqual(rows["GpuAddon"]["base"], TREE + 3 * PAGE + 0x2000000)
        self.assertEqual(report["top_of_kernel_data"], TREE + 4 * PAGE + 0x2000000)
        self.assertEqual(rows["fixed[0]"]["base"], BANK)
        self.assertEqual(rows["fixed[1]"]["protected_base"], BANK + 0x30000000)
        self.assertEqual(rows["fixed[1]"]["protected_size"], 2 * PAGE)
        self.assertEqual(rows["dynamic[0]"]["base"], BANK + 0x20200000)
        self.assertEqual(rows["log"]["base"] + rows["log"]["size"], BANK + CAPACITY)
        self.assertEqual(report["framebuffer"]["stride"], 3328)
        self.assertIn("firmware[0]", rows)
        self.assertNotIn("random-seed", json.dumps(report))

        nodes = read_adt(data)
        self.assertEqual(nodes["/"]["compatible"], b"V57AP\0iPhone18,3\0AppleARM\0xiaomi,madrid\0qcom,sm8975\0")
        chosen = nodes["/chosen"]
        self.assertEqual(struct.unpack("<Q", chosen["dram-base"]), (BANK,))
        self.assertEqual(struct.unpack("<Q", chosen["dram-size"]), (CAPACITY,))
        self.assertEqual(struct.unpack("<Q", chosen["darwinboot-memory-size"]), (256 << 20,))
        self.assertEqual(chosen["osenvironment"], b"main\0")
        self.assertEqual(len(chosen["random-seed"]), 256)
        self.assertEqual(len(chosen["nvram-proxy-data"]), 8192)
        self.assertEqual(nodes["/chosen/memory-map"], {"name": b"memory-map\0", "RAMDisk": bytes(16),
                                                      "TrustCache": bytes(16), "GpuAddon": bytes(16)})
        self.assertEqual(len([p for p in nodes if p.startswith("/cpus/cpu")]), 8)
        self.assertEqual(nodes["/cpus/cpu0"]["state"], b"running\0")
        self.assertEqual(nodes["/psci"]["method"], b"smc\0")
        self.assertEqual([p for p in nodes if p.startswith("/arm-io/")], ["/arm-io/intc"])

    def test_matches_unixnu_make_adt_except_random_seed(self):
        with tempfile.TemporaryDirectory() as out:
            folder = Path(out)
            tree, plan, output = folder / "tree.dtb", folder / "plan.toml", folder / "output"
            tree.write_bytes(synthetic())
            plan.write_text(PLAN, "utf8")
            write(tree, plan, output, synthetic=True)
            actual = (output / "kernel.macho.adt").read_bytes()
            self.assertEqual(json.loads((output / "layout.json").read_text("utf8"))["adt_sha256"],
                             sha256(actual).hexdigest())
            # Independent input to the pinned standalone UniXNU tool. No call to the layout builder here.
            source = folder / "public.dts"
            source.write_text(f'/include/ "{BOARD_DTS.as_posix()}"\n'
                              '/ { memory@100000000 { device_type = "memory"; reg = <1 0 0 0x40000000>; }; };\n',
                              "utf8")
            dtb, board, reference = folder / "public.dtb", folder / "board.toml", folder / "reference.adt"
            dtb.write_bytes(compile_dts(source))
            board.write_text((ROOT / "board.toml").read_text("utf8") +
                             '\n[payload.adt]\nowned_memory_size = 0x10000000\n[adt.chosen.string]\n'
                             'osenvironment = "main"\n', "utf8")
            profile = ROOT / "os-profiles" / "ios-27.0.1-24A446-v57ap" / "profile.toml"
            subprocess.run([sys.executable, UNIXNU / "scripts/make-adt.py", "--dtb", dtb, "--board", board,
                            "--os-profile", profile, "--output", reference, "--data-ramdisk", "--gpu-addon",
                            "--trust-cache"], check=True, capture_output=True)
            expected = reference.read_bytes()
            self.assertEqual(encode_adt(read_adt(expected)), expected)
            # Two differences. After its phandle the intc has the same value once more, under the name for XNU.
            handle = struct.pack("<2I", 4, Tree(dtb.read_bytes())[INTC].scalar("phandle"))
            start = expected.index(b"name".ljust(32, b"\0") + struct.pack("<I", 5) + b"intc\0") - 8
            end = expected.index(b"phandle".ljust(32, b"\0") + handle, start) + 40
            count, = struct.unpack_from("<I", expected, start)
            expected = (expected[:start] + struct.pack("<I", count + 1) + expected[start + 4:end] +
                        b"AAPL,phandle".ljust(32, b"\0") + handle + expected[end:])
            # And behind everything else in /chosen is the place of the log: base and size of the plan.
            log = tomllib.loads(PLAN)["log"]
            start = expected.index(b"name".ljust(32, b"\0") + struct.pack("<I", 7) + b"chosen\0") - 8
            end = expected.index(b"name".ljust(32, b"\0") + struct.pack("<I", 11) + b"memory-map\0", start) - 8
            count, = struct.unpack_from("<I", expected, start)
            expected = (expected[:start] + struct.pack("<I", count + 1) + expected[start + 4:end] +
                        b"ram-log".ljust(32, b"\0") + struct.pack("<I2Q", 16, log["base"], log["size"]) + expected[end:])
            seed = read_adt(actual)["/chosen"]["random-seed"]
            self.assertEqual(actual.replace(seed, read_adt(expected)["/chosen"]["random-seed"]), expected)
            # An earlier result stays, and nothing private lands in the repository.
            for taken in (output, ROOT / "build/layout"):
                with self.subTest(output=taken.name), self.assertRaisesRegex(ValueError, "new directory"):
                    write(tree, plan, taken, synthetic=True)

    def extended(self, nodes):
        """The published tree with more exported nodes: what dtc makes of it and the kernel.macho.adt."""
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "board.dts"
            source.write_text(f'/include/ "{BOARD_DTS.as_posix()}"\n/ {{ {nodes} }};\n', "utf8")
            with patch("boot_layout.BOARD_DTS", source):
                return Tree(compile_dts(source)), read_adt(build(self.found, self.plan)[1])

    def test_published_interrupt_controller(self):
        """The intc of the SoC tree has an interrupt itself, so XNU looks for its controller on every start."""
        intc = Tree(compile_dts(BOARD_DTS))[INTC]
        name = f"IOInterruptController{intc.scalar('phandle'):08X}"
        window = Region("test", "XNU", 0, 256 << 20)
        plain = read_adt(generate_adt(Region("test", "memory", BANK, CAPACITY), window, self.plan))
        with self.assertRaisesRegex(LookupError, "/arm-io/intc: .* null pointer"):
            iokit_interrupts(plain)
        nodes = read_adt(build(self.found, self.plan)[1])
        self.assertEqual(iokit_interrupts(nodes), {"/arm-io/intc": [(name, tuple(intc.cells("interrupts")))]})

    def test_nodes_with_interrupts(self):
        """A node below the intc, a second controller and a node below that one find the right controller."""
        leaf = ('leaf { compatible = "test,leaf"; unixnu,adt-name = "leaf"; interrupt-parent = <&second>;'
                ' interrupts = <3 1>, <4 1>; };')
        second = ('second: second { compatible = "test,second"; #interrupt-cells = <2>; interrupt-controller;'
                  ' interrupts = <0 7 4>; %s };' + leaf)
        source, nodes = self.extended(second % 'unixnu,adt-name = "second";')
        names = {}
        for node_ in source.nodes.values():
            if "unixnu,adt-name" in node_.properties and node_.enabled():
                row = nodes["/arm-io/" + node_.strings("unixnu,adt-name")[0]]
                handle = node_.scalar("phandle") if "phandle" in node_.properties else None
                names[node_.name] = f"IOInterruptController{handle or 0:08X}"
                self.assertEqual(row.get("AAPL,phandle"), handle and struct.pack("<I", handle))
        self.assertEqual(len(names), 3)
        intc = names["interrupt-controller@17000000"]
        self.assertEqual(iokit_interrupts(nodes), {
            "/arm-io/intc": [(intc, (1, 9, 4))], "/arm-io/second": [(intc, (0, 7, 4))],
            "/arm-io/leaf": [(names["second"], (3, 1)), (names["second"], (4, 1))]})
        # UniXNU checks references in the hardware tree only. The Apple tree has no second node here.
        with self.assertRaisesRegex(ValueError, "/arm-io/leaf: .* not in the Apple tree"):
            self.extended(second % "")
        nexus = ('second: second { compatible = "test,second"; unixnu,adt-name = "second"; #address-cells = <0>;'
                 ' #interrupt-cells = <2>; interrupt-map = <3 1 &intc 0 7 4>, <4 1 &intc 0 8 4>; };')
        with self.assertRaisesRegex(ValueError, "/arm-io/leaf: .* no interrupt controller"):
            self.extended(nexus + leaf)

    def test_handles(self):
        """Every handle has one owner, and every interrupt a complete controller."""
        one, two = struct.pack("<I", 1), struct.pack("<I", 2)
        gic = {"phandle": one, "interrupt-controller": b"", "#interrupt-cells": two}
        user = {"interrupt-parent": one, "interrupts": bytes(16)}
        before = {"/": {}, "/gic": gic, "/user": user}
        nodes = add_handles(before)
        self.assertEqual(nodes, {"/": {}, "/gic": {**gic, "AAPL,phandle": one}, "/user": user})
        self.assertNotIn("AAPL,phandle", gic)
        self.assertEqual(add_handles(nodes), nodes)   # also when UniXNU writes the property itself one day
        self.assertEqual(len(iokit_interrupts(nodes)["/user"]), 2)
        for reason, changes in (
                ("differs", {"/gic": {**gic, "AAPL,phandle": two}}),
                ("also /gic", {"/other": {"phandle": one}}),
                ("also /gic", {"/other": {"AAPL,phandle": one}}),
                ("invalid", {"/other": {"phandle": bytes(4)}}),
                ("invalid", {"/other": {"phandle": one + two}}),
                ("not in the Apple tree", {"/user": {**user, "interrupt-parent": two}}),
                ("not in the Apple tree", {"/user": {"interrupt-parent": two}}),
                ("not in the Apple tree", {"/user": {"interrupts": bytes(16)}}),
                ("no interrupt controller", {"/other": {"phandle": two}, "/user": {**user, "interrupt-parent": two}}),
                ("cells", {"/gic": {**gic, "#interrupt-cells": bytes(4)}}),
                ("cells", {"/gic": {key: gic[key] for key in ("phandle", "interrupt-controller")}}),
                ("cells", {"/user": {**user, "interrupts": bytes(12)}}),
                ("cells", {"/user": {**user, "interrupts": b""}})):
            with self.subTest(reason=reason, changes=changes), self.assertRaisesRegex(ValueError, reason):
                add_handles({**before, **changes})

    def test_encoder(self):
        nodes = read_adt(build(self.found, self.plan)[1])
        self.assertEqual(read_adt(encode_adt(nodes)), nodes)
        for reason, changes in (("encoding", {"/none/child": {"name": b"child\0"}}),
                                ("encoding", {"/options": {"name": b"other\0"}}),
                                ("size", {"/options": {"name": b"options\0", "x": bytes(16 << 20)}})):
            with self.subTest(changes=list(changes)), self.assertRaisesRegex(ValueError, reason):
                encode_adt({**nodes, **changes})

    def test_empty_or_large_sidecar_list(self):
        report, data = build(self.found, {**self.plan, "sidecars": {}})
        self.assertEqual(read_adt(data)["/chosen/memory-map"], {"name": b"memory-map\0"})
        self.assertEqual(report["top_of_kernel_data"], TREE + PAGE)
        self.plan["sidecars"]["RootPolicies"] = 0x8800
        report, data = build(self.found, self.plan)
        self.assertEqual(read_adt(data)["/chosen/memory-map"]["RootPolicies"], bytes(16))
        self.assertEqual(report["top_of_kernel_data"], TREE + 7 * PAGE + 0x2000000)
        self.reject("one block", sidecars={"RAMDisk": 220 << 20})
        self.reject("overflows", sidecars={"RAMDisk": (1 << 64) - 1})
        self.reject("unknown sidecar", sidecars={"Kernel": 1})
        self.reject("TrustCache", sidecars={"TrustCache": (16 << 20) + 1})
        self.reject("GpuAddon", sidecars={"GpuAddon": 23})

    def test_larger_adt_moves_the_next_input(self):
        def expanded(dtb, config, **inputs):
            config["adt"]["options"] = {"bytes": {"test-only": "00" * PAGE}}
            return generate(dtb, config, **inputs)

        with patch("boot_layout.devicetree.generate", side_effect=expanded):
            report, data = build(self.found, {**self.plan, "sidecars": {"RAMDisk": PAGE + 1}})
        self.assertGreater(len(data), PAGE)
        rows = report["ranges"]
        self.assertEqual(rows["device_tree"]["protected_size"], 2 * PAGE)
        self.assertEqual(rows["RAMDisk"]["base"], TREE + 2 * PAGE)
        self.assertEqual(rows["RAMDisk"]["size"], 2 * PAGE)
        self.assertEqual(report["top_of_kernel_data"], TREE + 4 * PAGE)

    def test_record_of_android(self):
        """XNU learns the place from the tree, and nothing else may be there."""
        row = {"source": "where Android leaves it", "base": BANK + 0x38000000, "size": 13 << 20}
        report, data = build(self.found, {**self.plan, "record": row})
        self.assertEqual(report["ranges"]["record"]["base"], row["base"])
        self.assertEqual(read_adt(data)["/chosen"]["mdr-record"], struct.pack("<2Q", row["base"], row["size"]))
        self.assertNotIn("mdr-record", read_adt(build(self.found, self.plan)[1])["/chosen"])
        self.reject("another size", record={**row, "size": 12 << 20})
        self.reject("whole 16 KiB pages", record={**row, "base": row["base"] + 4096})
        self.reject("overlap", record={**row, "base": self.plan["firmware"][0]["base"]})
        self.reject("missing or unexpected", record={"base": row["base"], "size": row["size"]})

    def test_second_bank(self):
        extra = ("cache", {"reg": wide(PAGE, PAGE)}, [])
        banks = memory(wide(PAGE, PAGE, BANK, CAPACITY))
        found = inventory(blob(extra, nodes=[banks]))
        # The first byte after the XNU window is a valid start for an external log.
        log = {**self.plan["log"], "base": 0x114004000}
        report, _ = build(found, {**self.plan, "dynamic": [], "log": log})
        self.assertEqual(report["dram"]["base"], BANK)
        self.assertEqual(report["ranges"]["fixed[0]"]["base"], PAGE)
        self.assertEqual(report["window"]["base"] + report["window"]["size"], log["base"])
        self.assertEqual([bank["base"] for bank in report["banks"]], [BANK])
        # A page that is left over in the other bank may hold the log. XNU only hears about the bank of its window.
        found = inventory(blob(extra, nodes=[memory(wide(PAGE, 2 * PAGE, BANK, CAPACITY))]))
        plan = {**self.plan, "dynamic": [], "log": {**log, "base": 2 * PAGE}}
        report, data = build(found, plan)
        self.assertEqual([bank["base"] for bank in report["banks"]], [BANK, PAGE])
        self.assertEqual(report["dram"], report["banks"][0])
        self.assertEqual(struct.unpack("<Q", read_adt(data)["/chosen"]["dram-base"]), (BANK,))
        for base, reason in ((PAGE, "overlaps"), (3 * PAGE, "outside DRAM")):
            self.reject(reason, found=found, **{**plan, "log": {**log, "base": base}})

    def test_banks_read_from_the_phone(self):
        """The stock tree has an empty place for DRAM. Only readings in the plan fill it, and they pass all checks."""
        cache = ("cache", {"reg": wide(PAGE, PAGE)}, [])
        found = inventory(blob(cache, nodes=[memory(wide(0, 0, PAGE, PAGE))]))
        plan = {**self.plan, "dynamic": []}
        low = {"source": "reading, line 1", "base": 4 * PAGE, "size": 4 * PAGE}
        high = {"source": "reading, line 2", "base": BANK, "size": CAPACITY}
        self.reject("empty DRAM placeholder", found=found, **plan)
        report, data = build(found, {**plan, "bank": [low, high]})
        self.assertEqual([(bank["source"], bank["base"]) for bank in report["banks"]],
                         [("bank[1] (reading, line 2)", BANK), ("bank[0] (reading, line 1)", 4 * PAGE)])
        self.assertEqual(struct.unpack("<Q", read_adt(data)["/chosen"]["dram-size"]), (CAPACITY,))
        self.assertIn("/memory", next(iter(found.unknown)))   # build() leaves its input alone
        for rows, reason in (([], "expected a list"), ({}, "expected a list"), ([low], "window outside"),
                             ([high, {**low, "base": BANK + CAPACITY - PAGE}], "overlaps"),
                             ([high, {**low, "base": PAGE}], "overlaps"), ([high, high], "overlaps"),
                             ([{**high, "size": CAPACITY - 1}], "whole"), ([{**high, "source": ""}], "source"),
                             ([{"base": BANK, "size": CAPACITY}], "missing"),
                             ([{**high, "base": 0}], "invalid")):
            with self.subTest(rows=rows):
                self.reject(reason, found=found, **{**plan, "bank": rows})
        # A tree that names its memory must not be overruled, and no other gap is filled this way.
        self.reject("no single empty", bank=[high])
        other = replace(found, unknown={**found.unknown, "/memory@1": "memory without reg"})
        self.reject("memory without reg", found=other, **{**plan, "bank": [high]})

    def test_banks_as_the_boot_loader_writes_them(self):
        """An entry can be empty or begin inside a page, and what has no-map is in no bank."""
        def found(*fixed):
            return inventory(blob(*fixed, nodes=[memory(wide(0, 0))]))

        firmware = ("firmware", {"reg": wide(8 * PAGE, 0x800), "no-map": b""}, [])
        high = {"source": "reading", "base": BANK, "size": CAPACITY}
        rows = [{**high, "base": 8 * PAGE + 0x800, "size": 3 * PAGE}, {**high, "base": 20 * PAGE, "size": 0},
                {**high, "base": 30 * PAGE + 1, "size": PAGE}, high]
        plan = {**self.plan, "dynamic": [], "bank": rows, "log": {**self.plan["log"], "base": 9 * PAGE}}
        report, _ = build(found(firmware), plan)
        self.assertEqual([(bank["source"], bank["base"], bank["size"]) for bank in report["banks"]],
                         [("bank[3] (reading)", BANK, CAPACITY), ("bank[0] (reading)", 9 * PAGE, 2 * PAGE)])
        for base in (8 * PAGE, 11 * PAGE, 20 * PAGE, 30 * PAGE):
            self.reject("log: outside DRAM", found=found(firmware), **{**plan, "log": {**plan["log"], "base": base}})
        for base, size, flags, reason in ((20 * PAGE, PAGE, {}, "fixed range outside known memory"),
                                          (8 * PAGE, PAGE, {"no-map": b""}, "fixed range partly outside memory"),
                                          (BANK - PAGE, 2 * PAGE, {"no-map": b""}, "fixed range partly outside"),
                                          (BANK + CAPACITY - PAGE, 2 * PAGE, {}, "fixed range partly outside")):
            with self.subTest(base=base, size=size):
                self.reject(reason, found=found(("other", {"reg": wide(base, size), **flags}, [])), **plan)
        # XNU hears about its own bank as it is, and the firmware looks for exactly this one.
        for row in ({**high, "base": BANK - 0x800, "size": CAPACITY + 0x800}, {**high, "size": CAPACITY + 0x1000}):
            self.reject("no whole 16 KiB pages", found=found(), **{**plan, "bank": [*rows[:3], row]})
        for size in (-1, None, False, "0"):
            self.reject("size: invalid", found=found(), **{**plan, "bank": [{**high, "size": size}]})

    def test_no_output_for_invalid_or_unlabelled_input(self):
        with tempfile.TemporaryDirectory() as out:
            folder = Path(out)
            tree, plan, output = folder / "test.dtb", folder / "test.toml", folder / "output"
            tree.write_bytes(synthetic())
            for content, flag, reason in ((PLAN, False, "kind"), (PLAN.replace("synthetic", "handoff"), False, "FDT"),
                                          (PLAN + "\n[log]\n", True, "twice"),
                                          (PLAN.replace("0x13fffc000", hex(TREE)), True, "overlaps")):
                plan.write_text(content, "utf8")
                with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                    write(tree, plan, output, flag)
                self.assertFalse(output.exists())

    def test_unresolved_or_fragmented_dram(self):
        with patch("boot_layout.generate_adt") as encoder:
            for ram in (wide(0, 0), wide(0, 0, BANK, CAPACITY), wide(BANK, CAPACITY // 8, 2 * BANK, CAPACITY),
                        wide(BANK + 1, CAPACITY), wide(BANK, CAPACITY - 1)):
                with self.subTest(ram=ram):
                    self.reject("DRAM", found=inventory(blob(nodes=[memory(ram)])))
            self.reject("DRAM", found=replace(self.found, memory=[]))
            self.reject("unresolved", found=replace(self.found, unknown={"/reserved-memory/new": "no size"}))
            self.reject("no placement", dynamic=[])
            encoder.assert_not_called()

    def test_all_required_evidence(self):
        for key in self.plan:
            reduced = self.plan.copy()
            del reduced[key]
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, key):
                build(self.found, reduced)
        for field in ("base", "size", "virtual_base", "window_size"):
            for value in (0, -1, None, True, "1", 1 << 64):
                with self.subTest(field=field, value=value):
                    self.reject("invalid", kernel={**self.plan["kernel"], field: value})
        self.reject("missing source", source="  ")
        self.reject("layout kind", kind="phone")
        self.reject("OS environment", environment="debug")
        self.reject("missing ranges", firmware=[])
        self.reject("unexpected", boot_args={"base": ARGS})
        self.reject("unexpected", device_tree={"base": TREE})
        for key in ("kernel", "framebuffer", "firmware", "log", "dynamic"):
            original = self.plan[key]
            entry = original[0] if isinstance(original, list) else original
            for field in entry:
                incomplete = entry.copy()
                del incomplete[field]
                value = [incomplete] if isinstance(original, list) else incomplete
                with self.subTest(key=key, field=field):
                    self.reject("missing", **{key: value})

    def test_external_ranges_cannot_touch_any_part_of_window(self):
        for location in (self.plan["kernel"]["base"], ARGS, TREE, TREE + PAGE, BANK + 0x14000000):
            with self.subTest(location=location):
                self.reject("overlaps", log={**self.plan["log"], "base": location})
        self.reject("overlaps", framebuffer={**self.plan["framebuffer"], "base": TREE})
        self.reject("overlaps", firmware=[{**self.plan["firmware"][0], "base": ARGS}])
        self.reject("overlaps", firmware=self.plan["firmware"] * 2)
        self.reject("overlaps", log={**self.plan["log"], "base": self.plan["framebuffer"]["base"]})

    def test_fixed_and_dynamic_guards(self):
        for location in (ARGS, TREE, BANK + 0x20200000):
            extra = Region("also occupied", "fixed", location, 1)
            with self.subTest(location=location):
                self.reject("overlaps", found=replace(self.found, fixed=[*self.found.fixed, extra]))
        # Two reservations may meet inside a page. What is next to them may not.
        extra = Region("neighbour", "fixed", BANK + 0x300050d0, 1)
        found = replace(self.found, fixed=[*self.found.fixed, extra])
        report, _ = build(found, self.plan)
        self.assertEqual(report["ranges"]["fixed[2]"]["protected_base"], BANK + 0x30004000)
        for base in (BANK + 0x30000000, BANK + 0x30004000):
            self.reject("overlaps", found=found, log={**self.plan["log"], "base": base})
        self.reject("outside known", found=replace(self.found, fixed=[Region("out", "fixed", BANK - PAGE, PAGE)]))
        self.reject("no base", found=replace(self.found, fixed=[Region("unknown", "fixed", None, PAGE)]))
        request = self.found.dynamic[0]
        self.reject("duplicate", found=replace(self.found, dynamic=[request, request]))
        self.reject("duplicate", dynamic=self.plan["dynamic"] * 2)
        binding = self.plan["dynamic"][0]
        for change, reason in (({"request": "other"}, "unknown"), ({"base": BANK + 0x24000000}, "alloc-ranges"),
                               ({"size": PAGE}, "wrong size"), ({"base": binding["base"] + PAGE}, "misaligned"),
                               ({"alignment": PAGE}, "weaker"), ({"alignment": 3 << 20}, "power of two")):
            with self.subTest(change=change):
                self.reject(reason, dynamic=[{**binding, **change}])
        unconstrained = replace(self.found, dynamic=[replace(request, alloc_ranges=())])
        for base, reason in ((BANK + CAPACITY, "outside DRAM"), (BANK - (2 << 20), "outside DRAM"),
                             (BANK + 0x4000000, "overlaps")):
            self.reject(reason, found=unconstrained, dynamic=[{**binding, "base": base}])

    def test_window_limits_and_arithmetic(self):
        for change, reason in (({"base": BANK, "virtual_base": 0xffff000000000000}, "overlaps"),
                               ({"base": BANK + 0x38004000}, "outside"),
                               ({"base": BANK - (32 << 20) + PAGE}, "outside"),
                               ({"base": BANK + 0x4001, "virtual_base": 0xffff000000004001}, "alignment"),
                               ({"base": BANK + 0x4000000}, "alignment"), ({"base": BANK + 0x4001}, "alignment"),
                               ({"size": 255 << 20}, "loaded span"), ({"window_size": 128 << 20}, "window size"),
                               ({"window_size": (256 << 20) + PAGE}, "window size"),
                               ({"window_size": 17 << 30}, "window size"),
                               ({"virtual_base": (1 << 64) - (32 << 20) + PAGE}, "overflows")):
            with self.subTest(change=change):
                self.reject(reason, kernel={**self.plan["kernel"], **change})
        for change, reason in (({"size": 1}, "whole"), ({"base": BANK + CAPACITY}, "outside"),
                               ({"base": BANK - PAGE}, "outside"),
                               ({"base": (1 << 64) - PAGE, "size": 2 * PAGE}, "overflows")):
            self.reject(reason, log={**self.plan["log"], **change})

    def test_exact_limits_are_accepted(self):
        """Every range ends where the next one or its limit starts. One page more is refused."""
        found = replace(self.found, fixed=[])
        request = found.dynamic[0]
        start, length = request.alloc_ranges[0]
        plan = {**self.plan, "log": {**self.plan["log"], "base": BANK},
                "kernel": {**self.plan["kernel"], "base": BANK + CAPACITY - (256 << 20), "size": 254 << 20,
                           "virtual_base": 0xffff000000000000},
                "framebuffer": {**self.plan["framebuffer"], "base": BANK + PAGE, "width": 1024, "height": 1024,
                                "stride": 4096},
                "firmware": [{**self.plan["firmware"][0], "base": BANK + PAGE + 0x400000}],
                "dynamic": [{**self.plan["dynamic"][0], "base": start}]}
        with self.assertRaisesRegex(ValueError, "one block"):
            build(found, plan)
        plan["kernel"]["size"] = 128 << 20
        plan["dynamic"][0]["base"] = start + length - request.size
        report, _ = build(found, {**plan, "sidecars": {"TrustCache": 32}})
        room = report["window_remaining"] - (32 << 20)
        self.assertEqual(report["window"]["base"] + report["window"]["size"], BANK + CAPACITY)
        report, _ = build(found, {**plan, "sidecars": {"TrustCache": 32, "RAMDisk": room}})
        self.assertEqual(report["window_remaining"], 32 << 20)
        with self.assertRaisesRegex(ValueError, "one block"):
            build(found, {**plan, "sidecars": {"TrustCache": 32, "RAMDisk": room + 1}})

    def test_reservations_for_the_screen_and_the_log(self):
        """The phone reserves the memory of its picture and of the console log. Only these two uses may take them."""
        log, screen = BANK + 0x3e000000, self.plan["framebuffer"]
        ramoops = ("ramoops-region", {"compatible": b"ramoops\0", "reg": wide(log, 2 * PAGE)}, [])
        splash = ("splash_region", {"reg": wide(screen["base"], screen["size"])}, [])
        plan = {**self.plan, "dynamic": [], "log": {**self.plan["log"], "base": log, "size": PAGE}}

        def found(*nodes):
            return inventory(blob(*nodes, nodes=[memory(wide(BANK, CAPACITY))]))

        both = found(ramoops, splash)
        report, _ = build(both, plan)
        rows = report["ranges"]
        self.assertEqual((rows["log"]["base"], rows["framebuffer"]["base"]), (log, screen["base"]))
        self.assertEqual({rows[f"fixed[{i}]"]["base"] for i in range(2)}, {log, screen["base"]})
        for reason, inputs, changes in (
                ("overlaps", found(("other", ramoops[1] | {"compatible": b"other\0"}, []), splash), {}),
                ("overlaps", found(ramoops, ("other", splash[1], [])), {}),
                ("overlaps", both, {"log": {**plan["log"], "base": log + PAGE, "size": 2 * PAGE}}),
                ("overlaps", both, {"log": {**plan["log"], "base": screen["base"]}}),
                ("overlaps", both, {"firmware": [{"source": "test", "base": log, "size": PAGE}]}),
                ("overlaps", both, {"firmware": [{"source": "test", "base": screen["base"], "size": PAGE}]})):
            with self.subTest(changes=changes):
                self.reject(reason, found=inputs, **{**plan, **changes})

    def test_framebuffer_limits(self):
        for change in ({"format": "RGB"}, {"stride": 3196}, {"stride": 3329}, {"height": 0}, {"width": True},
                       {"size": PAGE}, {"base": BANK + 1}, {"stride": 4 * 0xffffffff, "height": 0xffffffff}):
            with self.subTest(change=change):
                self.reject("framebuffer|height|width", framebuffer={**self.plan["framebuffer"], **change})

    def test_bad_adt_readback(self):
        tree = node("device-tree", [("one", b"x")], [node("chosen")])
        for damaged in (tree[:-1], tree + b"\0", b"\xff" * 8, node("bad-root"),
                        node("device-tree", [("x", b""), ("x", b"")]),
                        node("device-tree", children=[node("chosen"), node("chosen")])):
            with self.subTest(length=len(damaged)), self.assertRaises(ValueError):
                read_adt(damaged)
        # DarwinBoot and XNU compare the whole 32 bytes of a key and stop at the first zero of a name.
        key = tree.index(b"one\0")
        for at, change, reason in ((key + 31, b"x", "key"), (key, b"\0", "key"), (key + 37, b"x", "padding")):
            with self.subTest(at=at), self.assertRaisesRegex(ValueError, reason):
                read_adt(tree[:at] + change + tree[at + 1:])
        for name in (b"chosen", b"", b"\0", b"cho\0sen\0", b"cho/sen\0"):
            value = struct.pack("<I", len(name)) + name + bytes(-len(name) % 4)
            child = node("chosen").replace(struct.pack("<I", 7) + b"chosen\0\0", value)
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "node name"):
                read_adt(node("device-tree", children=[child]))
        deep = node("leaf")
        for _ in range(65):
            deep = node("branch", children=[deep])
        with self.assertRaisesRegex(ValueError, "nesting"):
            read_adt(node("device-tree", children=[deep]))
        for size in (0, (16 << 20) + 1):
            with self.assertRaisesRegex(ValueError, "ADT size"):
                read_adt(bytes(size))
        _, data = build(self.found, self.plan)
        for field in (b"dram-base", b"TrustCache"):
            damaged = bytearray(data)
            damaged[damaged.index(field) + 36] ^= 1
            with patch("boot_layout.devicetree.generate", return_value=bytes(damaged)):
                self.reject("ADT")
        for name, reason in ((b"cpu0\0", "platform"), (b"main\0", "environment")):
            damaged = data.replace(name, name[:-2] + b"x\0")
            with self.subTest(name=name), patch("boot_layout.devicetree.generate", return_value=damaged):
                self.reject(reason)

    def test_profile_conflicts(self):
        """A profile that asks for another kind of window must not be overruled without a word."""
        context = cli.Context

        def changed(table, key, value):
            def load(args):
                ctx = context(args)
                place = ctx.board
                for name in table.split("."):
                    place = place.setdefault(name, {})
                place[key] = value
                return ctx
            return load

        for table, key, value, reason in (
                ("arch", "page_size", 4096, "page size"), ("device_tree", "source", "other.dts", "device tree"),
                ("payload.adt", "owned_memory_excluded_ranges", 4, "ordinary"),
                ("payload.adt", "owned_memory_outside_ranges", 4, "ordinary"),
                ("payload.adt", "owned_memory_floor", 1, "ordinary"),
                ("payload.adt", "packed_data_ramdisk", True, "ordinary"),
                ("payload.adt", "owned_memory_size", "0x20000000", "another window size"),
                ("adt.chosen.string", "osenvironment", "recoveryos", "another OS environment")):
            with self.subTest(key=key), patch("boot_layout.cli.Context", side_effect=changed(table, key, value)):
                self.reject(reason)
        for table, key, value in (("payload.adt", "owned_memory_size", "0x10000000"),
                                  ("adt.chosen.string", "osenvironment", "main")):
            with self.subTest(key=key), patch("boot_layout.cli.Context", side_effect=changed(table, key, value)):
                build(self.found, self.plan)


if __name__ == "__main__":
    unittest.main()
