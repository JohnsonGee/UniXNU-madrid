# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""The UEFI of tools/firmware.py in QEMU: the menu on the screen, and what happens when there is nothing to start.

MDR_FIRMWARE names the image. Without it these tests are skipped. They also need QEMU, mtools and dtc.
"""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

from boot_log import boots
import firmware
from qemu import MENU, Machine, main_screen, volume

FIRMWARE = os.environ.get("MDR_FIRMWARE")
NEEDED = ("qemu-system-aarch64", "mformat", "mcopy", "dtc", "fdtput")
CONFIG = """version = 1
[boot]
timeout = {timeout}
default = "{default}"
[kits]
autoload = false
[[entry]]
id = "ios"
title = "iOS"
type = "xnu"
path = "Payloads/kernel.macho"
[[entry]]
id = "off"
title = "Power off"
type = "action"
action = "shutdown"
"""
WORKERS = min(6, os.cpu_count() or 1)   # Most machines only wait for their countdown
REFUSED = r"DARWINBOOT: boot refused: .*; firmware retained"
NO_ENTRY = "UNIXNU: config: no boot entry found"
NOTHING_LEFT = "MADRID: nothing is left to start, switching off"


def selected(picture):
    """The middle of the highlighted entry from 0 to 1. Of the colours that fill an area it is the most vivid one."""
    width, height, pixels = picture
    areas = Counter(pixels[at:at + 3] for at in range(0, len(pixels), 3 * 7)).most_common(4)
    colour = max((colour for colour, _ in areas), key=lambda colour: max(colour) - min(colour))
    rows = [y for y in range(height) if pixels[3 * width * y:3 * width * (y + 1)].count(colour) > width / 2]
    return sum(rows) / len(rows) / height


class Tools(unittest.TestCase):
    """The LLVM for EDK II, in the folders that Homebrew makes. Does not need MDR_FIRMWARE."""
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        for name, said in (("Cellar/llvm/clang", "clang version 19.1.7"), ("Cellar/llvm/llvm-ar", "LLVM"),
                           ("Cellar/llvm/llvm-rc", "LLVM"), ("Cellar/lld/lld", "LLD 19.1.7"),
                           ("xcode/clang", "Apple clang version 21.0.0")):
            self.program(name, said)
        for link, name in (("llvm/llvm-lib", "llvm/llvm-ar"), ("llvm/llvm-rc", "llvm/llvm-rc"),
                           ("llvm/clang", "llvm/clang"), ("lld/lld-link", "lld/lld")):
            (self.folder / "opt" / link).parent.mkdir(parents=True, exist_ok=True)
            (self.folder / "opt" / link).symlink_to(self.folder / "Cellar" / name)

    def program(self, name, said):
        path = self.folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"#!/bin/sh\necho {said}\n", "ascii")
        path.chmod(0o755)

    def compiler(self, *folders):
        path = os.pathsep.join(str(self.folder / name) for name in folders)
        with patch.dict(os.environ, {"PATH": path}):
            return firmware.compiler(self.folder / "out")

    def test_two_folders(self):
        """The clang of Xcode comes first in PATH and is not taken. A second build may use the same folder."""
        for _ in range(2):
            made = self.compiler("xcode", "opt/llvm", "opt/lld")
            self.assertEqual({path.name for path in made.iterdir()}, {"clang", "lld-link", "llvm-lib", "llvm-rc"})
            self.assertEqual(firmware.version(made / "clang"), "clang version 19.1.7")

    def test_refused(self):
        with self.assertRaisesRegex(firmware.Failed, "^lld-link is not in PATH"):
            self.compiler("opt/llvm")
        with self.assertRaisesRegex(firmware.Failed, "^llvm-lib, llvm-rc is not in PATH"):
            self.compiler("xcode", "opt/lld")
        self.program("Cellar/lld/lld", "LLD 20.1.8")
        with self.assertRaisesRegex(firmware.Failed, "not of one release"):
            self.compiler("opt/llvm", "opt/lld")
        (self.folder / "Cellar/llvm/clang").unlink()
        with self.assertRaisesRegex(firmware.Failed, "clang is missing"):
            self.compiler("opt/llvm", "opt/lld")


@unittest.skipUnless(FIRMWARE, "MDR_FIRMWARE is not set")
class Firmware(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if missing := [name for name in NEEDED if not shutil.which(name)]:
            raise FileNotFoundError(f"{', '.join(missing)} not in PATH")
        cls.scratch = tempfile.TemporaryDirectory()
        cls.folder = Path(cls.scratch.name)
        cls.screen = main_screen()

    @classmethod
    def tearDownClass(cls):
        cls.scratch.cleanup()

    def payload(self, name, timeout=-1, default="ios", kernel=None, config=CONFIG):
        root = self.folder / name
        (root / "EFI/UniXNU/Payloads").mkdir(parents=True)
        (root / "EFI/UniXNU/unixnu.toml").write_text(config.format(timeout=timeout, default=default))
        if kernel is not None:
            (root / "EFI/UniXNU/Payloads/kernel.macho").write_bytes(kernel)
        return volume(root, self.folder / f"{name}.img")

    def machine(self, **options):
        return Machine(FIRMWARE, **{"screen": self.screen, **options})

    def test_menu_on_the_screen_of_the_phone(self):
        with self.machine(initrd=self.payload("menu")) as machine:
            self.assertRegex(machine.wait(MENU), r"shown 2 entries, default 0 'ios', .* input yes")
            self.assertIn(r"config: loaded \EFI\UniXNU\unixnu.toml", machine.log())
            # Nobody else may use the memory of the volume.
            start, size = (int(number, 16) for number in re.search(
                r"initrd block device (\w+) size (\w+) Success", machine.log()).groups())
            machine.wait(f"Memory Allocation 0x00000000 0x{start:08X} - 0x{start + size - 1:08X}")
            machine.wait("UNIXNU: ui: graphics {}x{}, .* portrait layout".format(*self.screen))
            time.sleep(1)
            before = machine.picture()
            self.assertEqual(before[:2], self.screen)
            self.assertGreater(len(set(zip(*[iter(before[2])] * 3))), 10, "the screen is empty")
            machine.press("down")
            time.sleep(1)
            self.assertGreater(selected(machine.picture()), selected(before) + 0.02)
            machine.press("ret")
            self.assertEqual(machine.end(), "guest-shutdown")
            self.assertIn("UNIXNU: action: shutdown", machine.log())

    def test_menu_in_a_plain_framebuffer(self):
        # This is the kind of screen that DarwinBoot can hand to the kernel.
        with self.machine(initrd=self.payload("plain"), screen=None) as machine:
            machine.wait(MENU)
            width, height, _ = machine.picture()
            machine.wait(f"UNIXNU: ui: graphics {width}x{height}, ")

    def test_text_reaches_the_screen(self):
        # DarwinBoot writes as text why it refuses a kernel. A phone has no serial port that could show it.
        config = CONFIG.replace("[kits]", '[ui]\nconsole = "text"\n[kits]')
        with self.machine(initrd=self.payload("text", config=config)) as machine:
            machine.wait(MENU)
            time.sleep(1)
            width, height, pixels = machine.picture()
            self.assertEqual((width, height), self.screen)
            self.assertGreater(len(pixels) - pixels.count(0), 3000, "the screen is empty")

    def test_missing_or_damaged_kernel_returns_to_the_menu(self):
        noise = random.Random(1).randbytes(100000)
        kernels = {"missing": None, "empty": b"", "noise": noise,
                   "magic": bytes.fromhex("cffaedfe0c000001") + noise}   # Starts like a Mach-O file for arm64

        def start(name):
            with self.machine(initrd=self.payload(name, timeout=1, kernel=kernels[name])) as machine:
                machine.wait(REFUSED)
                # The second menu has no countdown, or a broken default would be started again and again.
                line = machine.wait(MENU, count=2)
                time.sleep(2)
                log = machine.log()
                machine.press("down", "ret")
                return line, log, machine.end()

        with ThreadPoolExecutor(WORKERS) as pool:
            for name, (line, log, reason) in zip(kernels, pool.map(start, kernels)):
                with self.subTest(kernel=name):
                    self.assertIn("timeout -1 ms", line)
                    self.assertEqual(log.count("UNIXNU: boot: entry 'ios'"), 1)
                    self.assertEqual([boot.stage for boot in boots(log.splitlines())], ["menu"])
                    self.assertEqual(reason, "guest-shutdown")

    def test_unknown_default_means_the_first_entry(self):
        # UniXNU does not stop here, so the first entry of a payload has to be a harmless one.
        with self.machine(initrd=self.payload("unknown", timeout=1, default="gone")) as machine:
            self.assertIn("default 0 'ios', timeout 1000 ms", machine.wait(MENU))
            self.assertIn("default entry 'gone' not found", machine.log())
            machine.wait("UNIXNU: boot: entry 'ios'")

    def test_nothing_to_start_switches_off(self):
        noise = self.folder / "noise.img"
        noise.write_bytes(random.Random(2).randbytes(1 << 20))
        bare = self.folder / "bare"
        bare.mkdir()
        cases = {"no initrd": None, "no FAT volume": noise, "no files": volume(bare, self.folder / "bare.img"),
                 "no valid configuration": self.payload("broken", config="version = [")}

        def start(initrd):
            with self.machine(initrd=initrd) as machine:
                shown = machine.wait(MENU)
                return shown, machine.end(), machine.log(), machine.process.returncode

        with ThreadPoolExecutor(WORKERS) as pool:
            for name, (shown, reason, log, code) in zip(cases, pool.map(start, cases.values())):
                with self.subTest(name):
                    self.assertIn("default 0 'exit'", shown)
                    for line in (NO_ENTRY, "UNIXNU: action: exit", NOTHING_LEFT):
                        self.assertIn(line, log)
                    self.assertNotIn("UNIXNU: boot: starting", log)
                    self.assertEqual((reason, code), ("guest-shutdown", 0))

    def test_initrd_outside_of_free_memory_is_not_used(self):
        plain = self.folder / "virt.dtb"
        with self.machine() as machine:
            base = machine.command[:]
        base[base.index("-M") + 1] = f"virt,dumpdtb={plain}"
        subprocess.run([*base, "-display", "none"], check=True, capture_output=True)
        image, memory = 0x40080000, 0x40000000   # Where QEMU puts the firmware, and where its memory begins
        cases = {"behind the memory": (memory + (4 << 30), memory + (4 << 30) + 4096), "before it": (0x1000, 0x2000),
                 "across the beginning": (memory - 4096, memory + 4096),
                 "in the memory of the firmware": (memory + (2 << 30) - (32 << 20), memory + (2 << 30) - (31 << 20)),
                 "across the end": (memory + (2 << 30) - 4096, memory + (2 << 30) + 4096),
                 "in the image": (image + 4096, image + 8192), "backwards": (0x50002000, 0x50001000)}

        def start(name):
            tree = self.folder / f"{name}.dtb"
            shutil.copyfile(plain, tree)
            for key, value in zip(("start", "end"), cases[name]):
                subprocess.run(["fdtput", "-t", "x", tree, "/chosen", f"linux,initrd-{key}", f"{value >> 32:x}",
                                f"{value & 0xffffffff:x}"], check=True)
            with self.machine(tree=tree) as machine:
                machine.wait("is not in free memory")
                machine.wait(MENU)
                return machine.log()

        with ThreadPoolExecutor(WORKERS) as pool:
            for name, log in zip(cases, pool.map(start, cases)):
                with self.subTest(name):
                    self.assertIn("UNIXNURAMDISK: no entry argument HOB", log)
                    self.assertIn(NO_ENTRY, log)


if __name__ == "__main__":
    unittest.main()
