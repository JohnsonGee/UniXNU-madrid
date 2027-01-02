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
import subprocess
import sys
import tempfile
from threading import Timer
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from prelink_fixture import ALPHA, CACHE, NATIVE, P, prelink
from sequence import not_in_path
from test_firmware import FIRMWARE, NEEDED
import boot_layout
from boot_log import clean
import kernel_boot as tool
import prelink_check
from qemu import Machine, complete
from tree import ROOT

MISSING = [*([] if FIRMWARE else ["MDR_FIRMWARE"]), *not_in_path("clang", "ld.lld", *NEEDED)]
LOADED = f"DARWINBOOT: ARM64 va=0x{CACHE:X} pa=0x4B004000 args=0x4B070000 entry=0x4B03C000 owned=0x20000000"
LOADER = ["UNIXNU: UniXNU 1 starting", LOADED, "DARWINBOOT: inputs validated; exiting boot services"]
XNU = "Darwin Kernel Version 0.0.0: a made-up kernel, not XNU"
DRIVER = "MdrPeripherals: no touch controller is confirmed"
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
                        ["--report", "r", "--args", 'serial=3 "'], ["--report", "r", "--settle", "-1"]):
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

    def boot(self, text, seconds=20, settle=2):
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
                               FIRMWARE, "--seconds", str(seconds), "--settle", str(settle)], text=True,
                              capture_output=True, timeout=seconds + settle + 60)
        self.assertEqual(done.stderr, "")
        return done.returncode, done.stdout

    def test_passed(self):
        status, out = self.boot(f"{XNU}\r\nserialno=MADEUP12345\r\n::error::made up\r\n{DRIVER}\r\n")
        self.assertEqual(status, tool.PASSED, out)
        self.assertIn(f"| {DRIVER}\n", out)
        self.assertIn('"stage": "board"', out)
        self.assertRegex(out, rf"(?m)^\| DARWINBOOT: command line: {re.escape(tool.ARGUMENTS)}$")
        self.assertRegex(out.splitlines()[-1], "^K5: passed: ")
        # What the evidence has to name
        self.assertRegex(out, r"(?m)^K5: QEMU \d+\.\d+\.\d+, firmware [0-9a-f]{64}$")
        self.assertRegex(out, rf"(?m)^K5: kernel [0-9a-f]{{64}}, \d+ bytes, arguments {re.escape(tool.ARGUMENTS)}$")
        # Nothing that identifies a phone, and no line that the runner of a workflow would obey
        self.assertNotIn("MADEUP12345", out)
        self.assertNotRegex(out, r"(?m)^::")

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
