# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""The command that starts a prelinked kernel in QEMU (K5), with a made-up kernel that only writes a log.

XNU does not run here. Boot needs MDR_FIRMWARE, QEMU, mtools and ld.lld, the other tests do not.
"""
from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
from io import StringIO
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile
from threading import Timer
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from xml.etree import ElementTree

from prelink_fixture import ALPHA, CACHE, NATIVE, P, prelink
from sequence import not_in_path
from test_firmware import FIRMWARE, NEEDED
import boot_layout
from boot_log import clean
import kernel_boot as tool
import prelink_check
import qemu
from qemu import Machine, complete
from tree import ROOT

MISSING = [*([] if FIRMWARE else ["MDR_FIRMWARE"]), *not_in_path("clang", "ld.lld", *NEEDED)]
LOADED = f"DARWINBOOT: ARM64 va=0x{CACHE:X} pa=0x4B004000 args=0x4B070000 entry=0x4B03C000 owned=0x20000000"
LOADER = ["UNIXNU: UniXNU 1 starting", LOADED, "DARWINBOOT: inputs validated; exiting boot services"]
XNU = "Darwin Kernel Version 0.0.0: a made-up kernel, not XNU"
DRIVER = "MdrPeripherals: no touch controller is confirmed"
ROOT_ID = "0A1B2C3D-0000-4000-8000-00000000000F"
DATA_ID = "0A1B2C3D-0000-4000-8000-0000000000DA"
# What the board, XNU and APFS write until a volume is mounted, shortened
MOUNT = ["MdrVirtualStorage: published ios_system, 2048 blocks of 4096 bytes, read-only",
         "Got boot device = IOService:/ArmDTPlatform/virtual-storage@8008000/MdrVirtualStorage/MdrBlockDevice/"
         "IOBlockStorageDriver/Madrid ios_system Media/AppleAPFSContainerScheme/AppleAPFSMedia/AppleAPFSContainer/V@1",
         "BSD root: disk2s1, major 14, minor 4",
         f"handle_mount:893: disk2s1 vol-uuid: {ROOT_ID} block size: 4096 block count: 2048 (unencrypted; "
         "flags: 0x1; features: 8.0.12)",
         "apfs_log_op_with_proc:3279: disk2s1 mount-complete volume V, requested by: kernel_task (pid 0)"]
# And what follows if both volumes are authenticated and there is one for data
LAUNCHD = ["MdrBlockDevice: the volume on device 14,4 is authenticated",
           "handle_mount:893: disk3s1 vol-uuid: 0A1B2C3D-0000-4000-8000-0000000000FF block size: 4096 block count: 1024 "
           "(unencrypted; flags: 0x1; features: 28.0.2)",
           "apfs_log_op_with_proc:3279: disk3s1 mount-complete volume C, requested by: init (pid 1)",
           "MdrBlockDevice: the volume on device 14,5 is authenticated",
           f"handle_mount:893: disk4s1 vol-uuid: {DATA_ID} block size: 4096 block count: 16384 (unencrypted; "
           "flags: 0x1; features: 8.0.2)",
           "apfs_log_op_with_proc:3279: disk4s1 mount-complete volume Data, requested by: init (pid 1)",
           "load_init_program: attempting to load /sbin/launchd",
           "com.apple.xpc.launchd|2027-01-01 00:00:00.000000 <Notice>: Darwin Bootstrapper Version 7.0.0: made up",
           "com.apple.xpc.launchd|2027-01-01 00:00:01.000000 (init-exclavekit) <Notice>: Doing boot task",
           "com.apple.xpc.launchd|2027-01-01 00:00:02.000000 (boot) <Notice>: Early boot complete. Continuing",
           "xpcproxy[30] triggered unnest of range 0x1ee000000->0x1f2000000 of DYLD shared region in VM map 0x1"]
ABORTED = ("panic(cpu 0 caller 0xfffffe0007040000):  initproc exited -- exit reason namespace 2 subcode 0x6 "
           "description: none")
UNSEALED = "panic(cpu 0 caller 0xfffffe0007040000): rootvp not authenticated after mounting @bsd_init.c:1094"
PANIC = "panic(cpu 0 caller 0xfffffe0007040000): made up"


class Judge(unittest.TestCase):
    """The verdict from a log alone."""
    def test_passed(self):
        status, reason = tool.judge([*LOADER, XNU, DRIVER], CACHE)
        self.assertEqual((status, tool.PASSED), (0, 0), reason)
        # The console can put its own text in front of the line.
        self.assertEqual(tool.judge([*LOADER, XNU, f"[    1.0]: {DRIVER}"], CACHE)[0], tool.PASSED)

    def test_not_yet(self):
        """A kernel that started is not enough, and neither is another line of the driver."""
        for lines, reason in (([], "nothing"), (LOADER[:1], "not started"), (LOADER[:2], "not started"),
                              (LOADER, "XNU wrote nothing"), ([*LOADER, XNU], "MdrPeripherals wrote nothing"),
                              ([*LOADER, XNU, "MdrPeripherals: no window"], "something else"),
                              ([*LOADER, XNU, "MdrBattery: no gauge"], "something else"),
                              ([*LOADER, DRIVER], "something else")):
            with self.subTest(lines=lines[-1:]):
                status, text = tool.judge(lines, CACHE)
                self.assertEqual(status, tool.LATE, text)
                self.assertIn(reason, text)

    def test_failed(self):
        good = [*LOADER, XNU, DRIVER]
        for lines, reason in (([*good, PANIC], "panic"), ([*LOADER, XNU, PANIC], "panic"), ([*LOADER, PANIC], "panic"),
                              ([*good, "Synchronous Exception at 0x0000000000000200"], "Synchronous"),
                              (["UNIXNU: menu", "DARWINBOOT: boot refused: Not Found; firmware retained"], "refused"),
                              (["UNIXNU: menu", "ASSERT [DxeCore] Page.c(1): FALSE"], "ASSERT"),
                              ([*good, *LOADER], "started again"), ([*good, *good], "started again"),
                              ([line.replace(f"{CACHE:X}", "FFFFFE0007008000") for line in good], "another|kernel for"),
                              ([line.replace("0x20000000", "0x10000000") for line in good], "got 0x10000000"),
                              ([line.replace("pa=0x4B004000", "pa=0x63004000") for line in good], "window of Mdr")):
            with self.subTest(reason=reason, last=lines[-1]):
                status, text = tool.judge(lines, CACHE)
                self.assertEqual(status, tool.FAILED, text)
                self.assertRegex(text, reason)
        # An ASSERT of the firmware is fatal, the word in the log of a kernel is not.
        self.assertEqual(tool.judge([*LOADER, XNU, "ASSERT is off", DRIVER], CACHE)[0], tool.PASSED)


class Root(unittest.TestCase):
    """The verdict about the volume that has to become the root."""
    def judge(self, *lines, root=ROOT_ID):
        return tool.judge([*LOADER, XNU, DRIVER, *lines], CACHE, root)

    def test_mounted(self):
        for end in ([], [UNSEALED]):
            status, reason = self.judge(*MOUNT, *end)
            self.assertEqual(status, tool.PASSED, reason)
            self.assertEqual("not authenticated" in reason, bool(end))
        self.assertEqual(self.judge(*MOUNT, root=ROOT_ID.lower())[0], tool.PASSED)
        # Without a volume to look for, no panic is expected.
        self.assertEqual(self.judge(*MOUNT, UNSEALED, root=None)[0], tool.FAILED)

    def test_steps(self):
        """Each missing line has its own reason, before the time is over and after a panic."""
        reasons = ["no disk was published", "no volume was selected", "the volume got no device",
                   "the volume was not mounted", "the mount did not finish"]
        for at, reason in enumerate(reasons):
            for lines in (MOUNT[:at], MOUNT[:at] + MOUNT[at + 1:]):
                with self.subTest(reason, lines=len(lines)):
                    self.assertEqual(self.judge(*lines), (tool.LATE, reason))
                    for panic in (UNSEALED, "panic(cpu 0 caller 0xfffffe0007040000): Failed to mount root device"):
                        status, text = self.judge(*lines, panic)
                        self.assertEqual(status, tool.FAILED)
                        self.assertIn(reason, text)
        self.assertEqual(self.judge(*reversed(MOUNT))[0], tool.LATE)

    def test_other_volume(self):
        for old, new in (ROOT_ID, ROOT_ID[:-1] + "E"), ("893: disk2s1", "893: disk2s2"):
            lines = [line.replace(old, new) for line in MOUNT]
            with self.subTest(new):
                self.assertEqual(self.judge(*lines), (tool.LATE, "the volume was not mounted"))
        self.assertEqual(self.judge(*(line.replace("read-only", "writable") for line in MOUNT))[0], tool.LATE)

    def test_panic(self):
        """Any other end is a failure, also after the mount."""
        status, reason = self.judge(*MOUNT, PANIC)
        self.assertEqual(status, tool.FAILED)
        self.assertIn("made up", reason)
        self.assertEqual(tool.judge([*LOADER, XNU, *MOUNT, UNSEALED], CACHE, ROOT_ID)[0], tool.FAILED)

    def test_damage(self):
        """APFS goes on with an older state of the volume if the last one is damaged."""
        status, reason = self.judge("nx_corruption_detected_int:36: disk0 Container corruption detected by obj:1!",
                                    *MOUNT, UNSEALED)
        self.assertEqual((status, reason), (tool.FAILED, "Container corruption detected by obj:1!"))

    def test_launchd(self):
        """Authenticated volumes are not enough, launchd has to start services. No panic is expected then."""
        def judge(*lines):
            return tool.judge([*LOADER, XNU, DRIVER, *lines], CACHE, ROOT_ID, DATA_ID)
        self.assertEqual(judge(*MOUNT, *LAUNCHD), (
            tool.PASSED, "launchd went through its boot tasks with a volume for data and started services"))
        reasons = ["the volume was not authenticated", "SystemOS was not mounted",
                   "the mount of SystemOS did not finish", "SystemOS was not authenticated",
                   "the volume for data was not mounted", "the mount of the volume for data did not finish",
                   "XNU did not load launchd", "launchd wrote nothing", "launchd did not get to its last boot task",
                   "launchd did not finish the early boot", "launchd started no service"]
        for at, reason in enumerate(reasons):
            for lines in (LAUNCHD[:at], LAUNCHD[:at] + LAUNCHD[at + 1:]):
                with self.subTest(reason, lines=len(lines)):
                    self.assertEqual(judge(*MOUNT, *lines), (tool.LATE, reason))
                    for panic in (UNSEALED, ABORTED, PANIC):
                        status, text = judge(*MOUNT, *lines, panic)
                        self.assertEqual(status, tool.FAILED)
                        self.assertIn(reason, text)
        for panic in (UNSEALED, PANIC, ABORTED):
            with self.subTest(panic):
                self.assertEqual(judge(*MOUNT, *LAUNCHD, panic)[0], tool.FAILED)
        self.assertEqual(self.judge(*MOUNT, *LAUNCHD, ABORTED)[0], tool.FAILED)

    def test_other_device(self):
        """The root, SystemOS and the one for data are three volumes, and the first two have to be authenticated."""
        for at, old, new, reason in ((0, "14,4", "14,3", "the volume was not authenticated"),
                                     (0, "is auth", "is not auth", "the volume was not authenticated"),
                                     (3, "14,5", "14,4", "SystemOS was not authenticated"),
                                     (3, "is auth", "is not auth", "SystemOS was not authenticated"),
                                     (1, "disk3s1", "disk2s1", "SystemOS was not mounted"),
                                     (1, "0000000000FF", "0000000000DA", "SystemOS was not mounted"),
                                     (2, "disk3s1", "disk2s1", "the mount of SystemOS did not finish"),
                                     (4, "0000000000DA", "0000000000DB", "the volume for data was not mounted"),
                                     (4, "disk4s1", "disk3s1", "the volume for data was not mounted"),
                                     (5, "disk4s1", "disk3s1", "the mount of the volume for data did not finish")):
            lines = [*MOUNT, *LAUNCHD[:at], LAUNCHD[at].replace(old, new), *LAUNCHD[at + 1:]]
            with self.subTest(reason, new=new):
                self.assertEqual(tool.judge([*LOADER, XNU, DRIVER, *lines], CACHE, ROOT_ID, DATA_ID),
                                 (tool.LATE, reason))

    def test_changed(self):
        """A block that does not match its tree is a failure at any time, also if launchd runs."""
        text = "ios_system does not match its tree, block 7 or one of its digests"
        for data in (None, DATA_ID):
            self.assertEqual(tool.judge([*LOADER, XNU, DRIVER, *MOUNT, *LAUNCHD, f"MdrBlockDevice: {text}",
                                         ABORTED], CACHE, ROOT_ID, data), (tool.FAILED, text))

    def test_authentication(self):
        """The loader gives the roots of the trees to the kernel, and DarwinBoot fills in where the trust caches are."""
        nodes = boot_layout.read_adt(tool.adt(volume=ROOT_ID, trees={"ios_system.tree": bytes(range(40))}, trust=True))
        self.assertEqual(nodes["/chosen"]["ios_system.tree"], bytes(range(40)))
        self.assertEqual(nodes["/chosen/memory-map"]["TrustCache"], bytes(16))
        self.assertNotIn("TrustCache", boot_layout.read_adt(tool.adt(volume=ROOT_ID))["/chosen/memory-map"])
        for name in ("root-matching", "a" * 32):
            with self.subTest(name), self.assertRaisesRegex(ValueError, "cannot be a property"):
                tool.adt(volume=ROOT_ID, trees={name: bytes(40)})

    def test_tree(self):
        """XNU reads the volume to mount from /chosen, as text that ends with a zero byte."""
        chosen = boot_layout.read_adt(tool.adt(volume=ROOT_ID.lower()))["/chosen"]
        self.assertEqual(chosen["root-matching"][-1:], b"\0")
        found = ElementTree.fromstring(chosen["root-matching"][:-1])
        self.assertEqual([item.text for item in found if item.tag != "dict"],
                         ["IOProviderClass", "IOMedia", "IOPropertyMatch"])
        self.assertEqual([item.text for item in found.find("dict")], ["UUID", ROOT_ID])
        self.assertNotIn("root-matching", boot_layout.read_adt(tool.adt())["/chosen"])


class Partial(unittest.TestCase):
    def test_complete(self):
        """An address that is not finished would look like another window."""
        whole = "\r\n".join(LOADER).encode()
        for data, lines in ((whole, 2), (whole + b"\r\n", 3), (whole + b"\r", 3), (b"half", 0), (b"", 0)):
            self.assertEqual([line for line in clean(complete(data)) if line], LOADER[:lines])
        half = LOADED[:-4].encode()
        self.assertEqual(tool.judge(clean(LOADER[0].encode() + b"\r\n" + half), CACHE)[0], tool.FAILED)
        self.assertEqual(tool.judge(clean(complete(LOADER[0].encode() + b"\r\n" + half)), CACHE)[0], tool.LATE)

    def test_wait(self):
        """Machine.wait returns whole lines, too. At the end of the time it takes what is there."""
        machine = Machine.__new__(Machine)
        machine.process = SimpleNamespace(poll=lambda: None)
        with tempfile.TemporaryDirectory() as folder:
            machine.serial = Path(folder) / "serial.log"
            machine.serial.write_bytes(b"B1: START\r\nSTOP: Unable to fi")
            later = Timer(0.5, lambda: machine.serial.write_bytes(b"B1: START\r\nSTOP: Unable to find it\r\n"))
            later.start()
            self.assertEqual(machine.wait("STOP: .+", seconds=10), "STOP: Unable to find it")
            later.join()
            machine.serial.write_bytes(b"STOP: no end")
            self.assertEqual(machine.wait("STOP: .+", seconds=0.3), "STOP: no end")


class Inputs(unittest.TestCase):
    """What is refused before anything starts."""
    @classmethod
    def setUpClass(cls):
        cls.tree = tool.adt()

    def report(self, data=b"kernel", **changes):
        return {"result": "passed", "sha256": sha256(data).hexdigest(), "span": 1 << 20, "virtual_base": hex(CACHE),
                "components": [{"id": "com.apple.kernel"}], **changes}

    def test_report(self):
        self.assertEqual(tool.check_kernel(b"kernel", self.report(), self.tree), CACHE)
        self.assertEqual(tool.check_kernel(b"kernel", self.report(span=tool.MAX_SPAN), self.tree), CACHE)
        for reason, changes in (("passed", {"result": "no-verdict"}), ("another kernel", {"sha256": "0" * 64}),
                                ("this board has", {"span": tool.MAX_SPAN + 1}), ("this board has", {"span": 0}),
                                ("lacks", {"span": None}), ("lacks", {"virtual_base": "x"}),
                                ("lacks", {"components": [{}]})):
            with self.subTest(reason, changes=changes), self.assertRaisesRegex(ValueError, reason):
                tool.check_kernel(b"kernel", self.report(**changes), self.tree)
        with self.assertRaisesRegex(ValueError, "passed"):
            tool.check_kernel(b"kernel", [], self.tree)

    def test_chosen(self):
        """Some components need properties that iBoot writes. A tree without one is refused before the start."""
        nodes = boot_layout.read_adt(self.tree)
        for name, key in (("com.apple.driver.AppleMobileFileIntegrity", "amfi-only-platform-code"),
                          ("com.apple.security.AppleImage4", "crypto-hash-method"),
                          ("com.apple.kernel", "kernel-ctrr-to-be-enabled")):
            report = self.report(components=[{"id": name}])
            chosen = dict(nodes["/chosen"])
            tree = tool.encode({**nodes, "/chosen": chosen})
            self.assertEqual(tool.check_kernel(b"kernel", report, tree), CACHE)
            del chosen[key]
            tree = tool.encode({**nodes, "/chosen": chosen})
            with self.subTest(key), self.assertRaisesRegex(ValueError, f"{name} panics without /chosen/{key}"):
                tool.check_kernel(b"kernel", report, tree)
            self.assertEqual(tool.check_kernel(b"kernel", self.report(components=[{"id": "another"}]), tree), CACHE)

    def test_window(self):
        """Any kernel that DarwinBoot reads leaves the two windows of the driver alone."""
        self.assertEqual([(row.base, row.size) for row in tool.private()],
                         [(0x81c60000, 0x20000), (0x82700000, 0x400000)])
        largest = tool.mebibytes(prelink_check.FILE_LIMIT + tool.TREE) * tool.MIB
        for base in (0xfffffe0007004000, 0xfffffe0008ffc000, 0xfffffe0008000000):
            start = tool.latest(largest, base)
            self.assertEqual((start - base) % tool.BLOCK, 0)
            tool.check_window(start, tool.WINDOW)
        for start in (0x63004000, 0x81c60000, 0x81c7c000, 0x82000000):
            with self.subTest(hex(start)), self.assertRaisesRegex(ValueError, "window of MdrPeripherals"):
                tool.check_window(start, tool.WINDOW)
        # prelink_check.py gets this number with --max-span. It is what the rules of DarwinBoot leave.
        self.assertEqual(tool.MAX_SPAN, 503234560)
        top = boot_layout.image({"source": "test", "base": 0, "size": tool.MAX_SPAN}, tool.TREE, {})[1]
        self.assertEqual(top, tool.WINDOW - boot_layout.BLOCK)
        self.assertLess(len(self.tree), tool.TREE // 2)

    def test_processors(self):
        """All are like the first, which is the only one unless more were asked for."""
        several = boot_layout.read_adt(tool.adt(cpus=3))
        names = [path for path in several if re.fullmatch(r"/cpus/cpu\d", path)]
        self.assertEqual(names, ["/cpus/cpu0", "/cpus/cpu1", "/cpus/cpu2"])
        self.assertEqual([several[path]["reg"] for path in names], [bytes([number, 0, 0, 0]) for number in range(3)])
        self.assertEqual(len({several[path]["timebase-frequency"] for path in names}), 1)
        self.assertNotIn("/cpus/cpu1", boot_layout.read_adt(self.tree))
        self.assertNotIn("pauth", tool.cpu(self.tree))
        self.assertTrue(tool.cpu(self.tree, 3).startswith(tool.cpu(self.tree)))
        command = qemu.command(Path("firmware"), cpus=3)
        self.assertEqual(command[command.index("-smp") + 1], "3")
        with self.assertRaisesRegex(ValueError, "cpu@0"):
            tool.processors("cpus { };", 2)

    def test_memory(self):
        """A larger window starts behind what it must not have, because the volume ends there."""
        behind = max(row.base + row.size for row in tool.reserved())
        for mebibytes in (544, 4096, 16384):
            window = mebibytes * tool.MIB
            with self.subTest(mebibytes), patch.object(tool, "volume", lambda folder, image, size: size), \
                    tempfile.TemporaryDirectory() as folder:
                size = tool.payload(Path(folder), b"", self.tree, "", window=window) * tool.MIB
                self.assertGreaterEqual(tool.INITRD + size, behind)
                start = tool.latest(size, CACHE)
                tool.check_window(start, window, window)
                self.assertLess(start + window, tool.MEMORY[0] + (tool.machine_memory(window) - 512) * tool.MIB)
                with self.assertRaisesRegex(ValueError, "XNU got"):
                    tool.check_window(start, tool.WINDOW, window)
            chosen = boot_layout.read_adt(tool.adt(window=window))["/chosen"]
            self.assertEqual(int.from_bytes(chosen["darwinboot-memory-size"], "little"), window)
        self.assertEqual(tool.machine_memory(tool.WINDOW), tool.MEMORY_MIB)

    def test_phone(self):
        tool.check_phone()
        source = self.enterContext(tempfile.TemporaryDirectory())
        source = Path(source) / "board.dts"
        for text, reason in (('peripherals { status = "okay"; };', "device switched on"),
                             ('charger { status = "okay"; };', "device switched on")):
            source.write_text(f'/include/ "{tool.BOARD_DTS.as_posix()}"\n/ {{ {text} }};\n', "utf8")
            with self.subTest(text), patch.object(tool, "BOARD_DTS", source), \
                    self.assertRaisesRegex(ValueError, reason):
                tool.check_phone()
        with patch.object(tool, "generate", lambda *_: self.tree), self.assertRaisesRegex(ValueError, "our /defaults"):
            tool.check_phone()

    def test_arguments(self):
        for options in ([], ["--report", "r", "--seconds", "0"], ["--report", "r", "--args", "-v"],
                        ["--report", "r", "--args", 'serial=3 "'], ["--report", "r", "--settle", "-1"],
                        ["--report", "r", "--memory", "256"], ["--report", "r", "--memory", "4100"],
                        ["--report", "r", "--cpus", "0"], ["--report", "r", "--cpus", "9"],
                        ["--report", "r", "--disk", "d"], ["--report", "r", "--root", ROOT_ID],
                        ["--report", "r", "--disk", "d", "--root", "x"], ["--report", "r", "--roots", "f"],
                        ["--report", "r", "--trust-cache", "f"], ["--report", "r", "--data", "f"],
                        ["--report", "r", "--disk", "d", "--root", ROOT_ID, "--roots", "f"],
                        ["--report", "r", "--disk", "d", "--root", ROOT_ID, "--data", "f"]):
            with self.subTest(options), patch.object(sys, "argv", ["kernel_boot.py", "kernel", *options]), \
                    redirect_stderr(StringIO()), self.assertRaises(SystemExit) as stopped:
                tool.main()
            self.assertEqual(stopped.exception.code, 2)

    def test_missing(self):
        out = StringIO()
        argv = ["kernel_boot.py", "no-kernel", "--report", "no-report", "--firmware", "no-firmware"]
        with patch.object(sys, "argv", argv), patch.object(shutil, "which", lambda name: name), redirect_stdout(out):
            self.assertEqual(tool.main(), tool.NOT_STARTED)
        self.assertIn("K5: not started: no-firmware is missing", out.getvalue())


@unittest.skipIf(MISSING, f"missing: {', '.join(MISSING)}")
class Boot(unittest.TestCase):
    """The whole way: emit_prelink.py, prelink_check.py, the payload, UEFI, DarwinBoot and the verdict."""
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(temp.cleanup)
        cls.folder = Path(temp.name)
        done = prelink(cls.folder)
        assert not done.returncode, done.stderr
        code = cls.folder / "kernel.bin"
        subprocess.run(["clang", "--target=aarch64-none-elf", f"-DTIMEBASE={tool.timebase(tool.adt())}", "-c",
                        ROOT / "tests/virtual_board/kernel.S", "-o", code.with_suffix(".o")], check=True)
        subprocess.run(["ld.lld", "-T", ROOT / "tests/handoff/guest.ld", "--oformat=binary", code.with_suffix(".o"),
                        "-o", code], check=True)
        cls.code = code.read_bytes()

    def kernel(self, text):
        """The prelinked kernel with a program that writes this text."""
        data, name = bytearray((self.folder / "kernel.macho").read_bytes()), "com.apple.kernel"
        rows = prelink_check.segments(prelink_check.image_at(
            bytes(data), prelink_check.image_at(bytes(data), 0, prelink_check.MH_FILESET).entries[name][1],
            prelink_check.MH_EXECUTE), name)
        at = next(row.fileoff for row in rows if row.segment == "__TEXT_EXEC")
        code = self.code + text.encode() + b"\0"
        self.assertLess(len(code), P)
        data[at:at + len(code)] = code
        return bytes(data)

    def boot(self, text, *options, seconds=20, settle=2):
        """Start a kernel that writes this text. Returns the exit status and the output of the command."""
        data = self.kernel(text)
        kernel, record, report = (self.folder / name for name in ("made-up.macho", "made-up.json", "report.json"))
        kernel.write_bytes(data)
        record.write_text(json.dumps({**json.loads((self.folder / "kernel.json").read_text("utf8")),
                                      "candidate_sha256": sha256(data).hexdigest()}), "utf8")
        with report.open("w") as file:
            subprocess.run([sys.executable, ROOT / "tools/prelink_check.py", kernel, "--root", ALPHA, "--max-span",
                            str(tool.MAX_SPAN), "K5"], check=True, stdout=file, stderr=subprocess.DEVNULL)
        done = subprocess.run([sys.executable, ROOT / "tools/kernel_boot.py", kernel, "--report", report, "--firmware",
                               FIRMWARE, "--seconds", str(seconds), "--settle", str(settle), *options], text=True,
                              capture_output=True, timeout=seconds + settle + 60)
        self.assertEqual(done.stderr, "")
        return done.returncode, done.stdout

    def test_passed(self):
        picture = self.folder / "screen.png"
        status, out = self.boot(f"{XNU}\r\nserialno=MADEUP12345\r\n::error::made up\r\n{DRIVER}\r\n",
                                "--picture", picture)
        self.assertEqual(status, tool.PASSED, out)
        self.assertIn(f"| {DRIVER}\n", out)
        self.assertIn('"stage": "board"', out)
        self.assertRegex(out, rf"(?m)^\| DARWINBOOT: command line: {re.escape(tool.ARGUMENTS)}$")
        self.assertRegex(out.splitlines()[-1], "^K5: passed: ")
        # What the evidence has to name
        self.assertRegex(out, r"(?m)^K5: QEMU \d+\.\d+\.\d+, firmware [0-9a-f]{64}$")
        self.assertRegex(out, rf"(?m)^K5: kernel [0-9a-f]{{64}}, \d+ bytes, arguments {re.escape(tool.ARGUMENTS)}$")
        # The QEMU of tools/boot_tools.py cannot write pictures, and that is no failure
        self.assertRegex(out, r"(?m)^K5: (the screen is in |no picture of the screen: )")
        self.assertEqual(picture.is_file() and picture.read_bytes()[:4] == b"\x89PNG", "K5: the screen is in" in out)
        # Nothing that identifies a phone, and no line that the runner of a workflow would obey
        self.assertNotIn("MADEUP12345", out)
        self.assertNotRegex(out, r"(?m)^::")

    def test_root(self):
        """The machine gets the disk and cannot write it. The expected panic ends the run."""
        disk = self.folder / "disk.img"
        disk.write_bytes(bytes(1 << 20))
        disk.chmod(0o444)
        text = "\r\n".join([XNU, DRIVER, *MOUNT, UNSEALED, "\1\1the end"]) + "\r\n"
        status, out = self.boot(text, "--disk", disk, "--root", ROOT_ID, settle=300)
        self.assertEqual(status, tool.PASSED, out)
        self.assertIn("| the end\n", out)
        self.assertRegex(out.splitlines()[-1], "^K5: passed: XNU mounted the volume, and refused")
        self.assertNotIn(ROOT_ID, out)
        status, out = self.boot(text.replace(MOUNT[4], ""), "--disk", disk, "--root", ROOT_ID)
        self.assertEqual(status, tool.FAILED, out)
        self.assertRegex(out.splitlines()[-1], "the mount did not finish")

    def test_launchd(self):
        """With the roots of the trees, launchd has to start. DarwinBoot gives the trust caches to the kernel."""
        disk, roots, trust, data = (self.folder / name for name in ("disk.img", "roots.json", "trust.bundle", "data"))
        disk.write_bytes(bytes(1 << 20))
        data.write_bytes(bytes(1 << 20))
        roots.write_text(json.dumps({"ios_system.tree": "00" * 40}), "utf8")
        # One trust cache of version 2 with one entry
        trust.write_bytes(struct.pack("<3I16xI20s4B", 1, 8, 2, 1, b"made up", 2, 0, 0, 0))
        options = "--disk", disk, "--root", ROOT_ID, "--roots", roots, "--trust-cache", trust, "--data", data
        text = "\r\n".join([XNU, DRIVER, *MOUNT, *LAUNCHD]) + "\r\n"
        text = text.replace(DATA_ID, str(tool.identity()).upper())
        status, out = self.boot(text, *options)
        self.assertEqual(status, tool.PASSED, out)
        self.assertRegex(out.splitlines()[-1], "^K5: passed: launchd went through .* and started services$")
        ended = f"{text}{ABORTED}\r\n\1\1the end\r\n"
        status, out = self.boot(ended, *options, settle=300)
        self.assertEqual(status, tool.FAILED, out)
        self.assertIn("| the end\n", out)
        self.assertRegex(out.splitlines()[-1], "initproc exited")
        status, out = self.boot(ended.replace(LAUNCHD[3], ""), *options)
        self.assertEqual(status, tool.FAILED, out)
        self.assertRegex(out.splitlines()[-1], "SystemOS was not authenticated")
        trust.write_bytes(trust.read_bytes()[:-1])
        status, out = self.boot(text, *options)
        self.assertEqual(status, tool.FAILED, out)
        self.assertRegex(out.splitlines()[-1], "DARWINBOOT: boot refused: Compromised Data")

    def test_slow_line(self):
        """The log is read while the kernel writes. Half a line is no verdict, and the whole line is the reason."""
        status, out = self.boot(f"{XNU}\r\n{PANIC[:-4]}\1\1{PANIC[-4:]}\r\n")
        self.assertEqual(status, tool.FAILED, out)
        self.assertIn(f"K5: failed: {PANIC} (after", out)

    def test_large_kernel(self):
        """A file as long as the one that K4 expects. Nothing but its length differs."""
        data = self.kernel(f"{XNU}\r\n{DRIVER}\r\n") + bytes(110 * tool.MIB)
        with redirect_stdout(StringIO()):
            lines, verdict = tool.start(data, tool.adt(), Path(FIRMWARE), NATIVE, tool.ARGUMENTS, 60, 0)
        self.assertEqual(verdict[0], tool.PASSED, verdict[1])

    def test_other_clock(self):
        """XNU would measure time wrongly, or panic before its first line. Nothing is decided about such a start."""
        with patch.object(tool, "cpu", lambda tree: "max"), \
                self.assertRaisesRegex(ValueError, "the CPU has 1000000000 Hz, the device tree 19200000 Hz"):
            tool.start(self.kernel(""), tool.adt(), Path(FIRMWARE), NATIVE, tool.ARGUMENTS, 5, 0)

    def test_panic(self):
        """Also when it comes after the line of the driver. The rest of the panic is in the log."""
        for text in (f"{XNU}\r\n{PANIC}\r\n\1\1the end\r\n", f"{XNU}\r\n{DRIVER}\r\n\1{PANIC}\r\n\1\1the end\r\n"):
            status, out = self.boot(text, settle=5)
            self.assertEqual(status, tool.FAILED, out)
            self.assertIn("| the end\n", out)
            self.assertRegex(out.splitlines()[-1], r"^K5: failed: panic\(cpu 0 caller 0xfffffe0007040000\): made up")

    def test_no_driver(self):
        status, out = self.boot(f"{XNU}\r\n", seconds=20)
        self.assertEqual(status, tool.LATE, out)
        self.assertRegex(out.splitlines()[-1], r"^K5: failed: 20 seconds are over: XNU started, but MdrPeripherals "
                                               r"wrote nothing \(stage kernel\)$")

    def test_silent_kernel(self):
        status, out = self.boot("", seconds=20)
        self.assertEqual(status, tool.LATE, out)
        self.assertRegex(out.splitlines()[-1], r"20 seconds are over: .*XNU wrote nothing \(stage handoff\)$")

    def test_restart(self):
        status, out = self.boot(f"{XNU}\r\n\2")
        self.assertEqual(status, tool.FAILED, out)
        self.assertRegex(out.splitlines()[-1], r"^K5: failed: the machine ended, guest-reset\.")


if __name__ == "__main__":
    unittest.main()
