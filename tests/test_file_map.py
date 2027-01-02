# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Read files of a partition through a map of their blocks with links/FileMap.c, also files of a real ext4."""
import ctypes
from ctypes import POINTER, c_bool, c_char_p, c_size_t, c_uint32, c_uint64, c_void_p
import hashlib
from pathlib import Path
import random
import re
import shutil
import subprocess
import tempfile
import unittest

from sequence import PACKAGE
from storage_fixture import (PAGE, Cached, Device, Disk, Extent, Partition, Table, contents, entry, file_map,
                             file_pass, load, table, witness)

OK, FORMAT, DIGEST, READ, PARTITION, FLAGS, HOLE, OVERLAP, OUTSIDE, CHANGED, HEAD, PASS, OTHER = range(13)
DONE, OUTSIDE_DISK, GONE, LOCKED = 0, 1, 2, 5
LAST, MERGED, UNWRITTEN = 1, 0x1000, 0x800  # flags of FIEMAP
BLOCK = 4096
VBMETA = {"vbmeta_a": (7, 22), "vbmeta_b": (23, 38)}  # first and last block in unit 4
Sink = ctypes.CFUNCTYPE(c_bool, c_void_p, c_uint64, c_void_p, c_uint32)
PATH = "/usr/sbin:/sbin:/usr/local/sbin:/usr/local/bin:/usr/bin:/bin"
TOOLS = [shutil.which(name, path=PATH) for name in ("mke2fs", "debugfs")]


