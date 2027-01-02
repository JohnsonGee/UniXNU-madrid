# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Made-up logs of the boot chain: stopped at every stage, repeated, damaged, and with made-up identifiers."""
import json
from pathlib import Path
import random
import struct
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import boot_log
from boot_log import boots, clean, redact, unroll

MENU = ["UNIXNU: UniXNU 0.1.0 starting as firmware boot option", r"UNIXNU: config: loaded \EFI\UniXNU\unixnu.toml",
        "DARWINBOOT: loader v2 installed EL1", "UNIXNU: menu: shown 2 entries, default 0"]
LOADER = ["DARWINBOOT: ARM64 va=0xfffffff007004000 pa=0x880000000 args=0x88f000000 entry=0x880010000 owned=0x10000000",
          "DARWINBOOT: command line: serial=3 -v debug=0x14e"]
HANDOFF = ["DARWINBOOT: inputs validated; exiting boot services"]
VERSION = "Darwin Kernel Version 27.0.0: Thu Jan  1 00:00:00 UTC 2027; madrid:build/DEVELOPMENT_ARM64E"
KERNEL = [VERSION, "vm_page_bootstrap: 1000 free pages"]
BOARD = ["MdrPeripherals: no touch controller is confirmed"]
PANIC = ["panic(cpu 2 caller 0xfffffff0072c8a3c): no platform driver", "Kernel version:", VERSION,
         "Kernel UUID: 01234567-89AB-CDEF-0123-456789ABCDEF"]
CHAIN = (("menu", MENU), ("loader", LOADER), ("handoff", HANDOFF), ("kernel", KERNEL), ("board", BOARD))
# What is only in the memory of the phone: the first line of its firmware and the early stages of XNU
FIRMWARE = ["MADRID: image 0xC7880000-0xCA000000, device tree 0xD7000000, own memory 0xCA000000, EL1"]
EARLY = [(f"XNU {name}", [f"MADRID: XNU {name}"])
         for name in ("entry", "mmu", "fixups", "thread", "cpu", "tables", "memory")]
PHONE = (("firmware", FIRMWARE), *CHAIN[:3], *EARLY, *CHAIN[3:])


def read(lines):
    return boots(redact(clean("\n".join(lines).encode())))


class Stages(unittest.TestCase):
    def test_finds_the_stage_where_each_boot_stopped(self):
        log = []
        for stage, lines in CHAIN:
            log += lines
            boot, = read(log)
            self.assertEqual(boot.stage, stage)
            self.assertEqual(log[boot.stage_line - 1], lines[0])
            self.assertEqual((boot.first_line, boot.last_line, boot.failure), (1, len(log), ""))
        self.assertEqual(boot.kernel, VERSION)

    def test_phone(self):
        """The log in memory has more stages, and a boot can also end before the menu."""
        log = []
        for stage, lines in PHONE:
            log += lines
            boot, = read(log)
            self.assertEqual((boot.stage, log[boot.stage_line - 1]), (stage, lines[0]))
            first, second = read(log + FIRMWARE + MENU)
            self.assertEqual((first.stage, second.stage, second.first_line), (stage, "menu", len(log) + 1))
        stopped = "MADRID: stopped: exception in the kernel, esr 0x0000000002000000, pc 0xfffffff007123456, far 0x0"
        boot, = read(FIRMWARE + MENU + LOADER + HANDOFF + EARLY[0][1] + EARLY[1][1] + [stopped])
        self.assertEqual((boot.stage, boot.failure), ("XNU mmu", stopped))
        # Without firmware that writes to the same place
        early = [line for _, lines in EARLY for line in lines]
        for cut in range(1, len(early) + 1):
            self.assertEqual([boot.stage for boot in read(early[:cut] + early)], [EARLY[cut - 1][0], EARLY[-1][0]])
        self.assertEqual(read(["MADRID: XNU other", "MADRID: XNU entry2"]), [])

    def test_keeps_boots_apart(self):
        whole = [line for _, lines in CHAIN for line in lines]
        for cut in range(1, len(whole) + 1):
            # The line that announces the menu can be lost.
            for again in (whole[:cut], whole[1:cut] or whole[:cut]):
                first, second = read(whole + again)
                self.assertEqual((first.stage, first.last_line), ("board", len(whole)))
                self.assertEqual(second.first_line, len(whole) + 1)
                self.assertEqual(second.stage, read(whole[:cut])[0].stage)
        # A log that only the kernel writes
        self.assertEqual([boot.stage for boot in read(KERNEL + BOARD + KERNEL)], ["board", "kernel"])

    def test_a_refused_kernel_returns_to_the_menu_of_the_same_boot(self):
        refused = "DARWINBOOT: boot refused: Compromised Data; firmware retained"
        boot, = read(MENU + LOADER + [refused, "UNIXNU: menu: shown 2 entries, default 0"])
        self.assertEqual((boot.stage, boot.failure, boot.failure_line), ("loader", refused, 7))

    def test_reports_the_first_failure(self):
        log = MENU + LOADER + HANDOFF + KERNEL + PANIC + ["panic(cpu 0 caller 0xfffffff007000000): again"]
        boot, = read(log)
        self.assertEqual((boot.stage, boot.failure, boot.kernel), ("kernel", PANIC[0], VERSION))
        crash = "Synchronous Exception at 0x00000000A7123456"
        first, second = read(MENU + [crash] + MENU)
        self.assertEqual((first.stage, first.failure, second.failure), ("menu", crash, ""))
        # Before XNU has a serial port a panic is short, and only the log in memory has it.
        early = "panic: preemption disable timeout exceeded: 48.138 ms >= 6.250 ms"
        boot, = read(HANDOFF + [early, "Kernel panicked very early before serial init, spinning forever..."])
        self.assertEqual((boot.stage, boot.failure), ("handoff", early))
        # The end of a log whose beginning is lost
        boot, = read(PANIC)
        self.assertEqual((boot.stage, boot.failure), ("none", PANIC[0]))

    def test_other_text_is_no_boot(self):
        self.assertEqual(read(["", "hello", "Darwin Kernel Version", "panic later"]), [])


