# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""The firmware for the phone in a machine that is started like the phone, see phone_board.py.

Skipped without MDR_FIRMWARE, which names the image for QEMU. The one for the phone has to be in the same folder.
"""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from pathlib import Path
import random
import re
import struct
import tempfile
import time
import tomllib
import unittest

from test_firmware import FIRMWARE, MENU, NEEDED, WORKERS
from test_handoff import LD, PAGE, SPAN, TIMER, VM, executable, guest
import phone_board as phone
import phone_image
from boot_image import parse, unpack
from boot_layout import read_adt
from boot_log import boots
from sequence import not_in_path

CPU = "max"   # A72 lacks the 16 KiB granule of XNU
STOPPED = "MADRID: stopped: "
WAITING = "MADRID: nothing is left to start, waiting for the restart"
RED = bytes.fromhex("ff2020")     # the line in the middle of the screen after an error


@unittest.skipUnless(FIRMWARE, "MDR_FIRMWARE is not set")
class Phone(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if absent := not_in_path(*NEEDED, *([] if LD else ["ld.lld"])):
            raise FileNotFoundError(f"{', '.join(absent)} not in PATH")
        cls.firmware = Path(FIRMWARE).with_name("MADRID_PHONE.fd").read_bytes()
        cls.facts = tomllib.loads(phone_image.FACTS.read_text("utf8"))
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            kernel = executable(guest(folder, f"-DRAM_END={0x40000000 + (phone.MEMORY_MIB << 20):#x}"))
            # The second one takes the record of Android.
            (cls.image, cls.tree, cls.report), (cls.taking, cls.tree_taking, _) = (
                cls.build(folder, kernel, record) for record in (False, True))

    @classmethod
    def build(cls, folder, kernel, record):
        layout, tree = phone.layout(SPAN, VM, record=record)
        (folder / "layout.json").write_text(json.dumps(layout), "utf8")
        (folder / "kernel.macho.adt").write_bytes(tree)
        report = {"result": "passed", "sha256": sha256(kernel).hexdigest(), "span": SPAN, "virtual_base": hex(VM),
                  "components": []}
        image, report = phone_image.build(folder, kernel, report, cls.firmware, cls.facts, "madrid-b1", True)
        # What the boot loader does: unpack the kernel of the image to its place.
        return unpack(parse(image).parts["kernel"].data)[1], tree, report

    def machine(self, image=None, text=None, **options):
        return phone.Phone(self.image if image is None else image,
                           None if text is None else phone.compile_tree(text), **options)

    def changed(self, offset, data):
        image = bytearray(self.image)
        image[offset:offset + len(data)] = data
        return bytes(image)

    def test_start_to_a_kernel(self):
        """From the jump of the boot loader to a kernel with its page tables, interrupts and a picture."""
        for level in (1, 2):
            with self.subTest(level=level), self.machine(cpu=CPU, level=level) as machine:
                machine.wait("B1: (PASS|FAIL|REJECT)")
                # At EL2 QEMU is the secure firmware, and it refuses to clear the mark.
                self.assertEqual((machine.watchdog(), machine.mark()), (120, (0, 0x10)) if level == 1 else (None, (0x10, 0)))
                log = machine.log()
                lines = [line for line in log.splitlines() if line.startswith("B1: ")]
                self.assertEqual([line.split()[1] for line in lines],
                                 ["ENTRY", "MEMORY", "VIDEO", "MMU", "TIMER", "PASS"], log[-3000:])
                self.assertIn(TIMER[3], lines)
                own = self.report["memory"]["firmware_memory"]["base"]
                self.assertIn(f"MADRID: image 0x{phone.LOAD:X}-0x{phone.LOAD + len(self.image):X}, device tree "
                              f"0x{phone.TREE:X}, own memory 0x{own:X}, EL1", log)
                self.assertIn("UNIXNU: boot: entry 'xnu'", log)
                self.assertEqual(boots(log.splitlines())[0].stage, "handoff")
                # XNU gets the screen of the phone, and its window is in the bank that its device tree names.
                base, size, *_ = (int(field, 16) for field in lines[1].split()[2:])
                self.assertEqual([int(field, 16) for field in lines[2].split()[2:]],
                                 [phone.SCREEN, phone.STRIDE, *phone.SIZE])
                self.assertEqual(size, self.report["window"]["size"])
                dram = self.report["dram"]
                self.assertTrue(dram["base"] <= base and base + size <= dram["base"] + dram["size"], hex(base))
                self.assertEqual(struct.unpack("<Q", read_adt(self.tree)["/chosen"]["dram-base"]), (dram["base"],))
                self.assertEqual(machine.memory(base + SPAN + PAGE, len(self.tree)), self.tree)
                width, _, pixels = machine.picture()
                for y in range(8):
                    self.assertEqual(pixels[3 * width * y:3 * width * y + 24], bytes.fromhex("2164c8") * 8)

    def test_nothing_else_is_touched(self):
        """Outside of free memory the firmware only writes its log and its picture."""
        holes = [(0x80000000, 0xe00000), (0x89e00000, 0x1000000), (phone.LOG + phone.LOG_BYTES, 0x100000),
                 (0xc4700000, 0x1000), (0xd7800000, 0x400000), (0xff800000, 0x800000),
                 (phone.SCREEN + phone.STRIDE * phone.SIZE[1], phone.SCREEN_BYTES - phone.STRIDE * phone.SIZE[1])]
        # The boot loader of the phone also writes an entry without a size, and one that begins inside a page.
        banks = phone.MEMORY + ", <0 0xbb000000 0 0>, <0 0xbb000800 0 0x2800>"
        with self.machine(self.firmware_only(), phone.source(memory=banks)) as machine:
            self.assertEqual(machine.end(), "guest-reset")
            for base, size in holes:
                with self.subTest(hex(base)):
                    self.assertFalse(any(machine.memory(base, size)))
            self.assertEqual(self.ranges(machine), {
                (0x80e00000, 0x82488000), (0x82489000, 0x82e60000), (0x83060000, 0x89e00000), (0x8ae00000, 0xba000000),
                (0xbb001000, 0xbb003000),
                (0xc0000000, 0xc4700000), (0xc4701000, 0xd7800000), (0xd7c00000, 0xf8c60000), (0xfb760000, 0xff800000),
                (0x100000000, 0x140000000)})

    def test_only_the_bank_of_the_kernel(self):
        """With a kernel in the image nothing else is used than its bank and the memory of the firmware."""
        own = self.report["memory"]["firmware_memory"]
        with self.machine(cpu=CPU) as machine:
            machine.wait("DARWINBOOT: ARM64")
            self.assertEqual(self.ranges(machine),
                             {(phone.LOAD, own["base"] + own["size"]), (0x100000000, 0x140000000)})
        # The bank may be the one that the image is in.
        image = self.changed(64 + 48, struct.pack("<2Q", 0xc0000000, 0x40000000))
        with self.machine(image) as machine:
            machine.wait("UNIXNU: boot: entry")
            self.assertEqual(self.ranges(machine), {(0xc0000000, 0xc4700000), (0xc4701000, 0xd7800000),
                                                    (0xd7c00000, 0xf8c60000), (0xfb760000, 0xff800000)})

    @staticmethod
    def ranges(machine):
        """What the DXE core hears about, without the log and the screen."""
        return {tuple(int(part, 16) for part in line.split()[-1].split("-"))
                for line in machine.log().splitlines() if line.startswith("MADRID: memory ")}

    def firmware_only(self, seconds=3):
        """The image without a kernel, but with less time than the tool accepts."""
        return phone_image.join(self.firmware, b"", self.facts["screen"], {"base": 0, "size": 0}, seconds)

    def test_image_without_a_kernel(self):
        """It shows a picture that changes every second, and then the phone restarts, also without the watchdog."""
        _, image, _ = unpack(parse(phone_image.probe(self.firmware, self.facts)[0]).parts["kernel"].data)
        with self.machine(image) as machine:
            machine.wait(WAITING)
            self.assertEqual(machine.watchdog(), 60)
            self.assertIn(f"MADRID: watchdog at 0x{phone.WATCHDOG:X}, restart in 60 s", machine.log())
            time.sleep(1)
            pictures = []
            for _ in range(2):
                width, height, pixels = machine.picture()
                rows = [pixels[3 * width * y:3 * width * (y + 1)] for y in range(height)]
                used = [y for y, row in enumerate(rows) if any(row)]
                self.assertTrue(height // 20 < used[0] and used[-1] < height // 2, (used[0], used[-1]))
                pictures.append(rows)
                time.sleep(2)
            changed = [y for y in range(height) if pictures[0][y] != pictures[1][y]]
            self.assertTrue(changed and changed[-1] - changed[0] < height // 20)
            self.assertIsNone(machine.reason)
        with self.machine(self.firmware_only(), phone.source(splash="")) as machine:
            self.assertEqual(machine.end(), "guest-reset")
            for line in ("no screen: the boot loader left none", "restarting without the watchdog"):
                self.assertIn(f"MADRID: {line}\n", machine.log())

    def test_dump_mark(self):
        """The watchdog is only on if the phone would start after it. Otherwise the phone still restarts by itself."""
        place, tree = f"dump mark at 0x{phone.MARK:X}: ", phone.source()
        off, lost = "no watchdog, its restart could wait for a computer without end", "no place of the dump mark"
        offset = f"<&tcsr {phone.MARK - phone.CONTROL:#x}>"
        self.assertIn(offset, tree)
        cases = [   # options of the machine, the lines in the log, the mark at the end, seconds of the watchdog
            ({}, [place + "0x10, now 0x0"], (0, 0x10), 3),
            ({"mark": 0x21}, [place + "0x21, now 0x0"], (0, 0x21), 3),
            ({"mark": 0}, [place + "0x0, now 0x0"], (0, 0), 3),
            ({"behavior": ["INTERRUPTED"]}, [place + "0x10, now 0x0"], (0, 0x10), 3),
            ({"text": tree.replace("qcom,msm-watchdog", "none")}, [place + "0x10, now 0x0", "no watchdog"], (0, 0x10),
             None),
            ({"behavior": ["REFUSE_READ"]}, [place + "refused to read it, -4", off], (0x10, 0), None),
            ({"behavior": ["REFUSE_DEBUG"]}, [place + "0x10, refused to change it, -4", off], (0x10, 0), None),
            ({"behavior": ["REFUSE_WRITE"]}, [place + "0x10, refused to change it, -4", off], (0x10, 0x10), None),
            ({"behavior": ["IGNORE_WRITE"]}, [place + "0x10, now 0x10", off], (0x10, 0x10), None),
            ({"behavior": ["IGNORE_WRITE"], "mark": 0x20}, [place + "0x20, now 0x20", off], (0x20, 0x20), None)]
        cases += [({"text": tree.replace(*change)}, [lost, off], (0x10, 0), None) for change in (
            ("qcom,scm", "none"), ("qcom,dload-mode", "none"), (offset, "<&tcsr>"), (offset, "<0x777 0x2000>"),
            (offset, "<&tcsr 0xfffe>"), (offset, "<&tcsr 0x10000>"))]

        def start(case):
            with self.machine(self.firmware_only(), **case[0]) as machine:
                self.assertEqual(machine.end(60), "guest-reset")
                lines = re.findall(r"MADRID: ((?:no place|no watchdog|dump mark).*)", machine.log())
                return lines, machine.mark(), machine.watchdog(), machine.memory(phone.WATCHDOG, 0x1000)

        with ThreadPoolExecutor(WORKERS) as pool:
            for (options, *wanted), (*found, watchdog) in zip(cases, pool.map(start, cases)):
                with self.subTest(str(options)[-200:]):
                    self.assertEqual(found, wanted)
                    self.assertEqual(any(watchdog), wanted[2] is not None)

    def test_menu_is_on_the_screen(self):
        """Files that DarwinBoot refuses bring the menu back. Nobody can press a key, so it stays there."""
        disk = phone_image.payload({"EFI/UniXNU/unixnu.toml": phone_image.CONFIG.format(args="-v").encode(),
                                    "EFI/UniXNU/Payloads/kernel.macho": bytes(5000)})
        image = phone_image.join(self.firmware, disk, self.facts["screen"], self.report["dram"], 120)
        with self.machine(image) as machine:
            machine.wait("DARWINBOOT: boot refused: .*; firmware retained")
            self.assertIn("timeout -1 ms", machine.wait(MENU, count=2))
            time.sleep(1)
            width, height, pixels = machine.picture()
            self.assertGreater(len(set(zip(*[iter(pixels)] * 3))), 10, "the screen is empty")
            machine.wait("UNIXNU: ui: graphics {}x{}, .* portrait layout".format(*phone.SIZE))

    def test_damage_is_found_before_use(self):
        """Each case ends with one line that says why, and no kernel starts."""
        record, last = 64, len(self.image) - 1
        free = phone.source()
        cases = {
            "the payload is damaged": {"image": self.changed(last, bytes([self.image[last] ^ 1]))},
            STOPPED + "the image has no valid record": {"image": self.changed(record, b"X")},
            STOPPED + "the payload is not behind the firmware": {"image": self.changed(record + 16, b"\1")},
            "no screen: the boot loader left none": {"text": phone.source(splash="")},
            "no screen: its memory is too small": {"text": free.replace(f"{phone.SCREEN_BYTES:#x}", "0x10000")},
            "no screen: the image does not describe it": {"image": self.changed(record + 44, b"\0\0")},
            STOPPED + "the device tree has no usable memory":
                {"text": phone.source(memory=phone.MEMORY + ", <0 0xc0000000 0 0x1000>")},
            STOPPED + "the image is not in free memory":
                {"text": phone.source(reserved=phone.RESERVED + "x { reg = <0 0xc7900000 0 0x1000>; };")},
            STOPPED + "the phone has other memory than the image was made for":
                {"text": phone.source(memory=phone.MEMORY.replace("<1 0 0 0x40000000>", "<1 0 0 0x3ffff000>"))},
            # One page is free between the image and the next hole, and no bank has 64 MiB in one piece.
            STOPPED + "there is no room for the firmware":
                {"text": phone.source(memory=f"<0 0x80000000 0 0x3000000>, <0 0xc7800000 0 0x1000000>")},
        }

        def start(case):
            with self.machine(**case) as machine:
                line = machine.wait("|".join(cases), seconds=20)
                if STOPPED not in line:
                    machine.wait("UNIXNU: boot: entry|" + WAITING, seconds=20)
                elif "no valid record" not in line:
                    width, height, pixels = machine.picture()
                    self.assertEqual(pixels[3 * width * (height // 2):][:3], RED)
                    self.assertEqual(machine.watchdog(), 120)
                return line, machine.log()

        with ThreadPoolExecutor(WORKERS) as pool:
            for reason, (line, log) in zip(cases, pool.map(start, cases.values())):
                with self.subTest(reason):
                    self.assertIn(reason, line)
                    self.assertNotIn("B1: PASS", log)
                    if STOPPED in reason:
                        found, = boots(log.splitlines())
                        self.assertEqual((found.stage, found.failure), ("none", reason))

    @staticmethod
    def record(**parts):
        """What Android hands over, with contents that only the kernel can judge"""
        data = bytearray(random.Random(1).randbytes(phone.RECORD_BYTES))
        for at, magic in ((0, b"MDRPASS1"), (4096, b"MDRFILE2")):
            data[at:at + 8] = parts.get(f"at{at}", magic)
        return bytes(data)

    def test_record_of_android(self):
        """The firmware keeps it as it is, and XNU learns from its tree where it is."""
        record = self.record()
        self.assertEqual(struct.unpack("<2Q", read_adt(self.tree_taking)["/chosen"]["mdr-record"]),
                         (phone.RECORD, phone.RECORD_BYTES))
        self.assertNotIn("mdr-record", read_adt(self.tree)["/chosen"])
        with self.machine(self.taking, cpu=CPU, record=record) as machine:
            machine.wait("B1: (PASS|FAIL|REJECT)")
            self.assertIn("B1: PASS", machine.log())
            self.assertIn(f"MADRID: record of Android 0x{phone.RECORD:X}, kept for XNU", machine.log())
            self.assertEqual(machine.memory(phone.RECORD, phone.RECORD_BYTES), record)
        # A kernel that does not start from the file of Android does not care.
        with self.machine(cpu=CPU, record=record) as machine:
            machine.wait("B1: PASS")
            self.assertIn(f"MADRID: record of Android 0x{phone.RECORD:X}, which this XNU does not take", machine.log())

    def test_record_of_an_earlier_start(self):
        """The boot loader started the image, so what is in memory is old. The kernel must not find a pass."""
        record = self.record()
        with self.machine(self.taking, cpu=CPU, record=record, handed=0) as machine:
            machine.wait("B1: PASS")
            self.assertNotIn("record of Android", machine.log())
            self.assertEqual(machine.memory(phone.RECORD, 2 * 4096), bytes(4096) + record[4096:8192])

    def test_back_to_android(self):
        """The kernel does not start, and the phone restarts into Android by itself, here without the watchdog."""
        good = self.record()
        damaged = bytearray(self.taking)
        damaged[64] ^= 1
        cases = {
            "the record of Android is at another place": {"record": good, "handed": phone.RECORD + 4096},
            "the record of Android is damaged": {"record": self.record(at0=b"MDRPASS2")},
            "the record of Android is damaged ": {"record": self.record(at4096=bytes(8))},
            "there is no room for the record of Android":
                {"record": good, "text": phone.source(
                    reserved=phone.RESERVED + f"x {{ reg = <0 {phone.RECORD + 0x800000:#x} 0 0x1000>; }};")},
            "the image has no valid record": {"record": good, "image": bytes(damaged)}}

        def start(case):
            with self.machine(**{"image": self.taking, **case}) as machine:
                machine.wait(STOPPED, seconds=20)
                end = machine.end(80) if "image" in case else "guest-reset"     # a minute for who reads the screen
                return end, machine.log(), machine.memory(phone.RECORD, phone.RECORD_BYTES) == case["record"]

        with ThreadPoolExecutor(WORKERS) as pool:
            for reason, (end, log, kept) in zip(cases, pool.map(start, cases.values())):
                with self.subTest(reason):
                    self.assertEqual((end, kept), ("guest-reset", True))
                    self.assertIn(STOPPED + reason.strip(), log)
                    self.assertNotIn("UNIXNU", log)

    def test_no_log_region(self):
        """The log is a help and no condition. Without it the screen still shows the picture."""
        with self.machine(text=phone.source(ramoops=""), cpu=CPU) as machine:
            machine.wait("B1: PASS", seconds=30)
            self.assertEqual(machine.memory(phone.LOG, 0x200000), bytes(0x200000))

    def test_tree_of_the_boot_loader(self):
        """A tree that is damaged, or none. There is no log then, because the tree says where it goes."""
        for tree in (bytes(4096), phone.compile_tree(phone.source())[:40].ljust(4096, b"\0")):
            with phone.Phone(self.image, tree) as machine:
                time.sleep(2)
                self.assertEqual(machine.log().strip(), "")
                self.assertIsNone(machine.reason)
                self.assertFalse(any(machine.memory(phone.SCREEN, phone.STRIDE * phone.SIZE[1])))


if __name__ == "__main__":
    unittest.main()
