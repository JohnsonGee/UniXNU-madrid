# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Find the map and the pass of the disk of iOS in the recovery partitions with links/BootRecord.c."""
import ctypes
from ctypes import POINTER, c_bool, c_char_p, c_size_t, c_uint32, c_void_p
import random
import tempfile
import unittest

from storage_fixture import (PAGE, Device, Disk, Extent, Table, contents, entry, file_map, file_pass, load, table,
                             witness)

OK, FORMAT, DIGEST, READ, PARTITION, FLAGS, HOLE, OVERLAP, OUTSIDE, CHANGED, HEAD, PASS, OTHER = range(13)
BLOCK, MIB, RECORD = 4096, 1 << 20, 13 << 20
SYSTEM = {"vbmeta_a": (7, 22), "vbmeta_b": (23, 38), "recovery_a": (40, 40 + 1023), "recovery_b": (1100, 1100 + 1279)}


class BootRecord(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(temp.cleanup)
        cls.code = load(temp.name, ["StorageDisk", "Sha256", "FileMap", "BootRecord"],
                        ["mdr_record_open", "mdr_file_open", "mdr_disk_present"])
        cls.code.mdr_record_open.argtypes = [POINTER(Disk), POINTER(Extent), c_uint32, c_void_p, c_char_p,
                                             POINTER(Table), c_char_p]
        cls.code.mdr_disk_present.argtypes, cls.code.mdr_disk_present.restype = [POINTER(Disk)], c_bool
        cls.code.mdr_file_open.argtypes = [*cls.code.mdr_record_open.argtypes, c_size_t, c_char_p, c_size_t]

    def setUp(self):
        self.data = contents(table([entry("super", 6, 40), entry("userdata", 41, 1000)], 1024), BLOCK, 5)
        self.system = contents(table([entry(name, *place) for name, place in SYSTEM.items()], 2400), BLOCK, 11)
        self.units = {0: (self.data, BLOCK), 4: (self.system, BLOCK)}
        self.device, self.found = Device(self.code, self.units), Table()
        self.page = ctypes.create_string_buffer(PAGE)
        self.assertEqual(self.code.mdr_table_read(self.device.queue, self.device.unit(0), self.page, self.found), 0)
        self.map = file_map(self.found, self.found.list[1], [(0, 30, 2), (2, 7, 1), (3, 40, 5)], 8)

    def renew(self, described=None):
        parts = [self.data[41 * BLOCK:1001 * BLOCK]]
        parts += [self.system[first * BLOCK:(last + 1) * BLOCK] for first, last in list(SYSTEM.values())[:2]]
        return file_pass(described or self.map, witness(*parts))

    def put(self, slot, at, described=None, allowed=None, name="recovery"):
        """Write a record into the partition, at bytes from its start."""
        described, place = described or self.map, SYSTEM[f"{name}_{slot}"][0] * BLOCK + at
        data = (self.renew(described) if allowed is None else allowed).ljust(BLOCK, b"\0") + described
        self.system[place:place + len(data)] = data

    def open(self):
        disk, listing = Disk(), (Extent * 64)()
        fault = self.code.mdr_record_open(disk, listing, 64, self.device.queue, self.page, Table(),
                                          ctypes.create_string_buffer(RECORD))
        self.assertEqual(self.code.mdr_disk_present(disk), fault == OK)
        return fault, [(e.start, e.first, e.blocks) for e in listing[:disk.count]] if fault == OK else []

    def test_places(self):
        """Either slot, at every mebibyte that has room, and nowhere else"""
        self.assertEqual(self.open()[0], PASS)
        expected = OK, [(0, 71, 2), (2, 48, 1), (3, 81, 5)]
        for slot, sizes in (("a", 4), ("b", 5)):
            for step in range(1, sizes):
                with self.subTest(slot=slot, step=step):
                    self.setUp()
                    self.put(slot, step * MIB)
                    self.assertEqual(self.open(), expected)
        for at in (0, BLOCK, MIB + BLOCK, MIB - BLOCK):
            self.setUp()
            self.put("a", at)
            self.assertEqual(self.open()[0], PASS, at)
        self.put("b", 0, name="vbmeta")
        self.assertEqual(self.open()[0], PASS)

    def test_both(self):
        """A record of before does not hide the good one in another place."""
        old = self.renew()
        self.data[50 * BLOCK] ^= 1
        self.put("a", MIB, allowed=old)
        self.assertEqual(self.open()[0], CHANGED)
        self.put("b", 2 * MIB, allowed=old)
        self.assertEqual(self.open()[0], CHANGED)
        self.put("b", 3 * MIB)
        self.assertEqual(self.open()[0], OK)
        self.data[50 * BLOCK] ^= 2
        self.assertEqual(self.open()[0], CHANGED)

    def test_damage(self):
        good = self.renew()
        for allowed, fault in ((b"", PASS), (bytes(104), PASS), (good[:60] + b"?" + good[61:], PASS),
                               (good[:103], PASS), (file_pass(bytes(40), bytes(32)), OTHER)):
            self.put("a", MIB, allowed=allowed)
            self.assertEqual(self.open()[0], fault)
        for described, fault in ((self.map[:150], DIGEST), (b"MDRFILE1" + self.map[8:], FORMAT),
                                 (self.map[:104] + b"\0\0\0\0" + self.map[108:], FORMAT),
                                 (self.map[:104] + b"\xff\xff\xff\xff" + self.map[108:], FORMAT),
                                 # longer than what is left of the partition, and than the room for extents
                                 (self.map[:104] + (200000).to_bytes(4, "little") + self.map[108:], FORMAT),
                                 (self.map[:104] + (65).to_bytes(4, "little") + self.map[108:], FORMAT)):
            self.put("a", MIB, described.ljust(300, b"\0"), good)
            self.assertEqual(self.open()[0], fault)
        # At the very end of the partition there is no room for a map.
        self.setUp()
        self.system[40 * BLOCK:1064 * BLOCK] = bytes(1024 * BLOCK)
        data = contents(table([entry(name, *(place if name != "recovery_a" else (40, 40 + 256)))
                               for name, place in SYSTEM.items()], 2400), BLOCK, 11)
        place = (40 + 256) * BLOCK
        data[place:place + BLOCK] = good.ljust(BLOCK, b"\0")
        self.units[4] = data, BLOCK
        self.assertEqual(self.open()[0], FORMAT)

    def test_errors(self):
        self.put("b", 2 * MIB)
        self.device.reads.clear()
        self.assertEqual(self.open()[0], OK)
        reads = len(self.device.reads)
        for limit in random.Random(1).sample(range(reads), 60):
            self.device.reads.clear()
            self.device.fail_at = limit
            self.assertNotEqual(self.open()[0], OK, limit)
        self.device.fail_at = None
        self.assertEqual(self.open()[0], OK)
        # A name that is there twice is nobody's.
        twice = [entry("super", 6, 40), entry("userdata", 41, 1000), entry("vbmeta_a", 1001, 1002)]
        self.data[:] = contents(table(twice, 1024), BLOCK, 5)
        self.assertEqual(self.open()[0], PARTITION)


if __name__ == "__main__":
    unittest.main()