class Sum(ctypes.Structure):
    _fields_ = [("state", c_uint32 * 8), ("bytes", c_uint64), ("block", ctypes.c_uint8 * 64)]


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(temp.cleanup)
        cls.code = code = load(temp.name, ["StorageDisk", "Sha256", "FileMap"],
                               ["mdr_disk_read", "mdr_disk_present", "mdr_sha256_start", "mdr_sha256_add",
                                "mdr_sha256_end", "mdr_file_open", "mdr_record_open", "mdr_disk_table",
                                "mdr_disk_part", "mdr_disk_partition", "mdr_disk_unlock", "mdr_disk_write"])
        code.mdr_disk_read.argtypes = [POINTER(Disk), c_uint64, c_uint64, c_char_p, Sink, c_void_p, POINTER(c_uint64)]
        code.mdr_disk_present.argtypes, code.mdr_disk_present.restype = [POINTER(Disk)], c_bool
        code.mdr_file_open.argtypes = [POINTER(Disk), POINTER(Extent), c_uint32, c_void_p, c_char_p, POINTER(Table),
                                       c_char_p, c_size_t, c_char_p, c_size_t]
        code.mdr_record_open.argtypes = code.mdr_file_open.argtypes[:8]
        code.mdr_disk_table.argtypes = [POINTER(Disk), c_char_p, POINTER(Table)]
        code.mdr_disk_part.argtypes = [POINTER(Disk), POINTER(Disk), POINTER(Table), POINTER(Partition)]
        code.mdr_disk_partition.argtypes = [POINTER(Disk), POINTER(Extent), c_void_p, POINTER(Table), POINTER(Partition)]
        code.mdr_disk_unlock.argtypes = [POINTER(Disk)]
        code.mdr_disk_write.argtypes = [POINTER(Disk), c_uint64, c_uint64, c_bool, c_char_p, Sink, c_void_p,
                                        POINTER(c_uint64)]
        for name in ("part", "partition", "unlock"):
            getattr(code, f"mdr_disk_{name}").restype = c_bool

    def use(self, unit, name, block=BLOCK):
        """Start a device with this unit and one for the system, and look the partition up."""
        system = contents(table([entry(name, *place) for name, place in VBMETA.items()], 48), BLOCK, 11)
        self.units = {0: (unit, block), 4: (system, BLOCK)}
        self.device = Device(self.code, self.units)
        self.page = ctypes.create_string_buffer(PAGE)
        self.found = Table()
        self.assertEqual(self.code.mdr_table_read(self.device.queue, self.device.unit(0), self.page, self.found), 0)
        names = [bytes(memoryview(p.name)).decode("utf-16-le").rstrip("\0") for p in self.found.list[:self.found.count]]
        self.partition = self.found.list[names.index(name)]

    def renew(self, data):
        """The pass that the other system would write now for this map"""
        (unit, size), (system, _) = self.units[0], self.units[4]
        part = unit[self.partition.first * size:(self.partition.first + self.partition.blocks) * size]
        vbmeta = [system[first * BLOCK:(last + 1) * BLOCK] for first, last in VBMETA.values()]
        return file_pass(data, witness(part, *vbmeta))

    def make(self, pieces, blocks, **fields):
        """The map that the other system would write for this file, with a pass"""
        data = file_map(self.found, self.partition, pieces, blocks, **fields)
        return data, self.renew(data)

    def open(self, both, room=None):
        disk, (data, permit) = Disk(), both
        disk.keep = (Extent * (len(data) // 24 if room is None else room))()
        return self.code.mdr_file_open(disk, disk.keep, len(disk.keep), self.device.queue, self.page, Table(), data,
                                       len(data), permit, len(permit)), disk

    def read(self, disk, first, blocks):
        taken, done = bytearray(), c_uint64()

        def sink(_, offset, data, count):
            taken.extend(ctypes.string_at(data, count))
            return True
        result = self.code.mdr_disk_read(disk, first, blocks, self.page, Sink(sink), None, done)
        return result, bytes(taken)

    def assert_reads(self, data, expected):
        """Every block, all of them, and ranges that start and end anywhere"""
        fault, disk = self.open(data)
        self.assertEqual(fault, OK)
        blocks, size = disk.blocks, disk.unit.block_bytes
        self.assertEqual(blocks * size, len(expected))
        self.assertEqual(self.read(disk, 0, blocks), (DONE, expected))
        for i in random.Random(1).sample(range(blocks), min(blocks, 400)):
            self.assertEqual(self.read(disk, i, 1), (DONE, expected[i * size:(i + 1) * size]))
        for seed in range(50):
            first, end = sorted(random.Random(seed).sample(range(blocks + 1), 2))
            self.assertEqual(self.read(disk, first, end - first), (DONE, expected[first * size:end * size]))
        return disk


class FileMap(Base):
    def setUp(self):
        self.unit = contents(table([entry("super", 6, 40), entry("userdata", 41, 120)], 128), BLOCK, 5)
        self.use(self.unit, "userdata")
        self.pieces = [(0, 30, 2), (2, 7, 1), (3, 32, 5), (8, 0, 3), (11, 78, 2), (13, 8, 1)]

    def map(self, pieces=None, blocks=14, **fields):
        return self.make(self.pieces if pieces is None else pieces, blocks, **fields)

    def assert_fault(self, fault, *args, **fields):
        self.assert_refused(fault, self.map(*args, **fields))

    def assert_refused(self, fault, both):
        got, disk = self.open(both)
        self.assertEqual(got, fault)
        # Nothing can be read through what was refused.
        self.assertEqual((disk.blocks, disk.count, self.code.mdr_disk_present(disk)), (0, 0, False))

    def test_record(self):
        """The pass and the map in one piece of memory, as the system gets them from Android"""
        data, permit = self.map()

        def opened(record):
            disk, keep = Disk(), (Extent * 64)()
            fault = self.code.mdr_record_open(disk, keep, 64, self.device.queue, self.page, Table(), record, len(record))
            self.assertEqual(self.code.mdr_disk_present(disk), fault == OK)
            return fault, [(e.start, e.first, e.blocks) for e in keep[:disk.count]]
        head, whole = permit.ljust(BLOCK, b"\0"), permit.ljust(BLOCK, b"\0") + data
        expected = OK, [(start, 41 + first, blocks) for start, first, blocks in self.pieces]
        self.assertEqual(opened(whole), expected)
        self.assertEqual(opened(whole.ljust(13 << 20, b"\xa5")), expected)      # as after the last page of the map
        for record, fault in (
                (b"", FORMAT), (head, FORMAT), (whole[:-1], FORMAT), (bytes(BLOCK) + data, PASS),
                (b"MDRPASS2" + whole[8:], PASS), (permit[:60] + b"?" + whole[61:], PASS),
                (head + data[:150] + b"?" + data[151:], DIGEST), (head + b"MDRFILE1" + data[8:], FORMAT),
                (head + data[:104] + b"\xff" * 4 + data[108:], FORMAT), (head + data[:104] + bytes(4) + data[108:], FORMAT),
                (self.renew(data[:8] + b"?" + data[9:]).ljust(BLOCK, b"\0") + data, OTHER)):
            with self.subTest(record=record[:20], fault=fault):
                self.assertEqual(opened(record)[0], fault)
        self.unit[50 * BLOCK] ^= 1
        self.assertEqual(opened(whole)[0], CHANGED)

    def inside(self, seed, count=90):
        """A disk with partitions of its own, in a file in pieces of the partition. Returns the disk, its table, what it
        holds and where its blocks are."""
        rand = random.Random(seed)
        self.unit = contents(table([entry("super", 6, 40), entry("userdata", 41, 240)], 256), BLOCK, 5)
        whole = contents(table([entry("ios_system", 6, 30), entry("ios_data", 40, 80)], count), BLOCK, seed)
        cuts = [0, *sorted(rand.sample(range(1, count), 20)), count]
        sizes = list(zip(cuts, (b - a for a, b in zip(cuts, cuts[1:]))))
        pieces, at = {}, 1
        for start, blocks in rand.sample(sizes, len(sizes)):
            pieces[start] = (start, at, blocks)
            at += blocks + rand.randrange(3)
        where = [41 + first + i for start, (_, first, blocks) in sorted(pieces.items()) for i in range(blocks)]
        for block, place in enumerate(where):
            self.unit[place * BLOCK:(place + 1) * BLOCK] = whole[block * BLOCK:(block + 1) * BLOCK]
        self.use(self.unit, "userdata")
        fault, disk = self.open(self.make([pieces[start] for start in sorted(pieces)], count))
        self.assertEqual(fault, OK)
        found = Table()
        self.assertEqual(self.code.mdr_disk_table(disk, self.page, found), 0)
        return disk, found, bytes(whole), where

    def test_disk_in_a_file(self):
        """The table of the disk in the file, and its partitions. The tables reach over the ends of pieces."""
        for seed in range(40):
            disk, found, whole, _ = self.inside(seed)
            names = [bytes(memoryview(p.name)).decode("utf-16-le").rstrip("\0") for p in found.list[:found.count]]
            self.assertEqual(names, ["ios_system", "ios_data"])
            for row in found.list[:found.count]:
                part = Disk()
                self.assertTrue(self.code.mdr_disk_part(part, disk, found, row))
                self.assertEqual((part.blocks, part.writable), (row.blocks, False))
                expected = whole[row.first * BLOCK:(row.first + row.blocks) * BLOCK]
                self.assertEqual(self.read(part, 0, row.blocks), (DONE, expected))
                self.assertEqual(self.read(part, 3, 9), (DONE, expected[3 * BLOCK:12 * BLOCK]))
                for first, blocks in ((row.blocks, 1), (row.blocks - 1, 2), (0, row.blocks + 1)):
                    self.assertEqual(self.read(part, first, blocks), (OUTSIDE_DISK, b""))

    def test_writes_to_a_disk_in_a_file(self):
        """A partition of the file takes writes at its own blocks and nowhere else."""
        disk, found, _, where = self.inside(3)
        before = bytes(self.unit)
        self.units[0] = (bytearray(before), BLOCK)
        self.device = Cached(self.code, self.units)
        disk.queue, part = self.device.queue, Disk()
        disk.unit = self.device.unit(0)
        row = found.list[1]
        self.assertTrue(self.code.mdr_disk_part(part, disk, found, row))
        data, done = random.Random(9).randbytes(row.blocks * BLOCK), c_uint64()

        def give(_, offset, out, count):
            ctypes.memmove(out, data[offset:offset + count], count)
            return True

        def write():
            return self.code.mdr_disk_write(part, 0, row.blocks, True, self.page, Sink(give), None, done)
        self.assertEqual(write(), LOCKED)
        self.assertTrue(self.code.mdr_disk_unlock(part))
        self.assertEqual((write(), done.value), (DONE, len(data)))
        expected = bytearray(before)
        for i in range(row.blocks):
            place = where[row.first + i]
            expected[place * BLOCK:(place + 1) * BLOCK] = data[i * BLOCK:(i + 1) * BLOCK]
        self.assertEqual(self.units[0][0], expected)

    def test_tables_do_not_mix(self):
        """The table in the file says nothing about the unit, and the one of the unit nothing about the file."""
        disk, found, _, _ = self.inside(4)
        part, extent, unit = Disk(), Extent(), Table()
        self.assertFalse(self.code.mdr_disk_partition(part, extent, self.device.queue, found, found.list[0]))
        self.assertEqual(self.code.mdr_table_read(self.device.queue, self.device.unit(0), self.page, unit), 0)
        self.assertFalse(self.code.mdr_disk_part(part, disk, unit, unit.list[0]))
        self.assertFalse(self.code.mdr_disk_part(part, disk, found, found.list[2]))
        self.assertFalse(self.code.mdr_disk_part(part, disk, found, unit.list[0]))
        self.assertTrue(self.code.mdr_disk_part(part, disk, found, found.list[0]))
        self.assertFalse(self.code.mdr_disk_part(part, part, found, found.list[0]))     # of another size
        self.device.reads, self.device.fail_at = [], 0
        self.assertEqual(self.code.mdr_disk_table(disk, self.page, unit), 1)
        self.device.restart()
        self.assertEqual((self.code.mdr_disk_table(disk, self.page, unit), unit.count), (1, 0))
        self.assertFalse(self.code.mdr_disk_part(part, disk, found, found.list[0]))

    def test_sha256(self):
        def digest(*parts):
            total, out = Sum(), ctypes.create_string_buffer(32)
            self.code.mdr_sha256_start(ctypes.byref(total))
            for part in parts:
                self.code.mdr_sha256_add(ctypes.byref(total), part, c_size_t(len(part)))
            self.code.mdr_sha256_end(ctypes.byref(total), out)
            return out.raw
        data = random.Random(3).randbytes(100_000)
        for size in (*range(200), len(data)):
            self.assertEqual(digest(data[:size]), hashlib.sha256(data[:size]).digest())
            self.assertEqual(digest(data[:size // 3], data[size // 3:size]), hashlib.sha256(data[:size]).digest())

    def test_pieces(self):
        part = bytes(self.unit[41 * BLOCK:121 * BLOCK])
        whole = b"".join(part[first * BLOCK:(first + count) * BLOCK] for _, first, count in self.pieces)
        self.assert_reads(self.map(), whole)
        self.assert_reads(self.map([(0, 0, 80)], 80), part)
        self.assert_reads(self.map([(i, 79 - i, 1) for i in range(80)], 80),
                          b"".join(part[i * BLOCK:(i + 1) * BLOCK] for i in reversed(range(80))))

    def test_any_order(self):
        """Files cut into pieces at random. One more block for a piece is always one too many."""
        part = self.unit[41 * BLOCK:121 * BLOCK]
        for seed in range(300):
            rand = random.Random(seed)
            cuts = [0, *sorted(rand.sample(range(1, 80), rand.randrange(40))), 80]
            places = list(zip(cuts, (b - a for a, b in zip(cuts, cuts[1:]))))
            rand.shuffle(places)
            pieces, start = [], 0
            for first, count in places:
                pieces.append((start, first, count))
                start += count
            fault, disk = self.open(self.map(pieces, 80))
            self.assertEqual(fault, OK)
            self.assertEqual(self.read(disk, 0, 80), (DONE, b"".join(
                bytes(part[first * BLOCK:(first + count) * BLOCK]) for first, count in places)))
            at = rand.randrange(len(pieces))
            longer = [(start + (i > at), first, count + (i == at)) for i, (start, first, count) in enumerate(pieces)]
            self.assert_fault(OUTSIDE if sum(longer[at][1:]) > 80 else OVERLAP, longer, 81)

    def test_extents_refused(self):
        def change(at, piece):
            return [*self.pieces[:at], piece, *self.pieces[at + 1:]]
        for fault, pieces in ((HOLE, change(0, (1, 30, 1))),                # the file starts later
                              (HOLE, change(2, (4, 33, 4))), (HOLE, change(3, (9, 1, 2))),
                              (HOLE, self.pieces[:-1]),                     # and ends earlier
                              (OVERLAP, change(2, (2, 32, 5))), (OVERLAP, change(5, (12, 8, 2))),
                              (OVERLAP, change(0, (0, 31, 2))),             # shares its last block with the third
                              (OVERLAP, change(1, (2, 36, 1))), (OVERLAP, change(1, (2, 30, 1))),
                              (OVERLAP, change(5, (13, 2, 1))),
                              (OUTSIDE, [*self.pieces, (14, 50, 1)]), (OUTSIDE, change(1, (2, 7, 0))),
                              (OUTSIDE, change(4, (11, 79, 2))), (OUTSIDE, change(4, (11, 80, 2))),
                              (OUTSIDE, change(4, (11, 2**64 - 1, 2))), (OUTSIDE, change(4, (11, 2**64 - 41, 2))),
                              (OUTSIDE, change(4, (11, 1, 2**64 - 1)))):
            with self.subTest(pieces=pieces):
                self.assert_fault(fault, pieces)
        self.assert_fault(OVERLAP, [(0, 0, 80), (80, 0, 80)], 160)
        self.assert_fault(HOLE, blocks=15)
        self.assert_fault(OUTSIDE, blocks=13)
        self.assert_fault(OUTSIDE, blocks=0)

    def test_content_refused(self):
        """An extent that was never written, shared, compressed or encrypted does not hold the bytes of the file."""
        for bit in range(32):
            if 1 << bit not in (LAST, MERGED):
                self.assert_fault(FLAGS, flags=1 << bit | LAST)
        self.assertEqual(self.open(self.map(flags=LAST | MERGED))[0], OK)

    def test_header_refused(self):
        for fields in ({"magic": b"MDRFILE1"}, {"count": 5}, {"count": 7}, {"count": 0}, {"count": 2**32 - 1},
                       {"tail": b"\0"}, {"tail": bytes(24)}):
            self.assert_fault(FORMAT, **fields)
        self.assert_fault(FORMAT, [])
        for name in ("disk", "partition"):
            value = bytes(getattr(self.found, name) if name == "disk" else self.partition.id)
            for at in (0, 15):
                other = bytearray(value)
                other[at] ^= 1
                self.assert_fault(PARTITION, **{name: bytes(other)})
        self.assert_fault(PARTITION, partition=bytes(self.found.list[0].id))
        for fields in ({"first": 42}, {"first": 40}, {"last": 119}, {"last": 121}, {"block_bytes": 512}):
            self.assert_fault(PARTITION, **fields)
        data, permit = both = self.map()
        self.assertEqual(self.open(both, room=6)[0], OK)
        self.assertEqual(self.open(both, room=5)[0], FORMAT)
        for size in range(len(data)):
            self.assertEqual(self.open((data[:size], permit))[0], FORMAT)
        for missing in range(7):
            words = [Disk(), (Extent * 6)(), self.device.queue, self.page, Table(), data, permit]
            words[missing] = None
            self.assertEqual(self.code.mdr_file_open(*words[:2], 6, *words[2:6], len(data), words[6], len(permit)),
                             PASS if missing == 6 else FORMAT)

    def test_damage(self):
        data, permit = self.map()
        for at in range(len(data)):
            damaged = bytearray(data)
            damaged[at] ^= 1 << at % 8
            self.assertIn(self.open((bytes(damaged), permit))[0], (FORMAT, DIGEST))

    def test_head(self):
        """The witness has to cover every checkpoint. On zoned flash they can be further behind."""
        self.assert_fault(HEAD, head=0)
        self.assert_fault(HEAD, head=8193)                # one block more than 32 MiB
        self.assert_fault(HEAD, head=2**32 - 1)
        self.assert_fault(PARTITION, head=81)             # of 80
        self.assertEqual(self.open(self.map(head=80))[0], OK)

    def test_pass(self):
        """The map stays and the pass is made for each switch. It has to be whole, of now and for this map."""
        data, first = self.map()
        self.assertEqual(self.open((data, first))[0], OK)
        # The other system ran, and wrote something outside of the file.
        self.units[0][0][(41 + 60) * BLOCK] ^= 1
        self.assert_refused(CHANGED, (data, first))
        second = self.renew(data)
        self.assertNotEqual(first, second)
        self.assertEqual(self.open((data, second))[0], OK)
        # Cut off while it was written: the old one is there in part, or nothing behind the new part
        for size in range(len(second)):
            self.assert_refused(PASS, (data, second[:size]))
            self.assert_refused(PASS, (data, second[:size].ljust(len(second), b"\0")))
            if second[size:] != first[size:] and second[:size] != first[:size]:
                self.assert_refused(PASS, (data, second[:size] + first[size:]))
        for at in range(len(second)):
            damaged = bytearray(second)
            damaged[at] ^= 1 << at % 8
            self.assert_refused(PASS, (data, bytes(damaged)))
        for other in (second + b"\0", file_pass(data, second[72:], b"MDRPASS2"), data[:104], b""):
            self.assert_refused(PASS, (data, other))

    def test_other_map(self):
        """A pass is for one map. Another with the same file system and the same places needs its own."""
        data, permit = self.map()
        for other in (self.map(self.pieces[:-1], 13), self.map(flags=LAST), self.map(head=2)):
            self.assert_refused(OTHER, (data, other[1]))
            self.assert_refused(OTHER, (other[0], permit))
            self.assertEqual(self.open(other)[0], OK)

    def test_lost_link(self):
        data = self.map()
        _, disk = self.open(data)
        self.device.restart()
        self.assertEqual(self.read(disk, 0, 1), (GONE, b""))
        self.assertEqual(self.open(data)[0], OK)

    def test_failed_reads(self):
        """Every request that the check makes fails once."""
        data = self.map()
        self.device.reads = []
        self.assertEqual(self.open(data)[0], OK)
        count, faults = len(self.device.reads), set()
        for self.device.fail_at in range(count):
            self.device.reads = []
            fault, disk = self.open(data)
            faults.add(fault)
            self.assertEqual(disk.blocks, 0)
        # Without its table a unit has no partitions.
        self.assertEqual(faults, {PARTITION, READ})
        self.device.fail_at, self.device.silent = None, 7
        self.assertEqual(self.open(data)[0], READ)

    def test_witness(self):
        """A pass ends with any change of the places that a mounted file system or an update would change."""
        data = self.map()
        userdata, system = self.units[0][0], self.units[4][0]
        for unit, at in ((userdata, 41 * BLOCK), (userdata, 121 * BLOCK - 1), (system, 7 * BLOCK),
                         (system, 23 * BLOCK - 1), (system, 23 * BLOCK), (system, 39 * BLOCK - 1)):
            unit[at] ^= 1
            self.assertEqual(self.open(data)[0], CHANGED)
            self.assertEqual(self.open(self.map())[0], OK)
            unit[at] ^= 1
        self.assertEqual(self.open(data)[0], OK)
        # Its neighbors may change.
        for unit, at in ((userdata, 41 * BLOCK - 1), (system, 7 * BLOCK - 1), (system, 39 * BLOCK)):
            unit[at] ^= 1
            self.assertEqual(self.open(data)[0], OK)
        # The update took the other slot: what was in one is now in the other.
        a, b = (slice(first * BLOCK, (last + 1) * BLOCK) for first, last in VBMETA.values())
        system[a], system[b] = system[b], system[a]
        self.assertEqual(self.open(data)[0], CHANGED)
        self.assert_refused(CHANGED, (data[0], file_pass(data[0], bytes(32))))

    def test_places_of_the_witness(self):
        """A partition that is missing or there twice proves nothing."""
        data = self.map()
        a, b = (entry(name, *place) for name, place in VBMETA.items())
        for entries in ((a,), (b,), (), (a, b, entry("vbmeta_a", 39, 39)), (a, b, entry("vbmeta_b", 39, 39))):
            self.units[4] = contents(table(entries, 48), BLOCK, 11), BLOCK
            self.assertEqual(self.open(data)[0], PARTITION)
        for other in (self.units[0][0], contents(table([a], 48), BLOCK, 11), contents(table([b], 48), BLOCK, 11)):
            self.units.update({4: (contents(table([a, b], 48), BLOCK, 11), BLOCK), 5: (other, BLOCK)})
            self.assertEqual(self.open(data)[0], PARTITION)
        self.units[5] = contents(table([entry("boot_a", 6, 20)], 48), BLOCK, 11), BLOCK
        self.assertEqual(self.open(data)[0], OK)

    def test_long_partition(self):
        """The witness has the first 32 MiB. The rest of the partition is not read."""
        blocks = (32 << 20) // BLOCK
        unit = bytearray(table([entry("userdata", 6, 5 + blocks + 64)], blocks + 128))
        self.use(unit, "userdata")
        data = self.map([(0, blocks + 9, 1), (1, blocks + 1, 2)], 3)
        for at, fault in ((6 * BLOCK, CHANGED), ((6 + blocks) * BLOCK - 1, CHANGED), ((6 + blocks) * BLOCK, OK)):
            unit[at] ^= 1
            self.assertEqual(self.open(data)[0], fault)
            unit[at] ^= 1

    def test_other_table(self):
        """The partition moved, shrank, grew or was made again."""
        data = self.map()
        for other in (entry("userdata", 42, 120), entry("userdata", 41, 119), entry("userdata", 41, 121)):
            self.use(table([entry("super", 6, 40), other], 128), "userdata")
            self.assertEqual(self.open(data)[0], PARTITION)
        self.use(self.unit, "userdata")
        self.assertEqual(self.open(data)[0], OK)

    def test_many_extents(self):
        """As many pieces as a map can have, none next to the one before it in the file. Each is read back."""
        count = 524288
        self.assertIn(f"MDR_FILE_EXTENTS = {count},", (PACKAGE / "links/FileMap.h").read_text("utf8"))
        unit = contents(table([entry("userdata", 64, 64 + 2 * count)], 2 * count + 128, 512), 512, 6)
        self.use(unit, "userdata", 512)
        places = list(range(0, 2 * count, 2))
        random.Random(7).shuffle(places)
        pieces = [(i, place, 1) for i, place in enumerate(places)]
        fault, disk = self.open(self.map(pieces, count))
        self.assertEqual((fault, disk.count), (OK, count))
        result, data = self.read(disk, 0, count)
        self.assertEqual((result, len(data)), (DONE, count * 512))
        view = memoryview(unit)
        self.assertTrue(all(data[i * 512:(i + 1) * 512] == view[(64 + p) * 512:(65 + p) * 512]
                            for i, p in enumerate(places)))
        for first in (0, 1, 12345, 400000, count - 1):
            self.assertEqual(self.read(disk, first, 1), (DONE, data[first * 512:(first + 1) * 512]))
        pieces[40000] = (40000, places[500000], 1)
        self.assertEqual(self.open(self.map(pieces, count))[0], OVERLAP)


@unittest.skipUnless(all(TOOLS), "needs mke2fs and debugfs of e2fsprogs")
class Ext4(Base):
    """Files in a file system that other programs made, with the places that those programs report"""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.out = Path(temp.name)
        self.image = self.out / "image"
        with self.image.open("wb") as file:
            file.truncate(4096 * BLOCK)
        subprocess.run([TOOLS[0], "-q", "-t", "ext4", "-b", str(BLOCK), self.image], check=True)

    def debugfs(self, *commands):
        """Run commands that change the image. debugfs reports errors only in its output."""
        script = self.out / "script"
        script.write_text("".join(line + "\n" for line in commands))
        done = subprocess.run([TOOLS[1], "-w", "-f", script, self.image], check=True, capture_output=True, text=True,
                              cwd=self.out)
        errors = [line for line in done.stderr.splitlines() if not line.startswith("debugfs 1.")]
        self.assertEqual(errors, [])

    def extents(self, name):
        """What FIEMAP would say about the file: its extents, its blocks and the flags"""
        def ask(command):
            return subprocess.run([TOOLS[1], "-R", command, self.image], check=True, capture_output=True,
                                  text=True).stdout
        lines = re.findall(r"^ *\d+/ *\d+ +\d+/ *\d+ +(\d+) - +\d+ +(\d+) - +\d+ +(\d+) *(\w*)", ask(f"ex -l {name}"),
                           re.M)
        flags = UNWRITTEN if any(word == "Uninit" for *_, word in lines) else 0
        size = int(re.search(r"Size: (\d+)", ask(f"stat {name}")).group(1))
        self.assertEqual(size % BLOCK, 0)
        return [tuple(map(int, line[:3])) for line in lines], size // BLOCK, flags

    def fragment(self, **files):
        """Write the files into an image whose free blocks lie between many small files."""
        (self.out / "small").write_bytes(random.Random(8).randbytes(3 * BLOCK))
        for name, data in files.items():
            (self.out / name).write_bytes(data)
        self.debugfs(*(f"write small s{i}" for i in range(900)), *(f"rm s{i}" for i in range(0, 900, 2)),
                     *(f"write {name} {name}" for name in files))

    def attach(self):
        """Put the image into a partition and start the device with it."""
        data = self.image.read_bytes()
        end = 64 + len(data) // BLOCK
        unit = table([entry("super", 6, 63), entry("userdata", 64, end - 1)], end + 32)
        unit[64 * BLOCK:end * BLOCK] = data
        self.use(unit, "userdata")

    def test_fragmented_file(self):
        disk = random.Random(9).randbytes(5 << 20)
        self.fragment(disk=disk)
        pieces, blocks, flags = self.extents("disk")
        self.assertGreater(len(pieces), 300)
        self.attach()
        self.assert_reads(self.make(pieces, blocks, flags=flags), disk)

    def test_sparse_file(self):
        """debugfs leaves out blocks of zeros. A reserved block has a place, and something else is in it."""
        data = random.Random(10).randbytes(4 * BLOCK)
        self.fragment(holes=data + bytes(3 * BLOCK) + data, ends=data + bytes(BLOCK), reserved=data)
        self.debugfs("fallocate reserved 4 9", "set_inode_field reserved size 40960")
        names = {"holes": HOLE, "ends": HOLE, "reserved": FLAGS}
        maps = {name: self.extents(name) for name in names}
        self.attach()
        for name, fault in names.items():
            pieces, blocks, flags = maps[name]
            self.assertEqual(self.open(self.make(pieces, blocks, flags=flags))[0], fault)

    def test_changes_of_the_file_system(self):
        """The file is deleted, others take its blocks, and the system comes back with a file at the same places."""
        disk, other = (random.Random(seed).randbytes(5 << 20) for seed in (12, 13))
        self.fragment(disk=disk)
        pieces, blocks, flags = self.extents("disk")
        self.attach()
        sealed = self.make(pieces, blocks, flags=flags)
        self.assert_reads(sealed, disk)
        (self.out / "other").write_bytes(other)
        for command in ("rm disk", "write other other", "write small last"):
            self.debugfs(command)
            self.attach()
            self.assertEqual(self.open(sealed)[0], CHANGED)
        # A new pass without a look at the file would read the bytes of the other one. So the pass must not be made
        # before the file was compared with the map.
        taken, disk = self.open((sealed[0], self.renew(sealed[0])))
        self.assertEqual(taken, OK)
        self.assertNotEqual(self.read(disk, 0, 1)[1], (self.out / "disk").read_bytes()[:BLOCK])
        pieces, blocks, flags = self.extents("other")
        self.assert_reads(self.make(pieces, blocks, flags=flags), other)


if __name__ == "__main__":
    unittest.main()
