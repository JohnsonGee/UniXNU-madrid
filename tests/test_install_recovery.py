# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Lend the recovery partition and put it back with package/install/Recovery.c, with losses of power at every write.

tools/install_power.py does the same with the whole program on a real kernel.
"""
import ctypes
from ctypes import POINTER, c_bool, c_char, c_char_p, c_int, c_size_t, c_uint64, c_void_p
import os
from pathlib import Path
import random
import shutil
import struct
import sys
import tempfile
import unittest

from sequence import ROOT
from storage_fixture import Cached, contents, entry, load, table

BLOCK, MIB = 4096, 1 << 20
GOOD, REFUSED, STUCK = 0, 1, 4
PLACES = {"recovery_a": (40, 551), "recovery_b": (600, 1111)}
SIGNATURE = MIB + 105 * BLOCK                     # where the stock image has it
PASS = b"MDRPASS1" + bytes(range(96))


class Flash(Cached):
    """Takes no more writes after the power was cut. The program notices and tries to put the partition back."""

    def _write(self, *arguments):
        return not (self.cut and self.count >= self.cut) and super()._write(*arguments)


@unittest.skipUnless(sys.platform == "linux", "the program is for Android")
class Recovery(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        names = ["test_start", "test_lend", "test_restore", "test_seal", "test_fits"]
        cls.code = code = load(temp.name, ["StorageDisk", "../install/Recovery", "../install/Transfer",
                                           "../../tests/install_recovery"], names)
        code.test_start.argtypes, code.test_start.restype = [c_void_p, c_int], None
        code.test_lend.argtypes = [c_char, c_char_p, c_char_p, c_size_t]
        code.test_seal.argtypes, code.test_seal.restype = [c_char_p], c_bool
        code.test_fits.argtypes, code.test_fits.restype = [c_char, c_uint64, c_uint64], c_bool

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.folder, self.image = self.home / "unixnu", self.home / "image"
        self.image.write_bytes(random.Random(1).randbytes(50000))
        self.map = b"MDRFILE2" + random.Random(2).randbytes(3 * BLOCK)
        self.fresh = contents(table([entry(name, *place) for name, place in PLACES.items()], 1200), BLOCK, 11)
        footer = struct.pack(">4sIIQQQ28x", b"AVBf", 1, 0, SIGNATURE, SIGNATURE, BLOCK)
        for first, last in PLACES.values():
            self.fresh[(last + 1) * BLOCK - 64:(last + 1) * BLOCK] = footer
        self.fresh = bytes(self.fresh)
        # The entry as docs/install.md describes it. Everything else in the partition stays.
        entry_ = bytearray(self.part(self.fresh, "b"))
        for at, data in ((0, self.image.read_bytes()), (MIB, bytes(BLOCK)), (MIB + BLOCK, self.map)):
            data = data.ljust(-(-len(data) // BLOCK) * BLOCK, b"\0")
            entry_[at:at + len(data)] = data
        self.entry = bytes(entry_)
        self.folder.mkdir()
        self.said = ""
        self.start()

    def start(self, data=None, cut=None):
        self.data = bytearray(self.fresh if data is None else data)
        self.device = Flash(self.code, {4: (self.data, BLOCK)}, cut)
        if hasattr(self, "opened"):
            os.close(self.opened)
        else:
            self.addCleanup(lambda: os.close(self.opened))
        self.opened = os.open(self.folder, os.O_RDONLY)
        self.code.test_start(self.device.queue, self.opened)

    def part(self, data, slot):
        first, last = PLACES[f"recovery_{slot}"]
        return bytes(data[first * BLOCK:(last + 1) * BLOCK])

    def quiet(self, call, *arguments):
        """Call the program. What it says is in said."""
        sys.stdout.flush()
        kept, words = os.dup(1), os.open(self.home / "said", os.O_RDWR | os.O_CREAT | os.O_TRUNC)
        os.dup2(words, 1)
        try:
            return call(*arguments)
        finally:
            ctypes.CDLL(None).fflush(None)
            os.dup2(kept, 1)
            os.close(kept), os.close(words)
            self.said = (self.home / "said").read_text("utf8")

    def lend(self, slot=b"b", image=None, described=None):
        described = described or self.map
        return self.quiet(self.code.test_lend, slot, str(image or self.image).encode(), described, len(described))

    def restore(self):
        return self.quiet(self.code.test_restore)

    def files(self):
        return sorted(path.name for path in self.folder.iterdir())

    def assert_stock(self):
        self.assertEqual(bytes(self.data), self.fresh)
        self.assertEqual(self.files(), [])

    def test_lend(self):
        for slot in "ab":
            with self.subTest(slot=slot):
                self.start()
                self.assertEqual(self.lend(slot.encode()), GOOD, self.said)
                other = "ab".replace(slot, "")
                self.assertEqual(self.part(self.data, other), self.part(self.fresh, other))
                if slot == "b":
                    self.assertEqual(self.part(self.data, slot), self.entry)
                self.assertEqual(self.files(), ["entry.img", f"recovery_{slot}.img"])
                self.assertEqual((self.folder / f"recovery_{slot}.img").read_bytes(), self.part(self.fresh, slot))
                self.assertTrue(self.code.test_seal(PASS))
                place = (PLACES[f"recovery_{slot}"][0] + 256) * BLOCK
                self.assertEqual(self.data[place:place + BLOCK], PASS.ljust(BLOCK, b"\0"))
                self.assertEqual(self.restore(), GOOD)
                self.assertIn(f"recovery_{slot}: was restored", self.said)
                self.assert_stock()
                count = self.device.count
                self.assertEqual((self.restore(), self.said, self.device.count), (GOOD, "", count))

    def test_power_cuts(self):
        """The power goes at every write, when the partition is lent and when it is put back."""
        cut, lent = 0, None
        while lent != GOOD:
            cut += 1
            self.start(cut=cut)
            lent = self.lend()
            if lent == GOOD:
                break
            # The program cannot put anything back without power.
            self.assertEqual(lent, STUCK)
            self.device.lose(4, random.Random(cut))
            self.start(self.data)
            self.assertEqual(self.restore(), GOOD, self.said)
            self.assert_stock()
        self.assertGreater(cut, 15)
        self.device.cut = None
        self.assertTrue(self.code.test_seal(PASS))
        full = bytes(self.data)
        kept = self.home / "kept"
        shutil.copytree(self.folder, kept)
        for cut in range(1, 100):
            shutil.rmtree(self.folder)
            shutil.copytree(kept, self.folder)
            self.start(full, cut)
            result = self.restore()
            if result == GOOD:
                break
            self.device.lose(4, random.Random(cut))
            self.start(self.data)
            self.assertEqual(self.restore(), GOOD, self.said)
            self.assert_stock()
        self.assert_stock()
        self.assertGreater(cut, 15)

    def test_others(self):
        """What another program wrote is not written over."""
        place = PLACES["recovery_b"][0] * BLOCK
        for at, data in ((300 * BLOCK, b"another"), (3, b"?"), (256 * BLOCK, b"MDRPASS1" + bytes(200) + b"more"),
                         (257 * BLOCK, PASS)):
            self.start()
            self.assertEqual(self.lend(), GOOD)
            self.data[place + at:place + at + len(data)] = data
            before = bytes(self.data)
            self.assertEqual(self.restore(), GOOD)
            self.assertIn("written by another program", self.said)
            self.assertEqual((bytes(self.data), self.files()), (before, ["recovery.old"]))
            self.assertEqual((self.folder / "recovery.old").read_bytes(), self.part(self.fresh, "b"))
        # Without the copy of the entry nobody knows whose blocks they are.
        self.start()
        self.assertEqual(self.lend(), GOOD)
        (self.folder / "entry.img").unlink()
        before = bytes(self.data)
        self.assertEqual(self.restore(), STUCK)
        self.assertEqual((bytes(self.data), self.files()), (before, ["recovery.old", "recovery_b.img"]))
        # An entry without a copy of what was there before does not become that copy.
        (self.folder / "recovery_b.img").unlink()
        self.assertEqual(self.lend(), REFUSED)
        self.assertEqual((bytes(self.data), self.files()), (before, ["recovery.old"]))

    def test_copies(self):
        """Nothing is written to the partition if the copies cannot be made or are not what they should be."""
        self.assertEqual(self.lend(image=self.home / "nothing"), REFUSED)
        self.assert_stock()
        (self.folder / "entry.img.new").mkdir()
        self.assertEqual(self.lend(), STUCK)
        self.assertEqual((bytes(self.data), self.files()), (self.fresh, ["entry.img.new"]))
        (self.folder / "entry.img.new").rmdir()
        # What is left if the power goes while the copies are made
        for name in ("entry.img.new", "recovery_b.img.new", "entry.img", "recovery_a.img.new"):
            (self.folder / name).write_bytes(b"part")
        self.assertEqual(self.restore(), GOOD)
        self.assert_stock()
        self.assertEqual(self.lend(), GOOD)
        for change in (lambda path: path.write_bytes(path.read_bytes()[:-1]), lambda path: path.write_bytes(b"")):
            change(self.folder / "recovery_b.img")
            before = bytes(self.data)
            self.assertEqual(self.restore(), STUCK)
            self.assertEqual(bytes(self.data), before)

    def test_room(self):
        """The image and the record end before the signature that the boot program looks for."""
        for image, record, fits in ((1, BLOCK, True), (0, BLOCK, False), (MIB, 100 * BLOCK, True),
                                    (1, 105 * BLOCK, True), (MIB, 105 * BLOCK, True), (MIB, 106 * BLOCK, False),
                                    (MIB + 1, BLOCK, False), (2**64 - 1, BLOCK, False)):
            self.assertEqual(self.code.test_fits(b"b", image, record), fits, (image, record))
        self.assertEqual(self.lend(described=b"MDRFILE2" * (104 * 512)), GOOD)
        self.start()
        self.assertEqual(self.lend(described=b"MDRFILE2" * (104 * 512 + 1)), REFUSED)
        self.assertEqual(bytes(self.data), self.fresh)
        # Without a signature the whole partition can be used.
        end = (PLACES["recovery_b"][1] + 1) * BLOCK
        self.data[end - 64:end] = bytes(64)
        self.assertTrue(self.code.test_fits(b"b", MIB, MIB))
        self.assertFalse(self.code.test_fits(b"b", MIB, MIB + BLOCK) or self.code.test_fits(b"c", 1, BLOCK))


if __name__ == "__main__":
    unittest.main()
