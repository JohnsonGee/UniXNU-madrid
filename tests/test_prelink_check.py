# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""The pinned emitter prelinks a made-up kernel. Every fault is put into that image or into its record."""
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
import plistlib
import random
from struct import pack, pack_into, unpack_from
import sys
import tempfile
import unittest
from unittest.mock import patch

import darwinboot_parser
from prelink_fixture import (ALPHA, BETA, GAMMA, KPI, NATIVE, P, SITE, TARGET, header, native_kernel, prelink, segment,
                             thread)
from build import ROOT, SOC, UNIXNU   # prelink_fixture put tools/ on the path
import prelink_check as tool
from unixnu import cli, kernel
from unixnu.util import Error

KERNEL = tool.KERNEL
BUDGET = 64 << 20, "synthetic budget"
VA, SIZE, FILEOFF, FILESIZE = 24, 32, 40, 48   # fields of LC_SEGMENT_64


def setUpModule():
    global IMAGE, RECORD
    with tempfile.TemporaryDirectory() as folder:
        folder = Path(folder)
        done = prelink(folder)
        assert not done.returncode, done.stderr
        IMAGE = (folder / "kernel.macho").read_bytes()
        RECORD = json.loads((folder / "kernel.json").read_text("utf8"))


def seal(data, record=None):
    """A record with the length and digest of a changed image, so that only the fault itself can be refused."""
    return {**(RECORD if record is None else record), "candidate_bytes": len(data),
            "candidate_sha256": sha256(data).hexdigest()}


class Case(unittest.TestCase):
    def setUp(self):
        self.data = bytearray(IMAGE)
        self.record = deepcopy(RECORD)
        self.cache = tool.image_at(IMAGE, 0, tool.MH_FILESET)

    def command(self, segment, owner=None):
        """File offset of a segment command of the collection or of one component."""
        image = self.cache
        if owner:
            at = self.cache.entries[owner][1]
            image = tool.image_at(IMAGE, at, tool.MH_EXECUTE if owner == KERNEL else tool.MH_KEXT_BUNDLE)
        return next(row["command_offset"] for row in image.segments if row["name"] == segment)

    def change(self, command, **fields):
        """Add a number to fields of a segment command."""
        for name, delta in fields.items():
            at = command + dict(va=VA, size=SIZE, fileoff=FILEOFF, filesize=FILESIZE)[name]
            pack_into("<Q", self.data, at, unpack_from("<Q", self.data, at)[0] + delta)

    def check(self, roots=(ALPHA,), budget=BUDGET, **options):
        return tool.check(bytes(self.data), seal(self.data, self.record), roots, budget, **options)

    def refuse(self, message, **options):
        with self.assertRaisesRegex(ValueError, message):
            self.check(**options)

    def rename(self, old, new):
        self.assertEqual(len(old), len(new))
        at = self.data.index(old.encode() + b"\0")
        self.data[at:at + len(old)] = new.encode()

    def info(self, edit):
        """Rewrite the component list of the image."""
        segment, found = tool.prelink_info(self.cache)
        edit(found["_PrelinkInfoDictionary"])
        text = plistlib.dumps(found) + b"\0"
        self.data[segment["fileoff"]:segment["fileoff"] + segment["filesize"]] = text.ljust(segment["filesize"], b"\0")


class Accepted(Case):
    def test_report(self):
        inputs = self.record["inputs"]
        report = self.check(pins=dict(native_sha256=inputs["native_sha256"]))
        self.assertEqual(report["result"], "passed")
        self.assertEqual([row["id"] for row in report["components"]], [KERNEL, ALPHA, GAMMA])
        self.assertEqual(report["codeless_components"], [KPI])
        self.assertEqual(report["virtual_base"], hex(NATIVE))
        # The kernel went behind the code of the components: its first page of code is page 14 of the collection.
        self.assertEqual(report["entry"], hex(NATIVE + 14 * P))
        self.assertEqual((report["sha256"], report["bytes"]), (sha256(IMAGE).hexdigest(), len(IMAGE)))
        self.assertEqual(report["matched_inputs"], ["native_sha256"])
        last = max(report["segments"], key=lambda row: int(row["va"], 16))
        self.assertEqual(report["span"], int(last["va"], 16) + last["size"] - NATIVE)
        self.assertEqual(report["space"]["board_span"], dict(used=report["span"], limit=BUDGET[0], source=BUDGET[1],
                                                             remaining=BUDGET[0] - report["span"]))
        self.assertEqual(report["space"]["loader_span"]["limit"], 254 << 20)
        alpha = report["components"][1]
        self.assertEqual(alpha["segments"][0], dict(name="__TEXT", va=hex(NATIVE + P), size=0x1000, fileoff=P,
                                                    filesize=0x1000))
        self.assertEqual(alpha["va"], hex(NATIVE + P))

    def test_components_share_pages(self):
        for name in (ALPHA, GAMMA):
            self.assertEqual(unpack_from("<Q", IMAGE, self.command("__DATA", name) + SIZE)[0], 0x1000)
        self.check()

    def test_kernel_header_may_end_at_4k(self):
        placed = self.record["statistics"]["segment_layout"]["__TEXT"]
        self.change(self.command("__TEXT", KERNEL), size=-0x3000, filesize=-0x3000)
        placed["size"] = hex(int(placed["size"], 16) - 0x3000)
        self.check()
        self.change(self.command("__TEXT", KERNEL), size=-0x800, filesize=-0x800)
        placed["size"] = hex(int(placed["size"], 16) - 0x800)
        self.refuse(f"{KERNEL} __TEXT: not aligned")


    def test_zero_fill(self):
        self.change(self.command("__DATA", GAMMA), filesize=-0x1000)
        pack_into("<Q", self.data, self.command("__DATA", GAMMA) + FILEOFF, 0)
        self.check()

    def test_only_the_kernel_has_to_be_arm64e(self):
        """DarwinBoot compares the architecture of these two headers."""
        pack_into("<I", self.data, self.cache.entries[GAMMA][1] + 8, 0)
        self.check()
        pack_into("<I", self.data, self.cache.entries[KERNEL][1] + 8, 0)
        self.refuse(f"{KERNEL}: CPU subtype 0x0, expected arm64e")

    def test_kernel_in_the_list(self):
        """Its address is that of the original kernel, which is no longer in the image."""
        self.info(lambda rows: rows.append({"CFBundleIdentifier": KERNEL,
                                            "_PrelinkExecutableLoadAddr": NATIVE + 3 * P - (1 << 64)}))
        self.record["closure"].append(KERNEL)
        self.check()