class Damage(unittest.TestCase):
    def test_strange_bytes_do_not_hide_a_stage(self):
        data = b"\xff\xfe\0" + "\r\n".join(MENU).encode() + b"\r\x1b[31mDARWINBOOT: \x1b[0mARM64\0 va=0x0\n\x80\x81"
        boot, = boots(redact(clean(data)))
        self.assertEqual(boot.stage, "loader")
        self.assertTrue(all(ord(c) >= 32 or c == "\t" for line in clean(bytes(range(256)) * 3) for c in line))

    def test_random_damage(self):
        chance = random.Random(8975)
        whole = "\n".join(line for _, lines in CHAIN for line in lines + PANIC).encode()
        for _ in range(300):
            data = bytearray(whole)
            for _ in range(chance.randrange(40)):
                data[chance.randrange(len(data))] = chance.randrange(256)
            del data[chance.randrange(len(data)):]
            lines = redact(clean(bytes(data)))
            for boot in boots(lines):
                self.assertTrue(1 <= boot.first_line <= boot.last_line <= len(lines))
                self.assertLessEqual(boot.stage_line, boot.last_line)

    def test_copy_of_the_memory(self):
        """The ring of ramoops, whole, full and with every kind of wrong head"""
        def ring(after, size, text, magic=boot_log.MAGIC):
            return struct.pack("<3I", magic, after, size) + text

        text = bytes(range(1, 101))
        self.assertEqual(unroll(ring(40, 40, text)), (text[:40], True))
        self.assertEqual(unroll(ring(40, 100, text)), (text[40:] + text[:40], True))
        self.assertEqual(unroll(ring(0, 0, text)), (b"", True))
        # Stopped in the middle of a line: the firmware counts the bytes first.
        self.assertEqual(unroll(ring(30, 40, text)), (text[:40], True))
        for after, size in ((41, 40), (0, 101), (101, 100), (0xffffffff, 100), (0, 0xffffffff), (0x80000000, 0x80000000)):
            self.assertEqual(unroll(ring(after, size, text)), (text, False))
        for data in (b"", b"DBG", b"DBGC", ring(1, 2, b"")[:11], ring(40, 40, text, magic=1), text):
            self.assertEqual(unroll(data), (data, True))
        # The copies that Xiaomi's Android keeps have a line of their own in front.
        for line in (b"Dump occured at 2027-01-02 12:00:00\n", b"Dump occurred at 1\r\n"):
            self.assertEqual(unroll(line + ring(40, 100, text)), (text[40:] + text[:40], True))
            self.assertEqual(unroll(line + text), (line + text, True))
            self.assertEqual(unroll(line * 2 + ring(40, 100, text)), (line * 2 + ring(40, 100, text), True))
        chance = random.Random(18)
        for _ in range(2000):
            data = ring(chance.choice((chance.randrange(110), chance.randrange(1 << 32))),
                        chance.choice((chance.randrange(110), chance.randrange(1 << 32))), text[:chance.randrange(101)])
            found, whole = unroll(data)
            self.assertLessEqual(len(found), len(data) - 12)
            self.assertTrue(whole or found == data[12:])

    def test_a_large_log_has_limits(self):
        with self.assertRaisesRegex(ValueError, "more than 64 MiB"):
            clean(bytes(boot_log.LARGEST + 1))
        begin = time.monotonic()
        for line in ("serial" * 50000, "a.b-c:" * 50000, "0:" * 150000, "1.1." * 75000, '="' * 150000, "a@a." * 75000):
            redact([line])
        self.assertLess(time.monotonic() - begin, 20)


