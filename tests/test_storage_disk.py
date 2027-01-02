# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""List the units of a made-up device, and read and write disks on them with links/StorageDisk.c."""
import ctypes
import random
import re
import tempfile
import unittest

from sequence import PACKAGE
from storage_fixture import PAGE, Cached, Device, Disk, Extent, Partition, Table, contents, entry, load, table

DONE, OUTSIDE, GONE, FAILED, _, LOCKED = range(6)
Visit = ctypes.CFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.POINTER(Table), ctypes.c_uint)
Sink = ctypes.CFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_uint64, ctypes.POINTER(ctypes.c_uint8),
                        ctypes.c_uint32)
Source = Sink


class StorageDisk(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(temp.cleanup)
        cls.code = code = load(temp.name, ["StorageDisk"],
                               ["mdr_disk_scan", "mdr_disk_partition", "mdr_disk_present", "mdr_disk_read",
                                "mdr_disk_unlock", "mdr_disk_write", "mdr_disk_flush"])
        void = ctypes.c_void_p
        code.mdr_disk_scan.argtypes = [void, ctypes.c_char_p, ctypes.POINTER(Table), Visit, void]
        code.mdr_disk_partition.argtypes = [ctypes.POINTER(Disk), ctypes.POINTER(Extent), void, ctypes.POINTER(Table),
                                            ctypes.POINTER(Partition)]
        code.mdr_disk_present.argtypes = [ctypes.POINTER(Disk)]
        code.mdr_disk_read.argtypes = [ctypes.POINTER(Disk), ctypes.c_uint64, ctypes.c_uint64, ctypes.c_char_p, Sink,
                                       void, ctypes.POINTER(ctypes.c_uint64)]
        code.mdr_disk_unlock.argtypes = code.mdr_disk_flush.argtypes = [ctypes.POINTER(Disk)]
        code.mdr_disk_write.argtypes = [ctypes.POINTER(Disk), ctypes.c_uint64, ctypes.c_uint64, ctypes.c_bool,
                                        ctypes.c_char_p, Source, void, ctypes.POINTER(ctypes.c_uint64)]
        for function in (code.mdr_disk_scan, code.mdr_disk_partition, code.mdr_disk_present, code.mdr_disk_unlock):
            function.restype = ctypes.c_bool

    def setUp(self):
        big = [entry("super", 6, 40), entry("userdata", 41, 90)]
        small = [entry("xbl_a", 34, 99), entry("xbl_b", 100, 166)]
        self.units = {0: (contents(table(big, 96), 4096, 1), 4096), 1: (contents(table(small, 200, 512), 512, 2), 512),
                      4: (bytearray(64 * 4096), 4096), 31: (table([], 64), 4096)}
        self.device = Device(self.code, self.units)
        self.page, self.found = ctypes.create_string_buffer(PAGE), Table()

    def scan(self, stop=None):
        seen = []

        def visit(_, found, fault):
            names = [bytes(memoryview(p.name)).decode("utf-16-le").rstrip("\0") for p in
                     found.contents.list[:found.contents.count]]
            seen.append((found.contents.unit.number, fault, names))
            return len(seen) != stop
        return self.code.mdr_disk_scan(self.device.queue, self.page, self.found, Visit(visit), None), seen

    def open(self, number, at):
        """The disk of a partition and what it should hold"""
        disk, extent = Disk(), Extent()
        self.assertEqual(self.code.mdr_table_read(self.device.queue, self.device.unit(number), self.page, self.found), 0)
        place = self.found.list[at]
        self.assertTrue(self.code.mdr_disk_partition(disk, extent, self.device.queue, self.found, place))
        disk.keep = extent
        data, size = self.units[number]
        return disk, bytes(data[place.first * size:(place.first + place.blocks) * size])

    def read(self, disk, first, blocks, limit=None):
        taken, done = bytearray(), ctypes.c_uint64(99)

        def sink(_, offset, data, count):
            self.assertEqual(offset, len(taken))
            self.assertLessEqual(count, PAGE)
            if limit is not None and offset + count > limit:
                return False
            taken.extend(ctypes.string_at(data, count))
            return True
        result = self.code.mdr_disk_read(disk, first, blocks, self.page, Sink(sink), None, done)
        self.assertEqual(done.value, len(taken))
        return result, bytes(taken)

    def test_scan(self):
        expected = [(0, 0, ["super", "userdata"]), (1, 0, ["xbl_a", "xbl_b"]), (4, 2, []), (31, 0, [])]
        self.assertEqual(self.scan(), (True, expected))
        self.assertEqual(self.scan(stop=2), (False, expected[:2]))
        # A unit that the device knows but that does not answer is no missing unit.
        self.device.silent = 1
        self.assertEqual(self.scan(), (False, expected[:1]))
        self.device.silent = None
        for self.device.missing in (0x521, 0x425):
            self.assertEqual(self.scan(), (False, expected[:2]))
        self.device.missing, self.device.reads, self.device.fail_at = 0x525, [], 0
        self.assertEqual(self.scan(), (True, [(n, 1, []) for n in (0, 1, 4, 31)]))
        self.assertFalse(self.code.mdr_disk_scan(self.device.queue, self.page, self.found, Visit(), None))
        for missing in range(3):
            words = [None if i == missing else word for i, word in enumerate((self.device.queue, self.page, self.found))]
            self.assertFalse(self.code.mdr_disk_scan(*words, Visit(lambda *_: True), None))

    def test_partitions(self):
        for number, at in ((0, 0), (0, 1), (1, 0), (1, 1)):
            disk, data = self.open(number, at)
            size = self.units[number][1]
            self.assertEqual(disk.blocks * size, len(data))
            for block in range(disk.blocks):
                self.assertEqual(self.read(disk, block, 1), (DONE, data[block * size:(block + 1) * size]))
            self.assertEqual(self.read(disk, 0, disk.blocks), (DONE, data))
            self.assertEqual(self.read(disk, 3, disk.blocks - 4), (DONE, data[3 * size:-size]))
            self.device.reads = []
            for first, blocks in ((0, 0), (disk.blocks, 1), (disk.blocks - 1, 2), (0, disk.blocks + 1),
                                  (1, 2**64 - 1), (2**64 - 1, 1)):
                self.assertEqual(self.read(disk, first, blocks), (OUTSIDE, b""))
            self.assertEqual(self.device.reads, [])

    def test_other_partitions(self):
        """An entry has to come from the table, and the table from the running link."""
        disk, extent = Disk(), Extent()
        self.open(0, 0)
        queue, copy = self.device.queue, Partition.from_buffer_copy(self.found.list[0])
        make = self.code.mdr_disk_partition
        self.assertFalse(make(disk, extent, queue, self.found, copy))
        self.assertFalse(make(disk, extent, queue, self.found, self.found.list[2]))
        ahead = Partition.from_address(ctypes.addressof(self.found.list) - ctypes.sizeof(Partition))
        self.assertFalse(make(disk, extent, queue, self.found, ahead))
        self.assertFalse(make(disk, extent, queue, self.found, None))
        self.device.restart()
        self.assertFalse(make(disk, extent, self.device.queue, self.found, self.found.list[0]))

    def test_extents(self):
        """A disk in pieces, read from every block to every other one"""
        disk, _ = self.open(0, 1)
        data = self.units[0][0]
        pieces = [(80, 1), (50, 6), (41, 2), (60, 1), (90, 1), (43, 3)]
        starts = [sum(count for _, count in pieces[:i]) for i in range(len(pieces))]
        extents = (Extent * len(pieces))(*((start, *piece) for start, piece in zip(starts, pieces)))
        disk.extents, disk.count, disk.blocks = extents, len(pieces), 14
        whole = b"".join(data[first * 4096:(first + count) * 4096] for first, count in pieces)
        for first in range(14):
            for end in range(first + 1, 15):
                self.assertEqual(self.read(disk, first, end - first), (DONE, whole[first * 4096:end * 4096]))
        self.device.reads = []
        self.read(disk, 0, 14)
        self.assertEqual(self.device.reads, [(0, 80, 1), (0, 50, 4), (0, 54, 2), (0, 41, 2), (0, 60, 1), (0, 90, 1),
                                             (0, 43, 3)])

    def test_lost_link(self):
        disk, data = self.open(0, 1)
        self.assertEqual(self.read(disk, 0, 9), (DONE, data[:9 * 4096]))
        self.device.restart()
        self.device.reads = []
        self.assertFalse(self.code.mdr_disk_present(disk))
        self.assertEqual(self.read(disk, 0, 1), (GONE, b""))
        self.assertEqual(self.device.reads, [])
        self.assertEqual(self.read(self.open(0, 1)[0], 0, 9), (DONE, data[:9 * 4096]))
        self.assertEqual(self.read(None, 0, 1), (GONE, b""))
        # Neither a queue that never ran nor a disk that nobody filled in has media.
        never = ctypes.create_string_buffer(4096)
        self.assertFalse(self.code.mdr_disk_present(Disk(queue=ctypes.addressof(never))))

    def test_failed_reads(self):
        """What came before the fault is counted, and nothing after it is read."""
        disk, data = self.open(0, 1)
        for at in range(3):
            self.device.reads, self.device.fail_at = [], at
            self.assertEqual(self.read(disk, 0, 12), (FAILED, data[:at * PAGE]))
            self.assertEqual(len(self.device.reads), at + 1)
        self.device.reads, self.device.fail_at = [], None
        self.assertEqual(self.read(disk, 0, 12, limit=PAGE), (FAILED, data[:PAGE]))
        self.assertEqual(len(self.device.reads), 2)

    def test_restart_while_reading(self):
        disk, data = self.open(0, 1)

        def sink(_, offset, data, count):
            self.device.restart()
            return True
        done = ctypes.c_uint64()
        self.assertEqual(self.code.mdr_disk_read(disk, 0, 12, self.page, Sink(sink), None, done), GONE)
        self.assertEqual(done.value, PAGE)

    def write(self, disk, first, data, blocks=None, durable=False, limit=None):
        done, size = ctypes.c_uint64(99), disk.unit.block_bytes or 4096

        def source(_, offset, out, count):
            if limit is not None and offset + count > limit:
                return False
            ctypes.memmove(out, data[offset:offset + count], count)
            return True
        blocks = len(data) // size if blocks is None else blocks
        return self.code.mdr_disk_write(disk, first, blocks, durable, self.page, Source(source), None, done), done.value

    def pieces(self, disk, pieces):
        """Make a disk of these ranges of the unit."""
        starts = [sum(count for _, count in pieces[:i]) for i in range(len(pieces))]
        disk.extents = (Extent * len(pieces))(*((start, *piece) for start, piece in zip(starts, pieces)))
        disk.count, disk.blocks = len(pieces), sum(count for _, count in pieces)
        return disk

    def test_locked(self):
        """Nothing is written without the consent of the owner of the queue and that of the owner of the disk."""
        before = {number: bytes(data) for number, (data, _) in self.units.items()}
        disk, _ = self.open(0, 1)
        self.assertFalse(self.code.mdr_disk_unlock(disk))
        self.assertFalse(disk.writable)
        self.device = Cached(self.code, self.units)
        disk, _ = self.open(0, 1)
        for _ in range(2):
            self.assertEqual(self.write(disk, 0, bytes(4096), durable=True), (LOCKED, 0))
            self.assertEqual(self.code.mdr_disk_flush(disk), LOCKED)
        self.assertEqual(self.device.count, 0)
        self.assertTrue(self.code.mdr_disk_unlock(disk))
        other, _ = self.open(0, 0)
        self.assertEqual(self.write(other, 0, bytes(4096), durable=True), (LOCKED, 0))
        self.assertEqual({number: bytes(data) for number, (data, _) in self.units.items()}, before)
        self.device.restart()
        self.assertEqual(self.write(disk, 0, bytes(4096)), (GONE, 0))
        self.assertEqual(self.code.mdr_disk_flush(disk), GONE)
        self.assertFalse(self.code.mdr_disk_unlock(disk) or self.code.mdr_disk_unlock(None))

    def test_phone(self):
        """Only the storage of the virtual board can be written. The queue of the phone never is. The program in
        install/ is not in the kernel. It runs under Android and opens one partition at a time."""
        found = {(path.relative_to(PACKAGE).as_posix(), word) for path in PACKAGE.rglob("*.[ch]*")
                 for word in re.findall(r"mdr_disk_unlock\(&|\.?\bwritable = (?!false)[^;,}]+", path.read_text("utf8"))}
        self.assertEqual(found, {
            ("iokit/VirtualStorage.cpp", "mdr_disk_unlock(&"), ("links/VirtualUfs.c", ".writable = true"),
            ("links/StorageDisk.c", "writable = d->queue->writable)"),          # both have to agree
            ("iokit/MdrBlockDevice.cpp", "writable = disk->writable"),
            ("install/Android.c", ".writable = true"), ("install/Recovery.c", "mdr_disk_unlock(&"),
            ("install/Tool.c", "mdr_disk_unlock(&")})

    def test_writes(self):
        self.device = Cached(self.code, self.units)
        for number, at in ((0, 1), (1, 0)):
            disk, data = self.open(number, at)
            self.assertTrue(self.code.mdr_disk_unlock(disk))
            unit, size = self.units[number]
            before, first = bytes(unit), self.found.list[at].first
            new = random.Random(number).randbytes(len(data))
            for wrong, count in ((0, 0), (disk.blocks, 1), (disk.blocks - 1, 2), (2**64 - 1, 1), (1, 2**64 - 1)):
                self.assertEqual(self.write(disk, wrong, new, count), (OUTSIDE, 0))
            self.assertEqual(self.device.count, 0)
            self.assertEqual(self.write(disk, 1, new[size:-size]), (DONE, len(new) - 2 * size))
            self.assertEqual(self.read(disk, 0, disk.blocks), (DONE, data[:size] + new[size:-size] + data[-size:]))
            self.assertEqual(bytes(unit), before)   # all in the cache
            self.assertEqual(self.code.mdr_disk_flush(disk), DONE)
            self.assertEqual(self.write(disk, 0, new[:size], durable=True), (DONE, size))
            self.assertEqual(bytes(unit), before[:first * size] + new[:-size] +
                             before[(first + disk.blocks - 1) * size:])
            self.assertEqual(self.write(disk, 0, new, limit=PAGE), (FAILED, PAGE))
            self.assertEqual(self.code.mdr_disk_flush(disk), DONE)
            self.device.count = 0

    def test_power_cuts(self):
        """Cut the power at every request. What was confirmed stays, and the rest of the unit never changes."""
        places = [(80, 1), (50, 6), (41, 2), (60, 1), (90, 1), (43, 3)]
        order = [first + i for first, count in places for i in range(count)]
        fresh = bytes(self.units[0][0])
        for seed in range(6):
            cut = 0
            while True:
                cut += 1
                chance = random.Random(seed)
                self.units[0] = bytearray(fresh), 4096
                self.device = Cached(self.code, self.units, cut)
                disk = self.pieces(self.open(0, 1)[0], places)
                self.assertTrue(self.code.mdr_disk_unlock(disk))
                # What each block may hold: the last confirmed contents and everything that was sent since
                allowed = [[fresh[block * 4096:(block + 1) * 4096]] for block in order]
                for _ in range(12):
                    if chance.random() < 0.25:
                        result = self.code.mdr_disk_flush(disk)
                        if result == DONE:
                            allowed = [values[-1:] for values in allowed]
                    else:
                        first = chance.randrange(14)
                        blocks, durable = chance.randint(1, 14 - first), chance.random() < 0.3
                        data = chance.randbytes(blocks * 4096)
                        result, done = self.write(disk, first, data, durable=durable)
                        for i in range(blocks):
                            new = data[i * 4096:(i + 1) * 4096]
                            kept = durable and i * 4096 < done
                            allowed[first + i] = [new] if kept else allowed[first + i] + [new]
                    self.assertIn(result, (DONE, FAILED))
                    if result == FAILED:
                        break
                self.device.lose(0, random.Random(cut))
                state = bytes(self.units[0][0])
                for block, values in zip(order, allowed):
                    self.assertIn(state[block * 4096:(block + 1) * 4096], values)
                for block in set(range(96)) - set(order):
                    self.assertEqual(state[block * 4096:(block + 1) * 4096], fresh[block * 4096:(block + 1) * 4096])
                if self.device.count < cut:
                    break
            self.assertGreater(cut, 12)


if __name__ == "__main__":
    unittest.main()