class Components(Case):
    def test_required(self):
        self.refuse(f"{BETA}: required component missing", roots=(ALPHA, BETA))
        self.refuse(f"{GAMMA}: excluded, but present", roots=(ALPHA, "!" + GAMMA))
        self.record["left_out"] = {}
        self.check(roots=(ALPHA, GAMMA, "!" + BETA))

    def test_left_out(self):
        """The pinned emitter keeps the pointer of alpha into beta, which is not in the image."""
        reviewed, without = [{"site": hex(SITE), "target": hex(TARGET), "evidence": ""}], (ALPHA, "!" + BETA)
        self.assertEqual(self.check()["left_out"], [])   # no root was excluded, and the record says nothing
        self.refuse("does not say which pointers lead to an excluded component", roots=without)
        self.refuse(f"{SITE:#x}: the reviewed pointer to {TARGET:#x} is not in the record", left_out=reviewed)

        self.record["left_out"] = {hex(SITE): hex(TARGET)}
        report = self.check(roots=without, left_out=reviewed)
        self.assertEqual(report["left_out"], [{"site": hex(SITE), "target": hex(TARGET)}])
        unknown = f"{SITE:#x}: points to {TARGET:#x} in a component that was left out, and nobody reviewed that"
        self.refuse(unknown, roots=without)
        self.refuse(unknown)   # also if no root names the component
        self.refuse(unknown, left_out=[{**reviewed[0], "target": hex(TARGET + 4)}])
        self.record["left_out"][hex(SITE + 8)] = hex(TARGET)
        self.refuse(f"{SITE + 8:#x}: points to", roots=without, left_out=reviewed)

        more = [*reviewed, {"site": hex(SITE + 8), "target": hex(TARGET)}]
        self.refuse(f"{SITE + 8:#x}: the image has another pointer than the record", left_out=more)
        self.record["left_out"] = {hex(SITE): hex(TARGET + 4)}
        self.refuse("the image has another pointer", left_out=[{**reviewed[0], "target": hex(TARGET + 4)}])
        for value in ([], {"x": "0"}, {hex(SITE): 1}, {hex(SITE): None}):
            self.record["left_out"] = value
            self.refuse("invalid pointers to components that were left out", left_out=reviewed)
        self.record["left_out"] = {hex(SITE): hex(TARGET)}
        del self.record["collection_slide"]
        self.refuse("invalid pointers to components that were left out", left_out=reviewed)

    def test_unreadable_pointers(self):
        self.record["left_out"] = {hex(SITE): hex(TARGET)}
        at = next(at for command, at, _ in self.cache.commands if command == 0x80000034)
        pack_into("<I", self.data, at + 8, len(IMAGE) - 4)
        self.refuse("collection: unreadable pointers", left_out=[{"site": hex(SITE), "target": hex(TARGET)}])

    def test_missing_kernel(self):
        self.rename(KERNEL, "com.apple.kernal")
        self.refuse(f"{KERNEL}: required component missing")

    def test_missing_entry(self):
        self.rename(GAMMA, BETA)   # the image still lists gamma
        self.refuse(f"{GAMMA}: component has no fileset entry")

    def test_unlisted_entry(self):
        self.record["closure"].remove(GAMMA)
        self.info(lambda rows: (rows.pop(1), rows[0]["OSBundleLibraries"].pop(GAMMA)))
        self.refuse(f"{GAMMA}: fileset entry missing")

    def test_missing_dependency(self):
        self.info(lambda rows: rows.pop(2))
        self.record["closure"].remove(KPI)
        self.refuse(f"{KPI}: component missing, needed by {ALPHA}")

    def test_record_lists_other_components(self):
        self.record["closure"].append(BETA)
        self.refuse(f"{BETA}: component differs")
        self.record["closure"] = [ALPHA, KPI]
        self.refuse(f"{GAMMA}: component differs")
        for closure in (None, [ALPHA, 1]):
            self.record["closure"] = closure
            self.refuse("no component closure")

    def test_repeated(self):
        self.rename(GAMMA, ALPHA)
        self.refuse(f"ambiguous fileset entry {ALPHA}")
        self.setUp()
        self.info(lambda rows: rows.append(rows[1]))
        self.refuse(f"{GAMMA}: listed twice")
        self.setUp()
        self.record["closure"].append(ALPHA)
        self.refuse("repeated component in the closure")

    def test_load_address(self):
        def move(rows):
            rows[1]["_PrelinkExecutableLoadAddr"] += 0x1000
        self.info(move)
        self.refuse(f"{GAMMA}: load address differs")

    def test_unreadable_list(self):
        start = next(row["fileoff"] for row in self.cache.segments if row["name"] == "__PRELINK_INFO")
        for text in (b"", b"<?xml version='1.0'?><plist><dict>", b"<plist><array/></plist>",
                     plistlib.dumps({"_PrelinkInfoDictionary": 1}), plistlib.dumps({"_PrelinkInfoDictionary": [{}]}),
                     plistlib.dumps({"_PrelinkInfoDictionary": ["text"]}),
                     plistlib.dumps({"_PrelinkInfoDictionary": [{"CFBundleIdentifier": 1}]}),
                     plistlib.dumps({"_PrelinkInfoDictionary": [{"CFBundleIdentifier": ""}]})):
            self.data[start:start + P] = text.ljust(P, b"\0")
            with self.subTest(text=text):
                self.refuse("__PRELINK_INFO: ")

    def test_entry_points_elsewhere(self):
        at = self.data.index(GAMMA.encode() + b"\0") - 32
        pack_into("<Q", self.data, at + 8, self.cache.entries[GAMMA][0] + 0x1000)
        self.info(lambda rows: rows[1].update(_PrelinkExecutableLoadAddr=rows[1]["_PrelinkExecutableLoadAddr"] + 0x1000))
        self.refuse(f"{GAMMA}: fileset entry does not point to its header")
        self.setUp()
        pack_into("<Q", self.data, at + 16, self.cache.entries[GAMMA][1] + 4)
        self.refuse(f"{GAMMA}: header is not aligned")

    def test_header_has_to_be_loaded(self):
        command = self.command("__TEXT", GAMMA)
        pack_into("<Q", self.data, command + FILESIZE, 32)
        self.check()
        pack_into("<Q", self.data, command + FILESIZE, 31)
        self.refuse(f"{GAMMA}: fileset entry does not point to its header")


