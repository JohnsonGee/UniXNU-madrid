# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""The disk of iOS from tools/install_disk.py, and how package/install/Contents.c writes it."""
import ctypes
from ctypes import POINTER, c_bool, c_char_p, c_int
import hashlib
import os
from pathlib import Path
import random
import struct
import sys
import tempfile
from types import SimpleNamespace
import unittest

from sequence import ROOT, WINDOWS
from storage_fixture import PAGE, Cached, Disk, Extent, Table, contents, entry, load, table

sys.path.append(str(ROOT / "tools"))
import apfs
from data_test import made_up
import install_disk
from system_disk import layout

BLOCK, GIB = 4096, 1 << 30
GOOD, REFUSED = 0, 1
EMPTY, FINISHED, OTHER, UNREADABLE = range(4)


def listed(data):
    """The runs of a file as (first block, blocks, contents or None), read from the description in Contents.h"""
    blocks, size, count = struct.unpack_from("<QII", data, 40)
    at = -(-(56 + 48 * count) // BLOCK) * BLOCK
    for i in range(count):
        first, length, zero, digest = struct.unpack_from("<QII32s", data, 56 + 48 * i)
        piece = None if zero else data[at:at + length * BLOCK]
        yield first, length, piece
        if (digest != bytes(32)) if zero else hashlib.sha256(piece).digest() != digest:
            raise ValueError("a digest is wrong")
        at += 0 if zero else length * BLOCK
    if (data[:8], size, at) != (b"MDRDISK1", BLOCK, len(data)) or hashlib.sha256(data[40:56 + 48 * count]).digest() != \
            data[8:40]:
        raise ValueError("the file is not as described")


class Image(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)

    def test_runs(self):
        chance, data, zero = random.Random(2), b"\1" * BLOCK, bytes(BLOCK)
        for _ in range(200):
            whole = [zero if at > 1 and chance.random() < 0.6 else data for at in range(chance.randrange(2, 40))]
            pieces, at = [], 0
            while at < len(whole):
                count = chance.randrange(1, 9)
                pieces.append((at, b"".join(whole[at:at + count])))
                at += count
            rest, last = [], True
            for first, count, piece in install_disk.runs(pieces):
                self.assertEqual((first, piece is None or len(piece)), (len(rest), piece is None or count * BLOCK))
                self.assertFalse(piece is None and last is None, "zeros that touch")
                rest += [zero if piece is None else data] * count
                last = piece
            self.assertEqual(rest, whole)
        with self.assertRaises(ValueError):
            list(install_disk.runs([(0, b"short")]))

    def test_system(self):
        found = SimpleNamespace(folder=self.folder, made_up=True)
        made_up(found)
        rows, count, total = install_disk.write(self.folder / "disk", 64 * GIB, found.disk)
        data = (self.folder / "disk").read_bytes()
        runs = list(listed(data))
        self.assertEqual((len(runs), sum(len(piece or b"") for *_, piece in runs)), (count, total))
        self.assertEqual([row.name for row in rows],
                         ["ios_system", "ios_cryptex", "ios_system.tree", "ios_cryptex.tree", "ios_data"])
        self.assertEqual(rows[-1].first + rows[-1].blocks + 256, 64 * GIB // BLOCK)
        known = {first + i: piece and piece[i * BLOCK:(i + 1) * BLOCK] or bytes(BLOCK)
                 for first, length, piece in runs for i in range(length)}
        self.assertEqual([known[at][:8] for at in (1, 64 * GIB // BLOCK - 1)], [b"EFI PART"] * 2)
        # All blocks of the system are written, as its tree of digests covers the zeros as well.
        with open(found.disk, "rb") as disk:
            self.assertEqual(install_disk.partitions(disk), rows[:-1])
            for row in rows[:-1]:
                disk.seek(row.first * BLOCK)
                for at in range(row.first, row.first + row.blocks):
                    self.assertEqual(known[at], disk.read(BLOCK), at)
        # What was in the blocks before does not show through in those of the data volume that are in use.
        used = max(at for at in known if at < rows[-1].first + rows[-1].blocks)
        self.assertLessEqual(set(range(rows[-1].first, used + 1)), known.keys())

        class View:
            def seek(self, at):
                self.at = at

            def read(self, size):
                first, out = self.at // BLOCK, b""
                while len(out) < size:
                    out += known.get(first + len(out) // BLOCK, b"\xa5" * BLOCK)
                self.at += size
                return out[:size]
        self.assertEqual(set(apfs.Volume(View(), rows[-1].first * BLOCK).list(2)), {"note", "keybags"})
        with self.assertRaises(ValueError):
            install_disk.write(self.folder / "other", 64 * GIB, self.folder / "disk")


@unittest.skipIf(WINDOWS, "the program is for Android")
class Writing(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.folder = Path(temp.name)
        names = ["contents_finished", "contents_reset", "contents_write"]
        cls.code = code = load(temp.name, ["StorageDisk", "Sha256", "../install/Contents", "../install/Transfer"],
                               ["mdr_disk_unlock", *names])
        code.mdr_disk_unlock.argtypes, code.mdr_disk_unlock.restype = [POINTER(Disk)], c_bool
        code.contents_finished.argtypes = code.contents_reset.argtypes = [POINTER(Disk), c_char_p]
        code.contents_reset.restype = c_bool
        code.contents_write.argtypes = [POINTER(Disk), c_int, c_char_p]
        # A disk of 3 MiB with pieces of different lengths, and with zeros and free blocks
        rows, cls.blocks = layout({"ios_system": 300 * BLOCK, "ios_data": 100 * BLOCK})
        start, backup = install_disk.listing(rows, cls.blocks)
        chance = random.Random(3)
        pieces = [start, (256, chance.randbytes(20 * BLOCK) + bytes(250 * BLOCK) + chance.randbytes(30 * BLOCK)),
                  (768, chance.randbytes(7 * BLOCK)), *backup]
        install_disk.save(cls.folder / "disk", cls.blocks, pieces)
        cls.file = (cls.folder / "disk").read_bytes()
        cls.expected = {first + i: piece[i * BLOCK:(i + 1) * BLOCK] if piece else bytes(BLOCK)
                        for first, length, piece in listed(cls.file) for i in range(length)}

    def setUp(self):
        self.fresh = bytes(contents(table([entry("userdata", 64, 1999)], 2048), BLOCK, 5))
        # The file is in two pieces, the second one first.
        self.places = [1200 + at if at < 500 else 100 + at - 500 for at in range(self.blocks)]
        self.start()
        self.assertTrue(self.code.contents_reset(self.disk, self.page))
        self.fresh = bytes(self.data)

    def start(self, cut=None, data=None):
        self.data = bytearray(self.fresh if data is None else data)
        self.device = Cached(self.code, {0: (self.data, BLOCK)}, cut)
        found, self.page = Table(), ctypes.create_string_buffer(PAGE)
        unit = self.device.unit(0)
        self.assertEqual(self.code.mdr_table_read(self.device.queue, unit, self.page, found), 0)
        self.extents = (Extent * 2)((0, 1200, 500), (500, 100, self.blocks - 500))
        self.disk = Disk(self.device.queue, unit, self.blocks, self.extents, 2, False)
        self.assertTrue(self.code.mdr_disk_unlock(self.disk))

    def write(self, data=None):
        """The result of the program, whose words go nowhere"""
        path = self.folder / "other"
        path.write_bytes(self.file if data is None else data)
        sys.stdout.flush()
        kept, nothing = os.dup(1), os.open(os.devnull, os.O_WRONLY)
        os.dup2(nothing, 1)
        try:
            with open(path, "rb") as file:
                return self.code.contents_write(self.disk, file.fileno(), self.page)
        finally:
            ctypes.CDLL(None).fflush(None)
            os.dup2(kept, 1)
            os.close(kept), os.close(nothing)

    def state(self):
        return self.code.contents_finished(self.disk, self.page)

    def assert_written(self):
        """All of the disk, and nothing else"""
        self.assertEqual(bytes(self.data), bytes(self.whole()))

    def test_write(self):
        self.assertEqual(self.state(), EMPTY)
        self.assertEqual(self.write(), GOOD)
        self.assertEqual(self.state(), FINISHED)
        self.assert_written()
        self.assertTrue(self.code.contents_reset(self.disk, self.page))
        self.assertEqual(self.state(), EMPTY)
        self.data[1201 * BLOCK + 7] = 1
        self.assertEqual(self.state(), OTHER)
        self.device.fail_at = 0
        self.assertEqual(self.state(), UNREADABLE)

    def test_power_cuts(self):
        """Whenever the power goes, the disk is whole or not finished, and a second call finishes it."""
        cut = finished = 0
        while True:
            cut += 1
            self.start(cut)
            result = self.write()
            if self.device.count < cut:
                break
            self.assertEqual(result, REFUSED)
            self.device.lose(0, random.Random(cut))
            self.start(data=self.data)
            if self.state() == FINISHED:
                finished += 1
                self.assert_written()
            else:
                self.assertEqual(self.state(), EMPTY)
                self.assertEqual(self.write(), GOOD)
                self.assert_written()
        self.assertEqual(result, GOOD)
        self.assertGreater(cut, 30)
        self.assertGreater(finished, 0)

    def test_refusals(self):
        """Nothing is written if the list is wrong, and nothing is finished if the contents are."""
        def changed(at, data):
            return self.file[:at] + data + self.file[at + len(data):]

        def signed(data):
            count, = struct.unpack_from("<I", data, 52)
            return data[:8] + hashlib.sha256(data[40:56 + 48 * count]).digest() + data[40:]
        count, = struct.unpack_from("<I", self.file, 52)
        wrong = [changed(0, b"MDRDISK2"), changed(60, b"\1"), signed(changed(40, struct.pack("<Q", self.blocks + 1))),
                 signed(changed(48, struct.pack("<I", 512))), self.file[:40], self.file[:100], b"",
                 changed(52, struct.pack("<I", 0)), changed(52, struct.pack("<I", 65537)),
                 signed(changed(56, struct.pack("<Q", 1))),                         # the table is not at the start
                 signed(changed(64, struct.pack("<I", 1))),
                 signed(changed(56 + 48, struct.pack("<Q", 2))),                    # runs that overlap
                 signed(changed(56 + 48, struct.pack("<QI", 5, 0))), signed(changed(56 + 60, struct.pack("<I", 2))),
                 signed(changed(56 + 48 * (count - 1), struct.pack("<Q", self.blocks)))]
        for number, data in enumerate(wrong):
            with self.subTest(number=number):
                self.device.count = 0
                self.assertEqual((self.write(data), self.device.count), (REFUSED, 0))
        for data in (self.file[:-1], self.file[:len(self.file) // 2], changed(len(self.file) - 5000, b"??")):
            self.assertEqual(self.write(data), REFUSED)
            self.assertEqual(self.state(), EMPTY)
        self.assertEqual(self.write(), GOOD)
        self.assert_written()

    def test_flash(self):
        """A device that says that it wrote something and did not"""
        refused = 0
        for lost in range(3, 12):
            self.start()
            write, seen = self.device._write, 0

            def lossy(unit, first, blocks, data, durable, write=write, lost=lost):
                nonlocal seen
                seen += bool(blocks)
                return True if seen == lost and blocks else write(unit, first, blocks, data, durable)
            self.device._write_call = type(self.device._write_call)(lossy)
            self.code.test_storage_writes(self.device._write_call)
            result, state = self.write(), self.state()
            self.assertEqual((result, state), (REFUSED, EMPTY) if self.data != self.whole() else (GOOD, FINISHED), lost)
            refused += result
        self.assertGreater(refused, 4)

    def whole(self):
        expected = bytearray(self.fresh)
        for at, data in self.expected.items():
            expected[self.places[at] * BLOCK:(self.places[at] + 1) * BLOCK] = data
        return expected


if __name__ == "__main__":
    unittest.main()
