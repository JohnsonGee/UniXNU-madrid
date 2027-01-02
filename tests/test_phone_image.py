# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Images for the phone from a made-up firmware, kernel and layout: what is in them, and when none is made."""
import contextlib
from copy import deepcopy
import gzip
from hashlib import sha256
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import time
import tomllib
import unittest
from unittest.mock import patch
import zlib

from sequence import not_in_path
import boot_fixture
import phone_board as phone
import phone_image
from boot_image import board_name, check, parse, unpack
from boot_layout import encode_adt, read_adt
from build import ROOT
from qemu import volume

MISSING = not_in_path("dtc", "mformat", "mcopy")
SPAN, VIRTUAL = 0x1234567, 0xfffffff007004000
RECORD = 64   # where it starts in the firmware


def made_up_firmware(size=0x10000):
    """The header, an empty record and a volume, like MADRID_PHONE.fd."""
    head = struct.pack("<2I3Q24x4s4x", 0x10000001, 0x14001fff, 0x80000, size, 10, b"ARM\x64")
    record = phone_image.RECORD.pack(b"MDRPHONE", 3, size, *[0] * 11)
    return (head + record).ljust(0x8000, b"\0") + boot_fixture.volume(size - 0x8000)


@unittest.skipIf(MISSING, f"missing: {', '.join(MISSING)}")
class PhoneImage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.layout, cls.tree = phone.layout(SPAN, VIRTUAL)

    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.kernel = b"\xcf\xfa\xed\xfe" + bytes(range(256)) * 400
        self.report = {"result": "passed", "sha256": sha256(self.kernel).hexdigest(), "span": SPAN,
                       "virtual_base": hex(VIRTUAL), "components": [{"id": "com.apple.kernel"}]}
        self.firmware = made_up_firmware()
        self.facts = tomllib.loads(phone_image.FACTS.read_text("utf8"))

    def build(self, layout=None, tree=None, **options):
        tree = self.tree if tree is None else tree
        layout = self.layout if layout is None else layout
        (self.folder / "layout.json").write_text(json.dumps(layout), "utf8")
        (self.folder / "kernel.macho.adt").write_bytes(tree)
        given = {"kernel": self.kernel, "prelinked": self.report, "firmware": self.firmware, "facts": self.facts,
                 "synthetic": True, **options}
        return phone_image.build(self.folder, **given)

    def test_volume(self):
        """It may not depend on the file system, the time or what is in the memory of mformat."""
        files = {"EFI/b": b"1", "EFI/UniXNU/c": b"2" * 5000, "EFI/UniXNU/a": b"3", "EFI/a": b""}
        made = []
        for turn, names in enumerate((list(files), list(files)[::-1])):
            folder = self.folder / f"files{turn}"
            for name in names:
                (folder / name).parent.mkdir(parents=True, exist_ok=True)
                (folder / name).write_bytes(files[name])
            made.append(volume(folder, self.folder / f"volume{turn}").read_bytes())
            self.assertEqual(phone_image.unpack_payload(made[-1]), files)
            self.assertEqual((len(made[-1]), any(made[-1][-512:])), (8 << 20, False))
            time.sleep(2.1 * (1 - turn))   # FAT counts in steps of two seconds.
        self.assertEqual(*made)
        with self.assertRaises(FileNotFoundError):
            volume(self.folder / "missing", self.folder / "none")

    def refuse(self, reason, **options):
        with self.subTest(reason), self.assertRaisesRegex(ValueError, reason):
            self.build(**options)

    def changed(self, *path, value):
        """The layout with one other value."""
        layout = deepcopy(self.layout)
        place = layout
        for key in path[:-1]:
            place = place[key]
        place[path[-1]] = value
        return layout

    def test_contents(self):
        """Everything again, this time from the description of the formats and without the code of the tool."""
        image, report = self.build()
        again = self.build()[0]
        if image != again:
            one, other = (unpack(parse(made).parts["kernel"].data)[1] for made in (image, again))
            self.fail("the same inputs gave another image, which differs at "
                      f"{[hex(at) for at, pair in enumerate(zip(one, other)) if len(set(pair)) > 1][:20]}")
        self.assertEqual(image[:8], b"ANDROID!")
        size, ramdisk, system, header = struct.unpack_from("<4I", image, 8)
        self.assertEqual((ramdisk, system, header, struct.unpack_from("<I", image, 40)[0]), (0, 0, 1584, 4))
        self.assertEqual(image[44:1584].rstrip(b"\0"), b"synthetic=1")
        self.assertEqual(len(image), 4096 + -(-size // 4096) * 4096)
        stream = zlib.decompressobj(31)
        data = stream.decompress(image[4096:4096 + size])
        self.assertEqual(stream.unused_data[:4], b"\xd0\x0d\xfe\xed")
        load, total = struct.unpack_from("<2Q", data, 8)
        self.assertEqual((load, total, data[56:60]), (0x80000, len(data), b"ARM\x64"))
        (magic, version, firmware, offset, length, crc, *screen, base, bank, seconds, zero,
         handed) = struct.unpack_from("<8s2I2Q4I2Q2IQ", data, 64)
        self.assertEqual((magic, version, firmware, offset), (b"MDRPHONE", 3, len(self.firmware), len(self.firmware)))
        self.assertEqual((seconds, zero, report["seconds"], report["probe"]), (120, 0, 120, False))
        self.assertEqual((length, crc), (len(data) - firmware, zlib.crc32(data[firmware:])))
        self.assertEqual((*screen, base, bank, handed), (1208, 2624, 4832, 0x100000000, 0x40000000, 0))
        self.assertEqual(data[144:firmware], self.firmware[144:])
        (self.folder / "disk").write_bytes(data[firmware:])

        def file(name):
            return subprocess.run(["mtype", "-i", self.folder / "disk", f"::/EFI/UniXNU/{name}"], check=True,
                                  capture_output=True).stdout

        self.assertEqual(file("Payloads/kernel.macho"), self.kernel)
        self.assertEqual(file("Payloads/kernel.macho.adt"), self.tree)
        self.assertIn("AAPL,phandle", read_adt(file("Payloads/kernel.macho.adt"))["/arm-io/intc"])
        config = tomllib.loads(file("unixnu.toml").decode())
        self.assertEqual(config["boot"]["default"], config["entry"][0]["id"])
        self.assertEqual((config["entry"][0]["path"], config["entry"][0]["args"]),
                         ("Payloads/kernel.macho", phone_image.ARGUMENTS))
        # The report says the same, with the limits.
        self.assertEqual((report["bytes"], report["limit"], report["header_version"]), (len(image), 0x6000000, 4))
        self.assertEqual(report["sha256"], sha256(image).hexdigest())
        self.assertEqual(report["parts"]["kernel"]["offset"], 4096)
        self.assertEqual(report["payload"]["EFI/UniXNU/Payloads/kernel.macho"],
                         {"bytes": len(self.kernel), "sha256": sha256(self.kernel).hexdigest()})
        self.assertEqual(report["memory"]["image"], {"base": phone.LOAD, "size": len(data)})
        self.assertEqual(report["memory"]["firmware_memory"],
                         {"base": -(-(phone.LOAD + len(data)) // (2 << 20)) * (2 << 20), "size": 64 << 20})
        self.assertEqual((report["kind"], report["dram"]["base"]), ("synthetic", base))

    def test_kind(self):
        """An image from readings has an empty command line like that of Xiaomi, a made-up one says so."""
        layout = self.changed("kind", value="handoff")
        image, report = self.build(layout, synthetic=False)
        self.assertEqual(check(image, board_name())["cmdline"], "")
        self.assertEqual(report["kind"], "handoff")
        self.refuse("disagree", layout=layout)
        self.refuse("disagree", synthetic=False)

    def test_layout_of_another_kernel_or_phone(self):
        self.refuse("another kernel", layout=self.changed("ranges", "kernel", "size", value=SPAN + 1))
        self.refuse("another kernel", layout=self.changed("kernel_virtual", value=VIRTUAL + 0x4000))
        for key, value in (("base", 0xf8000000), ("size", 0x1000000), ("width", 1200), ("height", 2600),
                           ("stride", 4864)):
            self.refuse(f"screen.{key}", layout=self.changed("framebuffer", key, value=value))
        self.refuse("log.base", layout=self.changed("ranges", "log", "base", value=0x82e64000))
        self.refuse("more files", layout=self.changed("ranges", "RAMDisk", value={"base": 1, "size": 1}))
        self.refuse("does not belong", tree=self.tree[:-1])
        self.refuse("does not belong", layout=self.changed("adt_sha256", value="0" * 64))

    def test_tree_of_the_payload_step(self):
        """UniXNU makes a file of the same name without AAPL,phandle. XNU would read a null pointer."""
        nodes = read_adt(self.tree)
        for row in nodes.values():
            row.pop("AAPL,phandle", None)
        tree = encode_adt(nodes)
        self.refuse("lacks AAPL,phandle", tree=tree,
                    layout=self.changed("adt_sha256", value=sha256(tree).hexdigest()))

    def test_log_of_the_kernel(self):
        """XNU has to write to the place that Android reads after a restart."""
        for value in (None, struct.pack("<2Q", phone.LOG + 0x4000, phone.LOG_BYTES)):
            nodes = read_adt(self.tree)
            nodes["/chosen"].pop("ram-log")
            if value:
                nodes["/chosen"]["ram-log"] = value
            tree = encode_adt(nodes)
            self.refuse("where its log goes", tree=tree,
                        layout=self.changed("adt_sha256", value=sha256(tree).hexdigest()))

    def test_record_of_android(self):
        """XNU, the firmware and Android have to mean the same place. Without it in the plan XNU does not look."""
        layout, tree = phone.layout(SPAN, VIRTUAL, record=True)
        image, report = self.build(layout, tree)
        data = unpack(parse(image).parts["kernel"].data)[1]
        self.assertEqual(struct.unpack_from("<Q", data, 136), (phone.RECORD,))
        self.assertEqual(report["memory"]["record"], {"base": phone.RECORD, "size": phone.RECORD_BYTES})
        place = struct.pack("<2Q", phone.RECORD, phone.RECORD_BYTES)
        self.assertEqual(read_adt(tree)["/chosen"]["mdr-record"], place)
        other = struct.pack("<2Q", phone.RECORD - 0x4000, phone.RECORD_BYTES)
        for rows, start, value in ((layout, tree, None), (layout, tree, other), (self.layout, self.tree, place)):
            nodes = read_adt(start)
            nodes["/chosen"].pop("mdr-record", None)
            if value:
                nodes["/chosen"]["mdr-record"] = value
            changed = encode_adt(nodes)
            self.refuse("another place for the record", tree=changed,
                        layout={**rows, "adt_sha256": sha256(changed).hexdigest()})

    def test_kernel_without_a_good_report(self):
        self.refuse("no result", prelinked={**self.report, "result": "failed"})
        self.refuse("no result", prelinked=[])
        self.refuse("another kernel", kernel=self.kernel + b"\0")
        self.refuse("lacks span", prelinked={key: self.report[key] for key in ("result", "sha256", "virtual_base")})

    def test_wrong_firmware(self):
        for reason, firmware in (
                ("not the firmware", b""), ("not the firmware", b"\0" * 0x10000),
                ("not the firmware", self.firmware[:64] + bytes(80) + self.firmware[144:]),   # the one for QEMU
                ("not the firmware", self.firmware[:72] + b"\2" + self.firmware[73:]),         # an older one
                ("not the firmware", self.firmware[:132] + b"\1" + self.firmware[133:]),
                ("cut off", self.firmware[:-1]), ("something behind", self.firmware + b"\0"),
                ("payload already", self.firmware[:80] + b"\1" + self.firmware[81:]),
                ("volume", self.firmware[:0x8000 + 40] + b"x" + self.firmware[0x8000 + 41:])):
            self.refuse(reason, firmware=firmware)

    def test_limits_of_the_boot_loader(self):
        """One byte or page less than needed is refused."""
        image, report = self.build()
        size = report["memory"]["image"]["size"]
        self.build(facts={**self.facts, "partition": len(image)})
        self.refuse("the partition has", facts={**self.facts, "partition": len(image) - 1})
        # The ramdisk of vendor_boot begins right behind the image, then one page earlier.
        end = self.facts["buffer_size"] - self.facts["text_offset"] - self.facts["device_tree"]
        room = end - -(-size // 4096) * 4096
        self.build(facts={**self.facts, "ramdisk": room})
        self.refuse("room for", facts={**self.facts, "ramdisk": room + 1})
        own = report["memory"]["firmware_memory"]
        tight = own["base"] + own["size"] + self.facts["device_tree"] - self.facts["buffer"]
        self.build(facts={**self.facts, "buffer_size": tight, "ramdisk": 1})
        self.refuse("no room for the memory of the firmware",
                    facts={**self.facts, "buffer_size": tight - 1, "ramdisk": 1})
        rows = {"base": phone.LOAD, "size": own["base"] + own["size"] - phone.LOAD}
        self.build(self.changed("ranges", "firmware[0]", value=rows))
        for base, length in ((1, 0), (0, -1)):
            self.refuse("no firmware range", layout=self.changed(
                "ranges", "firmware[0]", value={"base": rows["base"] + base, "size": rows["size"] + length}))

    def test_seconds(self):
        """The watchdog counts from the start of the firmware. None at all is for a phone that somebody watches."""
        for seconds in (0, 30, 600):
            self.assertEqual(self.build(seconds=seconds)[1]["record"]["seconds"], seconds)
        for seconds in (1, 29, 601, -1):
            self.refuse("30 to 600 seconds", seconds=seconds)
            with self.assertRaisesRegex(ValueError, "30 to 600 seconds"):
                phone_image.probe(self.firmware, self.facts, seconds)
        with self.assertRaisesRegex(ValueError, "try the watchdog"):
            phone_image.probe(self.firmware, self.facts, 0)

    def test_probe(self):
        """The image without a kernel is the firmware, the screen and the seconds. It names no memory and no file."""
        image, report = phone_image.probe(self.firmware, self.facts)
        self.assertEqual(image, phone_image.probe(self.firmware, self.facts)[0])
        found = check(image, board_name())
        self.assertEqual((found["cmdline"], found["probe"], report["kind"], report["payload"]), ("", True, "probe", {}))
        load, data, _ = unpack(parse(image).parts["kernel"].data)
        self.assertEqual((load, len(data)), (0x80000, len(self.firmware)))
        self.assertEqual(struct.unpack_from("<2I2Q4I2Q2IQ", data, 72),
                         (3, len(data), 0, 0, 0, 1208, 2624, 4832, 0, 0, 60, 0, 0))
        self.assertEqual(data[:16] + data[24:64] + data[144:],
                         self.firmware[:16] + self.firmware[24:64] + self.firmware[144:])
        self.assertEqual(report["memory"], {"image": {"base": phone.LOAD, "size": len(data)}})
        with self.assertRaisesRegex(ValueError, "not the firmware"):
            phone_image.probe(bytes(0x10000), self.facts)

    def test_entry(self):
        """The file for a start from Android has the same image, and nothing in it overlaps."""
        image, report = self.build()
        unpacked = unpack(parse(image).parts["kernel"].data)[1]
        data, memory = phone_image.entry(unpacked, report), report["memory"]
        magic, start, tree, record, count, zero = phone_image.ENTRY.unpack_from(data)
        segments = [phone_image.SEGMENT.unpack_from(data, 40 + 16 * i) for i in range(16)]
        self.assertEqual((magic, start, count, zero), (b"MDRENTR1", phone.LOAD, 3, 0))
        self.assertEqual(segments[3:], [(0, 0)] * 13)
        self.assertEqual(data[296:296 + len(unpacked)], unpacked)
        self.assertEqual(len(data), 296 + segments[0][1])
        self.assertEqual([place for place, _ in segments[:3]], [start, tree, record])
        self.assertEqual((tree, segments[1][1]), tuple(memory["device_tree"].values()))
        self.assertEqual(segments[2], tuple(memory["record"].values()))
        self.assertEqual(segments[2], (phone.RECORD, 13 << 20))
        rows = sorted([*segments[:3], tuple(memory["firmware_memory"].values())])
        for (place, size), (after, _) in zip(rows, rows[1:]):
            self.assertLessEqual(place + size, after)
        self.assertTrue(all(value % 4096 == 0 for row in rows for value in row))
        own = memory["firmware_memory"]
        for more, fits in ((0, True), (-4096, False)):
            end = own["base"] + own["size"] + more
            report["memory"] = {**memory, "record": {**memory["record"], "base": end}}
            with self.subTest(more=more), contextlib.nullcontext() if fits else self.assertRaisesRegex(
                    ValueError, "no room for what Android"):
                phone_image.entry(unpacked, report)

    def test_arguments(self):
        for args in ("", 'a"b', "a\nb", "a\\b", "x" * 1001, "ä"):
            self.refuse("boot arguments", args=args)

    def test_read_back(self):
        """Every part of a finished image is compared, so a mistake in the making cannot get through."""
        made, _ = self.build()
        _, data, rest = unpack(parse(made).parts["kernel"].data)
        size = len(self.firmware)
        files = phone_image.unpack_payload(data[size:])
        dram = self.layout["dram"]

        def image(content, tail=rest, cmdline="synthetic=1"):
            return phone_image.android(gzip.compress(content, 1, mtime=0) + tail, cmdline)

        def put(offset, value):
            return data[:offset] + value + data[offset + len(value):]

        def read(content, facts=self.facts, files=files, dram=dram, **options):
            return phone_image.read_back(image(content, **options), self.firmware, files, dram, facts, "synthetic=1", 120)

        self.assertEqual(read(data)["record"]["payload_bytes"], len(data) - size)
        more = boot_fixture.image(code=parse(made).parts["kernel"].data, cmdline="synthetic=1")
        with self.assertRaisesRegex(ValueError, "more than a kernel"):
            phone_image.read_back(more, self.firmware, files, dram, self.facts, "synthetic=1", 120)
        cases = (("header is wrong", data, {"cmdline": ""}),
                 ("header is wrong", data, {"facts": {**self.facts, "header_version": 2}}),
                 ("another place", put(8, struct.pack("<Q", 0x100000)), {}),
                 ("record of the image", put(RECORD, b"X"), {}),
                 ("record of the image", put(RECORD + 24, struct.pack("<Q", len(data) - size - 512)), {}),
                 ("record of the image", put(RECORD + 64, struct.pack("<I", 121)), {}),
                 ("another screen", put(RECORD + 36, struct.pack("<I", 1200)), {}),
                 ("another bank", put(RECORD + 48, struct.pack("<Q", 0x80000000)), {}),
                 ("firmware changed", put(size - 1, b"\0"), {}),
                 ("another checksum", put(len(data) - 1, b"\1"), {}),
                 ("files of the payload", data, {"files": {**files, "EFI/UniXNU/more": b""}}),
                 ("not for xiaomi,madrid", data, {"tail": phone.compile_tree(
                     '/dts-v1/; / { compatible = "xiaomi,other"; };')}),
                 ("no device tree", data, {"tail": b""}))
        for reason, content, options in cases:
            with self.subTest(reason), self.assertRaisesRegex(ValueError, reason):
                read(content, **options)

    def test_command(self):
        """The folder appears with all files or not at all, and never in the repository."""
        self.build()   # writes the folder of the layout
        for name, data in (("kernel", self.kernel), ("firmware", self.firmware),
                           ("report", json.dumps(self.report).encode())):
            (self.folder / name).write_bytes(data)

        def run(output, *more):
            return subprocess.run(
                [sys.executable, ROOT / "tools/phone_image.py", self.folder, self.folder / "kernel", output, "--report",
                 self.folder / "report", "--firmware", self.folder / "firmware", *more], capture_output=True, text=True)

        output = self.folder / "image"
        done = run(output)
        self.assertEqual((done.returncode, done.stderr.strip()), (1, "layout kind and --synthetic disagree"))
        self.assertFalse(output.exists())
        done = run(output, "--synthetic")
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertEqual({path.name for path in output.iterdir()}, {"boot.img", "entry.img", "image.json"})
        report = json.loads((output / "image.json").read_text("utf8"))
        self.assertEqual(report, json.loads(done.stdout))
        self.assertEqual(report["sha256"], sha256((output / "boot.img").read_bytes()).hexdigest())
        for taken in (output, ROOT / "build/image"):
            done = run(taken, "--synthetic")
            self.assertIn("new directory outside", done.stderr)
            self.assertNotIn("Traceback", done.stderr)
        self.assertFalse((ROOT / "build/image").exists())
        probe = [sys.executable, ROOT / "tools/phone_image.py", "--probe", "--firmware", self.folder / "firmware"]
        done = subprocess.run([*probe, self.folder / "probe", "--seconds", "45"], capture_output=True, text=True)
        self.assertEqual((done.returncode, done.stderr, json.loads(done.stdout)["seconds"]), (0, "", 45))
        for wrong in ([self.folder / "a", self.folder / "b"], [self.folder / "a", "--report", self.folder / "report"]):
            self.assertIn("or --probe OUTPUT", subprocess.run([*probe, *wrong], capture_output=True, text=True).stderr)

    def test_no_connection_to_a_phone(self):
        """Making an image starts these programs and no other. None of them can reach a phone."""
        programs, run = set(), subprocess.run

        def noted(command, **options):
            programs.add(Path(command[0]).name)
            return run(command, **options)

        with patch("subprocess.run", side_effect=noted):
            self.build()
        self.assertEqual(programs, {"dtc", "mformat", "mcopy"})


if __name__ == "__main__":
    unittest.main()