class Ranges(Case):
    def test_overlap(self):
        alpha, gamma = (unpack_from("<Q", IMAGE, self.command("__DATA", name) + VA)[0] for name in (ALPHA, GAMMA))
        command = self.command("__DATA", GAMMA)
        self.change(command, va=alpha - gamma, fileoff=alpha - gamma)
        self.change(command + 72 + 8, va=alpha - gamma)
        self.refuse(f"{ALPHA} __DATA overlaps {GAMMA} __DATA")

    def test_kernel_over_component(self):
        command = self.command("__DATA", KERNEL)
        self.change(command, va=-P, fileoff=-P)
        self.change(command + 72 + 8, va=-P)   # address of its section
        self.refuse(f"{KERNEL} __DATA overlaps {ALPHA} __DATA")

    def test_root_overlap(self):
        self.change(self.command("__TEXT_EXEC"), size=11 * P)
        self.refuse("collection __TEXT_EXEC overlaps collection __DATA")
        self.setUp()
        self.change(self.command("__BOOTDATA"), fileoff=-P)
        self.refuse(r"collection __KLDDATA \(file range\) overlaps collection __BOOTDATA")

    def test_outside(self):
        for segment in ("__DATA", "__LINKEDIT"):
            with self.subTest(segment=segment):
                self.setUp()
                command = self.command(segment, GAMMA)
                count, = unpack_from("<I", self.data, command + 64)
                self.change(command, va=1 << 24)
                if count:
                    self.change(command + 72 + 8, va=1 << 24)   # address of its section
                self.refuse(f"{GAMMA} {segment}: addresses outside the collection")
        self.setUp()
        self.change(self.command("__LINKEDIT", ALPHA), size=1 << 24)
        self.refuse(f"{ALPHA} __LINKEDIT: addresses outside")
        self.setUp()
        self.change(self.command("__DATA", GAMMA), fileoff=8)
        self.refuse(f"{GAMMA} __DATA: file range differs from collection __DATA")
        self.setUp()
        self.change(self.command("__BOOTDATA"), filesize=-P)   # a part of the kernel would be read as zeros
        self.refuse(f"{KERNEL} __BOOTDATA: file range differs")

    def test_after_the_file(self):
        self.change(self.command("__BOOTDATA"), fileoff=P)
        self.refuse("collection __BOOTDATA: file range ends after the image")
        self.setUp()
        self.change(self.command("__BOOTDATA"), filesize=P)
        self.refuse("collection __BOOTDATA: more bytes in the file than in memory")

    def test_section(self):
        for delta in (-8, P):
            with self.subTest(delta=delta):
                self.setUp()
                self.change(self.command("__DATA", ALPHA) + 72 + 8, va=delta)
                self.refuse(f"{ALPHA} __DATA: section __data outside its segment")

    def test_overflow(self):
        for name, owner in (("__BOOTDATA", None), ("__DATA", GAMMA), ("__DATA", KERNEL)):
            for field in (VA, SIZE, FILEOFF, FILESIZE):
                with self.subTest(name=name, owner=owner, field=field):
                    self.setUp()
                    command = self.command(name, owner)
                    pack_into("<Q", self.data, command + field, (1 << 64) - 0x1000)
                    self.refuse(f"{owner or 'collection'} {name}: range overflows")

    def test_alignment(self):
        for fields in (dict(va=0x1000), dict(size=-0x1000, filesize=-0x1000),
                       dict(fileoff=-0x1000)):
            with self.subTest(fields=fields):
                self.setUp()
                self.change(self.command("__BOOTDATA"), **fields)
                self.refuse("collection __BOOTDATA: not aligned to pages of 16 KiB")
        for fields in (dict(va=0x1000, fileoff=0x1000, size=-0x1000, filesize=-0x1000),
                       dict(size=-0x1000, filesize=-0x1000)):
            with self.subTest(kernel=fields):
                self.setUp()
                self.change(self.command("__DATA_CONST", KERNEL), **fields)
                self.refuse(f"{KERNEL} __DATA_CONST: not aligned to pages of 16 KiB")

    def test_below_the_header(self):
        address = unpack_from("<Q", IMAGE, self.command("__BOOTDATA") + VA)[0]
        for owner in (None, KERNEL):
            self.change(self.command("__BOOTDATA", owner), va=NATIVE - P - address)
        self.record["statistics"]["segment_layout"]["__BOOTDATA"]["new"] = hex(NATIVE - P)
        self.refuse("collection __BOOTDATA: at .* below the collection header")

    def test_repeated_segment(self):
        at = self.command("__BOOTDATA") + 8
        self.data[at:at + 16] = b"__KLDDATA".ljust(16, b"\0")
        self.refuse("collection __KLDDATA: repeated segment")