class Identifiers(unittest.TestCase):
    SECRET = {
        "androidboot.serialno=1a2b3c4d5e": "1a2b3c4d5e",
        'androidboot.serialno = "9f8e7d6c"': "9f8e7d6c",
        "usb: iSerialNumber: MADRID0001": "MADRID0001",
        "ufs serial number: 55AA77CC99": "55AA77CC99",
        "androidboot.cpuid=0x1122334455": "1122334455",
        "imei1=490154203237518": "490154203237518",
        "modem 490154203237518 ready": "490154203237518",
        "sim 8986012345678901234 found": "8986012345678901234",
        "ECID: 0x1A2B3C4D5E6F": "1A2B3C4D5E6F",
        "wifimacaddr=a1b2c3d4e5f6": "a1b2c3d4e5f6",
        "en0 address 02:11:22:33:44:55": "02:11:22:33:44:55",
        "bt 02-11-22-33-44-56 up": "02-11-22-33-44-56",
        "fe80::11:22ff:fe33:4455%en0": "fe80::11:22ff:fe33:4455",
        "address 192.168.31.7": "192.168.31.7",
        "volume 6B29FC40-CA47-1067-B31D-00DD010662DA": "6B29FC40",
        "account someone@example.com": "someone@example.com",
        "ssid: The Smith Family": "Smith",
    }

    def test_hides_every_form(self):
        for line, secret in self.SECRET.items():
            with self.subTest(line):
                text, = redact([line])
                self.assertNotIn(secret.lower(), text.lower())
                self.assertRegex(text, r"<[a-z]+-1>")

    def test_hides_a_value_where_nothing_names_it(self):
        lines = redact(["fastboot 1a2b3c4d5e", "usb-1A2B3C4D5E-0", "serialno=1a2b3c4d5e", "serialno=ffeeddcc"])
        self.assertEqual(lines, ["fastboot <serialno-1>", "usb-<serialno-1>-0", "serialno=<serialno-1>",
                                 "serialno=<serialno-2>"])

    def test_keeps_what_a_developer_needs(self):
        for line in [*MENU, *LOADER, *HANDOFF, *KERNEL, *BOARD, *PANIC, "chip id: 0x8975", "12:34:56 xnu-12377.121.6",
                     "Kernel slide: 0x0000000012345678", "touch: 9926N 05:80:ff:41"]:
            self.assertEqual(redact([line]), [line])
        # A strange value must not remove the lines that mark a stage.
        boot, = read(["device id: Darwin", *KERNEL])
        self.assertEqual(boot.stage, "kernel")

    def test_export(self):
        with tempfile.TemporaryDirectory() as name:
            log, out = Path(name) / "serial.log", Path(name) / "public.log"
            secrets = list(self.SECRET)
            log.write_bytes("\n".join([*MENU, *LOADER, *secrets, "x" * 5000 + " serialno=1a2b3c4d5e",
                                       "DARWINBOOT: boot refused: serialno=1a2b3c4d5e"]).encode())
            command = [sys.executable, boot_log.__file__, log, "--export", out]
            done = subprocess.run(command, capture_output=True, text=True, encoding="utf8")
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual(json.loads(done.stdout)[0]["stage"], "loader")
            text = out.read_text("utf8")
            for secret in self.SECRET.values():
                self.assertNotIn(secret.lower(), (text + done.stdout).lower())
            self.assertEqual(len(text.splitlines()), len(MENU + LOADER + secrets) + 2)
            self.assertLess(max(map(len, text.splitlines())), 2100)
            # An existing file stays, and a log without a boot is a failure.
            self.assertEqual(subprocess.run(command, capture_output=True).returncode, 1)
            self.assertEqual(out.read_text("utf8"), text)
            log.write_text("nothing")
            self.assertEqual(subprocess.run(command[:3], capture_output=True).returncode, 1)


if __name__ == "__main__":
    unittest.main()
