# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""List the units of a made-up device and read disks on them with links/StorageDisk.c."""
import ctypes
import tempfile
import unittest

from storage_fixture import PAGE, Device, Disk, Extent, Partition, Table, contents, entry, load, table

DONE, OUTSIDE, GONE, FAILED = range(4)
Visit = ctypes.CFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.POINTER(Table), ctypes.c_uint)
Sink = ctypes.CFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_uint64, ctypes.POINTER(ctypes.c_uint8),
                        ctypes.c_uint32)


class StorageDisk(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(temp.cleanup)
        cls.code = code = load(temp.name, ["StorageDisk"],
                               ["mdr_disk_scan", "mdr_disk_partition", "mdr_disk_present", "mdr_disk_read"])
        void = ctypes.c_void_p
        code.mdr_disk_scan.argtypes = [void, ctypes.c_char_p, ctypes.POINTER(Table), Visit, void]
        code.mdr_disk_partition.argtypes = [ctypes.POINTER(Disk), ctypes.POINTER(Extent), void, ctypes.POINTER(Table),
                                            ctypes.POINTER(Partition)]
        code.mdr_disk_present.argtypes = [ctypes.POINTER(Disk)]
        code.mdr_disk_read.argtypes = [ctypes.POINTER(Disk), ctypes.c_uint64, ctypes.c_uint64, ctypes.c_char_p, Sink,
                                       void, ctypes.POINTER(ctypes.c_uint64)]
        for function in (code.mdr_disk_scan, code.mdr_disk_partition, code.mdr_disk_present):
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


if __name__ == "__main__":
    unittest.main()