class Record(Case):
    def test_native_only(self):
        """The real staging step of --skip-prelink, also under the name of a finished prelink."""
        with tempfile.TemporaryDirectory() as folder:
            source, output = Path(folder, "native"), Path(folder, "kernel/kernel.macho")
            source.write_bytes(native_kernel())
            with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                kernel.stage_native(source, output)
            data, record = output.read_bytes(), json.loads(output.with_suffix(".json").read_text("utf8"))
        with self.assertRaisesRegex(tool.Refused, "native-only staging"):
            tool.check(data, record, [ALPHA], BUDGET)
        for name in ("mode", "prelink_skipped"):   # either of the two marks is enough
            marked = {**seal(data), name: record[name]}
            with self.assertRaisesRegex(tool.Refused, "native-only staging"):
                tool.check(data, marked, [ALPHA], BUDGET)
        with self.assertRaisesRegex(tool.Refused, "MH_FILESET record"):
            tool.check(data, {k: v for k, v in record.items() if k not in ("mode", "prelink_skipped")}, [ALPHA], BUDGET)
        with self.assertRaisesRegex(tool.Refused, "collection: wrong ARM64 fileset"):
            tool.check(data, seal(data), [ALPHA], BUDGET)

    def test_incomplete_mapping(self):
        """The emitter stops, or with --allow-missing writes an image that only the record gives away."""
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            self.assertNotEqual(prelink(folder, matched=False).returncode, 0)
            self.assertFalse((folder / "kernel.macho").exists())
            stopped = json.loads((folder / "kernel.json").read_text("utf8"))
        self.assertEqual(list(stopped["missing"]), [ALPHA])
        with self.assertRaisesRegex(tool.Refused, "allow-missing"):
            tool.check(IMAGE, seal(IMAGE, stopped), [ALPHA], BUDGET)
        with self.assertRaisesRegex(tool.Refused, f"missing kernel references in {ALPHA}"):
            tool.check(IMAGE, seal(IMAGE, {**stopped, "allow_missing": False}), [ALPHA], BUDGET)

    def test_experiment(self):
        self.record["allow_missing"] = True
        self.refuse("allow-missing")
        self.record = {**RECORD, "stub_symbol": "_unixnu_fileset_unmapped"}
        self.refuse("allow-missing")
        for kind in ("missing", "stubbed"):
            self.record = {**RECORD, kind: {GAMMA: {"0x4000": 1}}}
            self.refuse(f"{kind} kernel references in {GAMMA}")

    def test_every_field_is_needed(self):
        names = ("format", "allow_missing", "stub_symbol", "missing", "stubbed", "mapping_complete", "candidate_written",
                 "page_size", "inputs", "closure", "collection_base", "native_link_address", "statistics")
        for name in names:
            with self.subTest(name=name):
                self.record = {key: value for key, value in RECORD.items() if key != name}
                self.refuse("record: ")
        for name in ("candidate_bytes", "candidate_sha256"):
            with self.subTest(name=name), self.assertRaisesRegex(tool.Refused, name):
                tool.check(IMAGE, {key: value for key, value in RECORD.items() if key != name}, [ALPHA], BUDGET)
        for record in (None, [], "text"):
            with self.assertRaisesRegex(tool.Refused, "JSON object"):
                tool.check(IMAGE, record, [ALPHA], BUDGET)

    def test_wrong_values(self):
        for name, value, message in (
                ("page_size", 4096, "16 KiB"), ("mapping_complete", False, "incomplete"),
                ("candidate_written", False, "incomplete"), ("collection_base", hex(NATIVE + P), "collection base"),
                ("native_link_address", hex(NATIVE + P), "collection base"), ("collection_base", 1, "addresses")):
            with self.subTest(name=name, value=value):
                self.record = {**RECORD, name: value}
                self.refuse(message)

    def test_length_and_digest(self):
        for name, value in (("candidate_bytes", len(IMAGE) - 1), ("candidate_bytes", str(len(IMAGE))),
                            ("candidate_sha256", "0" * 64)):
            with self.subTest(name=name), self.assertRaisesRegex(tool.Refused, f"{name} differs"):
                tool.check(IMAGE, {**RECORD, name: value}, [ALPHA], BUDGET)
        self.data[-1] ^= 1   # one byte of content, which no header describes
        with self.assertRaisesRegex(tool.Refused, "candidate_sha256 differs"):
            tool.check(bytes(self.data), RECORD, [ALPHA], BUDGET)

    def test_inputs(self):
        for name in tool.PINS:
            self.refuse(f"{name} is not the expected input", pins={name: "0" * 64})
            for value in ("short", None):
                self.record["inputs"][name] = value
                self.refuse(f"invalid {name}")
            self.record = deepcopy(RECORD)

    def test_placement(self):
        stats = self.record["statistics"]
        layout = stats["segment_layout"]
        for row, name, message in ((stats, "native_base", KERNEL), (stats, "native_fileoff", KERNEL),
                                   (layout["__KLD"], "new", f"{KERNEL} __KLD"),
                                   (layout["__DATA"], "size", f"{KERNEL} __DATA"),
                                   (layout["__LINKEDIT"], "new", f"{KERNEL} __LINKEDIT")):
            with self.subTest(name=name, message=message):
                before, row[name] = row[name], hex(int(row[name], 16) + P)
                self.refuse(message)
                row[name] = before
        layout["__DATA"]["size"] = "0x1000"   # only __LINKEDIT may grow
        self.refuse(f"{KERNEL} __DATA: address or size differs")
        layout["__DATA"]["size"] = hex(P)
        layout["__LINKEDIT"]["size"] = hex(P << 8)
        self.refuse(f"{KERNEL} __LINKEDIT: address or size differs")
        layout["__LINKEDIT"]["size"] = hex(P)
        row = layout.pop("__BOOTDATA")
        self.refuse(f"{KERNEL} __BOOTDATA: segment differs")
        layout.update(__BOOTDATA=row, __CTF=row)
        self.refuse(f"{KERNEL} __CTF: segment differs")


class Damaged(Case):
    def test_truncated(self):
        for size in (0, 31, 32, 200, P, 2 * P + 31, 2 * P + 200, len(IMAGE) // 2, len(IMAGE) - 1):
            with self.subTest(size=size):
                self.data = bytearray(IMAGE[:size])
                self.refuse("Mach-O header|load command|after the image")

    def test_headers(self):
        alpha = self.cache.entries[ALPHA][1]
        for owner, at in (("collection", 0), (ALPHA, alpha), (KERNEL, self.cache.entries[KERNEL][1])):
            for offset in (0, 4, 12, 16, 20, 36):   # magic, CPU, kind, count, size and the first command
                with self.subTest(owner=owner, offset=offset):
                    self.setUp()
                    pack_into("<I", self.data, at + offset, 0xffffffff)
                    self.refuse(f"{owner}: ")
        self.setUp()
        pack_into("<I", self.data, 8, 0)
        self.refuse("collection: CPU subtype 0x0, expected arm64e")

    def test_entry_point(self):
        at, = (offset for command, offset, _ in self.cache.commands if command == tool.LC_UNIXTHREAD)
        entry, = unpack_from("<Q", self.data, at + 272)
        for value, message in ((entry + 4, "starts at another address"), (entry + 2, "not aligned"),
                               (NATIVE, "outside executable"), (0, "outside executable"),
                               (NATIVE + 16 * P, "outside executable")):   # the first byte after the code
            with self.subTest(value=value):
                pack_into("<Q", self.data, at + 272, value)
                self.refuse(f"collection: .*{message}")
        pack_into("<I", self.data, at + 8, 7)   # another kind of thread state
        self.refuse(r"collection: LC_UNIXTHREAD has length, flavor and count \(288, 7, 68\), expected \(288, 6,")
        pack_into("<I", self.data, at, 0x1b)
        self.refuse("collection: no single entry point")
        other, = (offset for command, offset, _ in self.cache.commands if command == 0x80000034)
        pack_into("<I", self.data, other, tool.LC_UNIXTHREAD)
        pack_into("<2I", self.data, other + 8, 6, 68)   # the right kind, but too short for a thread state
        self.refuse(r"collection: LC_UNIXTHREAD .* \(16, 6, 68\)")
        # Nothing follows this one in the file.
        short = header(tool.MH_EXECUTE, [segment("__TEXT", 0, 0, P), pack("<2I", tool.LC_UNIXTHREAD, 8)])
        with self.assertRaisesRegex(tool.Refused, r"count \(8,\), expected"):
            tool.entry_point(tool.image_at(short, 0, tool.MH_EXECUTE), [], KERNEL)


class Loader(Case):
    """The pinned DarwinBoot.c reads each damaged image too, so the test does not depend on how we understand it."""
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(folder.cleanup)
        cls.loader = staticmethod(darwinboot_parser.parser(Path(folder.name)))

    def setUp(self):
        super().setUp()
        self.kernel = self.cache.entries[KERNEL][1]

    def word(self, at, value):
        pack_into("<I", self.data, at, value)

    def quad(self, at, value):
        pack_into("<Q", self.data, at, value)

    def thread(self, at):
        kind = tool.MH_EXECUTE if at else tool.MH_FILESET
        return next(row for command, row, _ in tool.image_at(IMAGE, at, kind).commands if command == tool.LC_UNIXTHREAD)

    def entry(self, name):
        return self.data.index(name.encode() + b"\0") - 32

    def count(self, at, more):
        self.word(at + 16, unpack_from("<I", self.data, at + 16)[0] + more)

    def insert(self, at, command):
        """Add a load command to a header."""
        end = at + 32 + unpack_from("<I", self.data, at + 20)[0]
        self.assertFalse(any(self.data[end:end + len(command)]))
        self.data[end:end + len(command)] = command
        self.word(at + 20, end + len(command) - at - 32)
        self.count(at, 1)

    def cut(self, command, length):
        """Shorten a load command. An unknown one takes the rest."""
        before, = unpack_from("<I", self.data, command + 4)
        self.word(command + 4, length)
        pack_into("<2I", self.data, command + length, 0x7f000000, before - length)

    def many(self, at):
        """Fill a header up to the last segment that the loader takes."""
        used = sum(row["size"] > 0 for row in tool.image_at(IMAGE, at, 2 if at else 12).segments)
        for number in range(64 - used):
            self.insert(at, segment(f"__S{number}", NATIVE, (37 + number) * P, P, stored=0))

    def shift(self, delta):
        """Move the addresses of the collection."""
        for at in (0, *(at for _, at in self.cache.entries.values())):
            count, place = unpack_from("<I", IMAGE, at + 16)[0], at + 32
            for _ in range(count):
                command, length = unpack_from("<2I", IMAGE, place)
                fields = {0x19: [VA, *range(72 + 32, length, 80)], tool.LC_UNIXTHREAD: [272],
                          tool.LC_FILESET_ENTRY: [8]}.get(command, ())
                for field in fields:
                    self.quad(place + field, unpack_from("<Q", IMAGE, place + field)[0] + delta)
                place += length

    def header_faults(self, at, owner):
        """Messages and faults of ParseKernelHeader, which reads the header of the collection and that of the kernel."""
        last, state = self.command("__BOOTDATA", owner), self.thread(at)   # the segment with the highest address
        start, = unpack_from("<Q", IMAGE, state + 272)
        segments = [row["command_offset"] for row in tool.image_at(IMAGE, at, 2 if at else 12).segments]
        size = len(IMAGE)
        beyond = "addresses outside the collection" if owner else "loader_span of"
        yield "wrong ARM64 .*magic 0x0,", lambda: self.word(at, 0)
        yield "wrong ARM64 .*CPU 0xc,", lambda: self.word(at + 4, 12)
        yield "wrong ARM64 .*type 11, expected", lambda: self.word(at + 12, 11)
        yield "load command count or size: ", lambda: self.word(at + 20, 1 << 30)
        yield "truncated load command: 0 bytes left", lambda: self.count(at, 1)
        yield "load command size: 0,", lambda: self.word(last + 4, 0)
        yield "load command size: 76,", lambda: self.word(last + 4, 76)
        yield "load command size: 65536,", lambda: self.word(last + 4, 1 << 16)
        yield "section count: 0 sections in a command of 64", lambda: (self.cut(last, 64), self.count(at, 1))
        yield "section count: 9 sections in a command of 72", lambda: self.word(last + 64, 9)
        yield "a segment after 64 others", lambda: (self.many(at), self.insert(at, segment("__S", 0, 0, 0)))
        yield beyond, lambda: self.quad(last + SIZE, 257 << 20)
        yield "__BOOTDATA: range overflows", lambda: self.quad(last + VA, (1 << 64) - 0x1000)
        yield "__BOOTDATA: more bytes in the file", lambda: self.change(last, filesize=P)
        yield "__BOOTDATA: file range ends after", lambda: self.quad(last + FILEOFF, size + P)
        yield "__BOOTDATA: file range ends after", lambda: self.quad(last + FILEOFF, size - 0x1000)
        yield "2 LC_UNIXTHREAD", lambda: self.insert(at, thread(start))
        yield r"count \(280, 6, 68\)", lambda: (self.cut(state, 280), self.count(at, 1))
        yield r"count \(288, 7, 68\)", lambda: self.word(state + 8, 7)
        yield r"count \(288, 6, 66\)", lambda: self.word(state + 12, 66)
        yield "bytes after the last one", lambda: self.count(at, -1)
        yield "0 LC_UNIXTHREAD", lambda: self.word(state, 0x1b)
        yield ("__TEXT: section __const outside its segment" if owner else "missing segments",   # all of them are empty
               lambda: [self.quad(row + field, 0) for row in segments for field in (SIZE, FILESIZE)])
        # Components share __LINKEDIT, but inside the kernel nothing else may lie there.
        link = self.command("__LINKEDIT", owner)
        yield (("__LINKINFO overlaps .*__LINKEDIT", lambda: self.change(link, va=-P, fileoff=-P)) if owner else
               ("__KLDDATA overlaps .*__BOOTDATA", lambda: self.change(last, va=-P)))
        yield "entry point .* outside executable code", lambda: self.quad(state + 272, NATIVE)
        yield "entry point .* not aligned to 4 bytes", lambda: self.quad(state + 272, start + 2)
        yield ("does not point to its header" if owner else "__TEXT: not aligned",
               lambda: self.change(segments[0], va=0x800, size=-0x800, filesize=-0x800))
        top = (1 << 64) - (256 << 20) - P - (2 * P if owner else 0) - NATIVE   # the highest place for this header
        yield f"{owner or 'collection'}: starts at 0xfffffffff0000000,", lambda: self.shift(top + P)
        yield beyond, lambda: self.quad(last + SIZE, 255 << 20)

    def other_faults(self):
        """Messages and faults of ParseKernel."""
        size, entry, last = len(IMAGE), self.entry(GAMMA), self.command("__BOOTDATA", KERNEL)
        state = self.thread(self.kernel)
        yield "missing Mach-O header", lambda: self.data.__delitem__(slice(31, None))
        yield "collection: CPU subtype 0x3, expected arm64e", lambda: self.word(8, 3)
        yield "no text at 32 in an entry of 32 bytes", lambda: (self.cut(entry, 32), self.count(0, 1))
        yield "no text at 24 in an entry of 56 bytes", lambda: self.word(entry + 24, 24)
        yield "no text at 56 in an entry of 56 bytes", lambda: self.word(entry + 24, 56)
        yield "no text at 32 in an entry of 56 bytes", lambda: pack_into("24s", self.data, entry + 32, b"A" * 24)
        yield f"{GAMMA}: missing Mach-O header", lambda: self.quad(entry + 16, 1 << 40)
        yield f"{GAMMA}: missing Mach-O header", lambda: self.quad(entry + 16, size - 16)
        yield f"{GAMMA}: header is not aligned", lambda: self.quad(entry + 16, self.cache.entries[GAMMA][1] + 4)
        yield (f"{GAMMA}: fileset entry does not point to its header",
               lambda: self.quad(entry + 8, self.cache.entries[GAMMA][0] + 0x1000))
        # The root segment has the address of this header, but would be loaded without it.
        yield (f"{KERNEL} __TEXT: file range differs from collection __PRELINK_TEXT",
               lambda: self.quad(self.command("__PRELINK_TEXT") + FILESIZE, P + 31))
        yield f"ambiguous fileset entry {KERNEL}", lambda: pack_into("24s", self.data, entry + 32, KERNEL.encode())
        yield (f"{KERNEL}: CPU subtype 0x80000002, but 0xc0000002 in the collection",
               lambda: self.word(self.kernel + 8, 0x80000002))
        yield f"{KERNEL}: header flags 0x200001 without 0x80000000", lambda: self.word(self.kernel + 24, 0x200001)
        yield (f"another address than {KERNEL}",
               lambda: self.quad(state + 272, unpack_from("<Q", IMAGE, state + 272)[0] + 4))
        yield (f"{KERNEL}: entry point .* outside executable code",   # it would be filled with zeros
               lambda: self.quad(self.command("__TEXT_EXEC", KERNEL) + FILESIZE, 0))
        yield (f"{KERNEL}: starts at 0xfffffffff0000000,",   # an empty segment does not count
               lambda: (self.shift((1 << 64) - (256 << 20) - 2 * P - NATIVE),
                        self.quad(self.command("__LAST", KERNEL) + VA, 0)))
        yield f"{KERNEL} __BOOTDATA: protection 0x7, but 0x3 in collection", lambda: self.word(last + 60, 7)
        for fields in (dict(va=P), dict(va=-37 * P), dict(size=P)):
            yield f"{KERNEL} __BOOTDATA: addresses outside", lambda: self.change(last, **fields)
        yield f"{KERNEL} __BOOTDATA: file range differs", lambda: self.change(last, fileoff=-8)
        yield (f"{KERNEL} __BOOTDATA: file range differs",
               lambda: self.change(self.command("__BOOTDATA"), filesize=-8))
        yield f"{KERNEL}: required component missing", lambda: self.rename(KERNEL, "com.apple.kernal")

    def test_source(self):
        found, limits = darwinboot_parser.shape()
        self.assertEqual(found, {
            "ParseKernelHeader": dict(refusals=32, proofs=[3], returns=10, operators=28),
            "ParseKernel": dict(refusals=15, proofs=[4, 5], returns=9, operators=20)},
            "DarwinBoot.c refuses a kernel on other conditions than before. Compare both functions with "
            "tools/prelink_check.py again, then the faults below, then change these numbers.")
        self.assertEqual(limits, dict(WINDOW_SIZE="SIZE_256MB", KERNEL_LIMIT="SIZE_256MB", MAX_SEGMENTS="64"))
        self.assertEqual((tool.WINDOW, tool.FILE_LIMIT, tool.SEGMENT_LIMIT), (256 << 20, 256 << 20, 64))

    def test_conditions(self):
        """Each condition of DarwinBoot.c refuses at least one of these images, and so do we."""
        self.assertEqual(self.loader(self.data), (True, set()))
        seen = set()
        for name, faults in (("collection", lambda: self.header_faults(0, None)),
                             (KERNEL, lambda: self.header_faults(self.kernel, KERNEL)), ("", self.other_faults)):
            for message, fault in faults():
                with self.subTest(name=name, message=message):
                    self.data = bytearray(IMAGE)
                    fault()
                    accepted, conditions = self.loader(self.data)
                    self.assertFalse(accepted)
                    seen |= conditions
                    self.refuse(message if not name or ":" in message else f"{name}.*{message}")
        # Up to 62, even numbers are for the collection and odd ones for the kernel. The collection is at offset 0, and
        # ParseKernel looks at the place, type and subtype of the kernel before it calls ParseKernelHeader.
        self.assertEqual(set(range(2 * 32 + 15)) - seen, {0, 1, 3, 9, 11})

    def test_limits(self):
        """The last value that the loader accepts is accepted here too."""
        last = self.command("__BOOTDATA", KERNEL)
        for name, change in (
                ("span", lambda: self.quad(self.command("__BOOTDATA") + SIZE, (254 << 20) - 36 * P)),
                ("segments", lambda: self.many(0)), ("fewer permissions", lambda: self.word(last + 60, 2)),
                ("zero fill", lambda: [self.quad(last + at, 0) for at in (FILEOFF, FILESIZE)])):
            with self.subTest(name=name):
                self.setUp()
                change()
                self.assertEqual(self.loader(self.data), (True, set()))
                self.check(budget=(1 << 40, "larger than the loader"))
        self.setUp()
        self.shift((1 << 64) - (256 << 20) - P - 2 * P - NATIVE)
        self.assertEqual(self.loader(self.data), (True, set()))
        tool.check_segments(tool.image_at(bytes(self.data), 0, tool.MH_FILESET))   # the record has other addresses

    def test_random_damage(self):
        """Damage to the headers is refused, or the loader accepts it too. It never ends in another exception."""
        rolls = random.Random(4)
        headers = [0, *(at for _, at in self.cache.entries.values())]
        refused = 0
        for _ in range(1000):
            self.data = bytearray(IMAGE)
            for _ in range(rolls.randint(1, 3)):
                self.data[rolls.choice(headers) + rolls.randrange(1200)] = rolls.randrange(256)
            try:
                self.check()
            except ValueError as error:
                self.assertNotIsInstance(error, UnicodeError)
                refused += 1
            else:
                self.assertEqual(self.loader(self.data), (True, set()))
        self.assertGreater(refused, 400)


class Space(Case):
    def test_no_verdict_without_limit(self):
        report = self.check(budget=None)
        self.assertEqual(report["result"], "no-verdict")
        self.assertNotIn("board_span", report["space"])

    def test_board_limit(self):
        span = self.check()["span"]
        self.assertEqual(self.check(budget=(span, "exact"))["space"]["board_span"]["remaining"], 0)
        self.refuse(r"__BOOTDATA: board_span of \d+ bytes exceeds \d+ \(too small\)", budget=(span - 1, "too small"))

    def test_loader_limits(self):
        # Zero fill at the end costs no file space, but the loader has to reserve it.
        self.change(self.command("__BOOTDATA"), size=254 << 20)
        self.refuse("__BOOTDATA: loader_span", budget=(1 << 40, "larger than the loader"))
        self.setUp()
        with patch.object(tool, "FILE_LIMIT", len(IMAGE) - 1):
            self.refuse("file of")
        with patch.object(tool, "FILE_LIMIT", len(IMAGE)):
            self.check()


class CommandLine(Case):
    def setUp(self):
        super().setUp()
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.image = self.folder / "kernel.macho"
        self.image.write_bytes(IMAGE)
        self.image.with_suffix(".json").write_text(json.dumps(RECORD), "utf8")

    def run_tool(self, *options):
        """Exit status, standard output and the diagnostics."""
        with patch.object(sys, "argv", ["tool", *map(str, options)]), redirect_stdout(StringIO()) as out, \
                redirect_stderr(StringIO()) as log:
            try:
                status, text = tool.main(), ""
            except SystemExit as stop:
                status, text = (stop.code, "") if type(stop.code) is int else (1, stop.code)
        return status, out.getvalue(), log.getvalue() + text

    def test_status(self):
        status, out, log = self.run_tool(self.image, "--root", ALPHA, "--max-span", "0x4000000", "synthetic")
        self.assertEqual((status, json.loads(out)["result"]), (0, "passed"))
        self.assertIn("3 components with code", log)
        for name in ("output", "kernelcache", "native", "map"):   # folders of the build machine
            self.assertNotIn(RECORD[name], out + log)
        status, out, log = self.run_tool(self.image, "--root", ALPHA)
        self.assertEqual((status, json.loads(out)["result"]), (3, "no-verdict"))
        self.assertIn("--max-span", log)
        self.assertEqual(self.run_tool(self.image, "--root", BETA),
                         (1, "", f"K4: {BETA}: required component missing"))
        digest = ("--kernelcache-sha256", "0" * 64)
        self.assertEqual(self.run_tool(self.image, "--root", ALPHA, *digest)[0], 1)

    def test_arguments(self):
        for options in ((), ("--root", ALPHA, "--max-span", "many", "x"), ("--root", ALPHA, "--max-span", "0", "x"),
                        ("--root", ALPHA, "--max-span", "1", " "), ("--root", ALPHA, "--max-span", "1")):
            with self.subTest(options=options):
                status, out, _ = self.run_tool(self.image, *options)
                self.assertEqual((status, out), (2, ""))

    def test_files(self):
        other = self.folder / "other.json"
        for text in ("", "{", "\udcff", "[" * 100000):
            other.write_bytes(text.encode("utf8", "surrogateescape"))
            status, _, log = self.run_tool(self.image, "--root", ALPHA, "--record", other)
            self.assertEqual((status, log), (1, "K4: cannot read the image, its JSON record or the reviewed pairs"))
        self.assertEqual(self.run_tool(self.folder / "absent", "--root", ALPHA)[0], 1)
        other.write_text("{}", "utf8")
        self.assertEqual(self.run_tool(self.image, "--root", ALPHA, "--pairs", other)[0], 1)
        pairs = ROOT / "scripts/prelink_pairs.json"
        status, _, log = self.run_tool(self.image, "--root", ALPHA, "--pairs", pairs)
        self.assertEqual(status, 1)   # its pointers are not in this image
        self.assertIn(json.loads(pairs.read_text("utf8"))["left_out"][0]["site"], log)


class Board(unittest.TestCase):
    """What UniXNU does with [kernel.prelink] of board.toml. Nothing is built or prelinked here."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.cache = self.folder / "cache"
        self.cache.write_bytes(b"not the kernelcache")

    def context(self, *options):
        args = ["-D", str(ROOT), "--out", str(self.folder / "out"), "--local-module", f"soc:sm8975={SOC}"]
        cli.cmd_defconfig(cli.Context(cli.parser().parse_args(["defconfig", "madrid_defconfig", *args])))
        ctx = cli.Context(cli.parser().parse_args(["build", "prelink", *options, *args]))
        native = ctx.tree / ctx.board["kernel"]["prelink"]["kernel"]
        native.parent.mkdir(parents=True)
        native.write_bytes(native_kernel())
        return ctx, native

    def test_command(self):
        ctx, native = self.context("--kernelcache", str(self.cache))
        with patch.object(kernel, "run") as run:
            with self.assertRaisesRegex(Error, "does not match the kernelcache"):
                kernel.prelink(ctx)
            run.assert_not_called()
            pin = ctx.board["kernel"]["prelink"]["kernelcache_sha256"]
            with patch.object(kernel, "sha256_file", return_value=pin), self.assertRaisesRegex(Error, "candidate"):
                kernel.prelink(ctx)
        command = [str(part) for part in run.call_args.args[0]]
        self.assertEqual(command[1:-2], [
            str(ctx.tree / "scripts/prelink_pairs.py"), "--kernel", str(native), "--prelinked", str(self.cache),
            "--slide=0", "--root", "com.apple.iokit.IOHIDFamily", "--root", "com.apple.iokit.IOStorageFamily",
            "--root", "com.apple.filesystems.apfs",
            "--root", "com.apple.AppleFSCompression.AppleFSCompressionTypeZlib",
            "--root", "com.apple.driver.AppleMobileFileIntegrity", "--root", "com.apple.security.sandbox",
            "--root", "com.apple.iokit.IOSurface", "--root", "com.apple.iokit.IOMobileGraphicsFamily",
            "--root", "!com.apple.driver.ApplePMGR", "--root", "!com.apple.driver.AppleARMWatchdogTimer",
            "--root", "!com.apple.iokit.IOAVFamily", "--root", "!com.apple.driver.AppleM2ScalerCSCDriver",
            "--fileset-reference", "build/xnu/fileset-reference/mach.release.bcm2837.unstripped.noctf",
            "--page-size", str(tool.PAGE)])
        # The reviewed pairs of the pinned kit are for the same collection.
        pairs = json.loads((UNIXNU / "kits/XnuPrelink/fixtures/fileset-24A446-v57ap-symbols.json").read_text("utf8"))
        self.assertIn(pin, pairs["inputs"].values())

    def test_native_only(self):
        ctx, native = self.context("--skip-prelink", "--kernelcache", str(self.cache))
        with patch.object(kernel, "run") as run:
            output = kernel.prelink(ctx)
        run.assert_not_called()
        self.assertEqual(output.read_bytes(), native.read_bytes())
        self.assertEqual(json.loads(output.with_suffix(".json").read_text("utf8"))["mode"], "native-only")


if __name__ == "__main__":
    unittest.main()
