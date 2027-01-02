# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Ask install/InstallCheck.c about made-up phones. One that is right is taken, and each single wrong thing is named."""
import ctypes
from ctypes import c_char, c_char_p, c_uint, c_uint8, c_uint32, c_uint64
import random
import tempfile
import tomllib
import unittest
import uuid

from sequence import ROOT
from storage_fixture import PAGE, Device, Sparse, Table, entry, load, table

(DEVICE, RELEASE, CAPACITY, LOCKED, BATTERY, SLOT, UPDATE, COMMAND, READ, TABLE, LAYOUT, FILES, ZONES, ENCRYPTION,
 SPACE) = (1 << bit for bit in range(15))
NO, YES = 1, 2
MIB, GIB, GB = 1 << 20, 1 << 30, 10**9
BLOCK = 4096
SUPER = 13 * GIB
SMALL = {"xbl_a": 8 * MIB, "misc": MIB, "metadata": 64 * MIB}
SLOTS = {"vbmeta": 64 << 10, "boot": 96 * MIB, "recovery": 100 * MIB}
STOCK = tomllib.loads((ROOT / "tools/stock.toml").read_text("utf8"))["release"]


class Facts(ctypes.Structure):
    _fields_ = [("device", c_char_p), ("release", c_char_p), ("unlocked", c_uint), ("battery", c_uint32),
                ("current_slot", c_char), ("next_slot", c_char), ("successful", c_uint), ("merged", c_uint),
                ("committed", c_uint), ("no_command", c_uint), ("f2fs", c_uint), ("conventional", c_uint),
                ("covered", c_uint), ("data_bytes", c_uint64), ("free_bytes", c_uint64), ("section_bytes", c_uint64),
                ("head_bytes", c_uint64), ("free_segments", c_uint32), ("ovp_segments", c_uint32),
                ("entry_bytes", c_uint64)]


class Result(ctypes.Structure):
    _fields_ = [("problems", c_uint32), ("unit", c_uint8), ("fault", c_uint), ("partition", c_char_p),
                ("reserve", c_uint64), ("room", c_uint64), ("ready", c_uint64), ("sizes", c_uint32),
                ("ready_sizes", c_uint32)]


def unit(size, parts, block=BLOCK):
    """A unit with these partitions one after the other, as (name, bytes). None takes what is left at the end."""
    blocks, at, listing = size // block, 2 + PAGE // block, []
    for number, (name, length) in enumerate(parts):
        last = blocks - PAGE // block - 2 if length is None else at + length // block - 1
        listing.append(entry(name, at, last, identity=uuid.uuid5(uuid.NAMESPACE_URL, f"{number} {name} {size}")))
        at = last + 1
    return table(listing, blocks, block, data=Sparse(blocks * block)), block


class InstallCheck(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(temp.cleanup)
        cls.code = code = load(temp.name, ["StorageDisk", "../install/InstallCheck"],
                               ["mdr_install_check", "mdr_install_sizes"])
        code.mdr_install_check.argtypes = [ctypes.POINTER(Result), ctypes.POINTER(Facts), ctypes.c_void_p, c_char_p,
                                           ctypes.POINTER(Table)]
        code.mdr_install_check.restype = None
        cls.sizes = list((c_uint64 * 4).in_dll(code, "mdr_install_sizes"))

    def setUp(self):
        self.phone(512)

    def phone(self, sold, data=None, other=None, free=0.9, block=BLOCK, total=0):
        """Make the units of a phone with this many GB in all and the facts that Android would give for it."""
        data = data or [("super", SUPER), *SMALL.items(), ("userdata", None)]
        other = other or [(f"{name}_{slot}", size) for name, size in SLOTS.items() for slot in "ab"]
        self.units = {1: unit(8 * MIB, [("xbl_config", MIB)]), 4: unit(2 * GIB, other)}
        rest = (total or sold * GB) - sum(len(media) for media, _ in self.units.values())
        self.units[0] = unit(rest, data, block)
        taken = sum(size for name, size in data if size)
        size = len(self.units[0][0]) // block * block - taken - (2 * PAGE + 3 * block)
        self.facts = {
            "device": b"madrid", "release": STOCK.encode(), "unlocked": YES, "battery": 80, "current_slot": b"b",
            "next_slot": b"b", "successful": YES, "merged": YES, "committed": YES, "no_command": YES, "f2fs": YES,
            "conventional": YES, "covered": YES, "data_bytes": size, "free_bytes": int(size * free),
            "section_bytes": 2 * MIB, "head_bytes": 6 * MIB, "free_segments": int(size * free) // (2 * MIB),
            "ovp_segments": 1000, "entry_bytes": 90 * MIB}

    def check(self, prepare=None, **facts):
        device, result = Device(self.code, self.units), Result()
        if prepare:
            prepare(device)
        ctypes.memset(ctypes.byref(result), 0xa5, ctypes.sizeof(result))
        self.code.mdr_install_check(result, Facts(**{**self.facts, **facts}), device.queue,
                                    ctypes.create_string_buffer(PAGE), Table())
        self.requests = len(device.reads)
        return result

    def refuse(self, problems, partition=None, **facts):
        result = self.check(**facts)
        self.assertEqual((bin(result.problems), result.partition), (bin(problems), partition))
        if problems & (READ | TABLE | LAYOUT | FILES):
            self.assertEqual((result.room, result.ready, result.sizes, result.ready_sizes), (0, 0, 0, 0))
        return result

    def test_each_capacity(self):
        """What is offered on an empty phone, and that a full one or a small one gets less or nothing"""
        self.assertEqual(self.sizes, [64 * GIB, 128 * GIB, 256 * GIB, 512 * GIB])
        for sold, free, sizes in ((256, 0.9, 2), (256, 0.5, 1), (256, 0.4, 0), (512, 0.95, 3), (512, 0.6, 2),
                                  (512, 0.3, 1), (1024, 0.95, 4), (1024, 0.5, 3), (1024, 0.2, 0)):
            with self.subTest(sold=sold, free=free):
                self.phone(sold, free=free)
                result = self.check()
                self.assertEqual((result.problems, result.sizes), (0 if sizes else SPACE, sizes))
                self.assertEqual(result.ready_sizes, sizes)
                left = self.facts["free_bytes"] - result.room
                self.assertGreaterEqual(left, max(SUPER, self.facts["data_bytes"] * 15 // 100 - 100))
                self.assertLess(left - result.reserve, 2 * MIB)

    def test_reserve(self):
        """The larger one of super and 15 percent stays free, to the byte."""
        self.phone(512, [("super", 90 * GIB), *SMALL.items(), ("userdata", None)])
        for free, sizes in ((154 * GIB, 1), (154 * GIB - 1, 0), (218 * GIB, 2), (218 * GIB - 1, 1)):
            result = self.check(free_bytes=free)
            self.assertEqual((result.reserve, result.sizes, result.problems), (90 * GIB, sizes, 0 if sizes else SPACE))
        self.phone(512)
        share = self.facts["data_bytes"] // 100 * 15
        for free, sizes in ((share + 64 * GIB, 1), (share + 64 * GIB - 1, 0)):
            result = self.check(free_bytes=free)
            self.assertEqual((result.reserve, result.sizes), (share, sizes))

    def test_room(self):
        """Compare the sums with another way to write them, also with large sections and a fragmented disk."""
        made = random.Random(7)
        for _ in range(300):
            data, section = self.facts["data_bytes"], 2 * MIB << made.choice((0, 0, 1, 5))
            free, segments = made.randrange(data + 1), made.randrange(1, data // (2 * MIB) + 1)
            kept = made.randrange(1, 20000)
            result = self.check(free_bytes=free, section_bytes=section, free_segments=segments, ovp_segments=kept)
            room = max(0, free - max(SUPER, data // 100 * 15)) // section * section
            ready = min(room, max(0, segments - 2 * kept) * 2 * MIB // section * section)
            self.assertEqual((result.room, result.ready), (room, ready))
            self.assertEqual((result.sizes, result.ready_sizes),
                             tuple(sum(size <= most for size in self.sizes) for most in (room, ready)))
            self.assertEqual(result.problems, 0 if result.sizes else SPACE)

    def test_wrong_answers(self):
        """Each one is named alone."""
        for problem, name, *values in (
                (DEVICE, "device", b"popsicle", b"madri", b"madrid2", b"Madrid", b""),
                (RELEASE, "release", b"OS4.0.38.0.XEOCNXM", STOCK[:-1].encode(), STOCK.encode() + b".1", b""),
                (LOCKED, "unlocked", NO, 3), (BATTERY, "battery", 49, 101),
                (SLOT, "current_slot", b"a", b"c", b"B"), (SLOT, "next_slot", b"a", b"c"), (SLOT, "successful", NO),
                (UPDATE, "merged", NO), (UPDATE, "committed", NO), (COMMAND, "no_command", NO), (FILES, "f2fs", NO),
                (ZONES, "conventional", NO), (ENCRYPTION, "covered", NO),
                (FILES, "section_bytes", MIB, 3 * MIB, 2 * MIB + 1, 1 << 63),
                (FILES, "head_bytes", 32 * MIB + 1, 2**64 - 1), (FILES, "free_bytes", 2**64 - 1),
                (FILES, "free_segments", 2**32 - 1)):
            for value in values:
                with self.subTest(name, value=value):
                    self.refuse(problem, **{name: value})
        for facts in ({"head_bytes": 32 * MIB}, {"battery": 50}, {"battery": 100},
                      {"current_slot": b"a", "next_slot": b"a"}):
            self.assertEqual(self.check(**facts).problems, 0, facts)
        self.refuse(SLOT, current_slot=b"c", next_slot=b"c")

    def test_nothing_is_taken_for_granted(self):
        """Whatever could not be read is zero, and that alone is refused. Without any fact each question is open."""
        for name, kind in Facts._fields_:
            with self.subTest(name):
                self.assertTrue(self.check(**{name: kind()}).problems)
        self.facts = {}
        self.refuse(DEVICE | LOCKED | BATTERY | SLOT | UPDATE | COMMAND | LAYOUT | FILES | ZONES | ENCRYPTION,
                    b"recovery_a")

    def test_capacity(self):
        """The units together have less than what the phone is sold with, or up to as many GiB."""
        for sold in (256, 512, 1024):
            for total, known in ((sold * 900000000, True), (sold * 900000000 - BLOCK, False), (sold * GIB, True),
                                 (sold * GIB + BLOCK, False)):
                with self.subTest(total=total):
                    self.phone(sold, total=total)
                    self.assertEqual(sum(len(media) for media, _ in self.units.values()), total)
                    self.assertEqual(self.check().problems & CAPACITY, 0 if known else CAPACITY)
        for sold in (128, 400, 800, 2048):
            self.phone(sold)
            self.assertEqual(self.check().problems & CAPACITY, CAPACITY)

    def test_partitions(self):
        data = [("super", SUPER), *SMALL.items(), ("userdata", None)]
        other = [(f"{name}_{slot}", size) for name, size in SLOTS.items() for slot in "ab"]
        # Each one that is needed, under another name
        for index, (name, size) in enumerate([*data, *other]):
            if name == "xbl_a":
                continue
            with self.subTest(missing=name):
                parts = [*data, *other]
                parts[index] = (name + "x", size)
                self.phone(512, parts[:len(data)], parts[len(data):])
                self.refuse(LAYOUT, name.encode())
        # A name that is there twice: on one unit, on two units, and on one unit twice and on another once
        for parts in ([("misc", MIB), *data], [("vbmeta_b", 64 << 10), *data],
                      [("boot_a", 96 * MIB), ("boot_a", 96 * MIB), *data]):
            with self.subTest(twice=parts[0][0]):
                self.phone(512, parts, other)
                self.refuse(LAYOUT, parts[0][0].encode())
        # The slots of a partition have the same size.
        for index in (1, 3, 5):
            with self.subTest(size=other[index][0]):
                parts = list(other)
                parts[index] = (other[index][0], other[index][1] + BLOCK)
                self.phone(512, data, parts)
                self.refuse(LAYOUT, other[index][0].encode())
        self.phone(512)
        self.assertEqual(self.check(entry_bytes=100 * MIB).problems, 0)
        self.refuse(LAYOUT, b"recovery_a", entry_bytes=100 * MIB + 1)
        self.refuse(LAYOUT, b"userdata", data_bytes=self.facts["data_bytes"] + BLOCK)

    def test_block_size(self):
        """The blocks of F2FS have to be whole blocks of the unit."""
        for block, problems in ((512, 0), (4096, 0), (8192, LAYOUT), (16384, LAYOUT)):
            with self.subTest(block=block):
                self.phone(512, block=block)
                self.refuse(problems, b"userdata" if problems else None)

    def test_damaged_tables(self):
        """Any unit counts, also one without a partition that is needed, and both copies of its table."""
        for number, (media, block) in self.units.items():
            for at in (*list(media.pieces), block + 60):
                with self.subTest(unit=number, at=at):
                    place = max(start for start in media.pieces if start <= at)
                    whole = media.pieces[place]
                    damaged = bytearray(whole)
                    # The last byte of block 0 is part of its mark. The others start with a signature or an entry.
                    damaged[511 if at == 0 else at - place] ^= 1
                    media.pieces[place] = bytes(damaged)
                    result = self.refuse(TABLE)
                    self.assertEqual(result.unit, number)
                    self.assertNotEqual(result.fault, 0)
                    media.pieces[place] = whole
        self.assertEqual(self.check().problems, 0)

    def test_device(self):
        """Every read fails once, and a unit does not answer."""
        self.assertEqual(self.check().problems, 0)
        for at in range(self.requests):
            result = self.check(lambda device: setattr(device, "fail_at", at))
            self.assertEqual((result.problems, result.fault, result.room), (TABLE, 1, 0))
        for number in (0, 2, 4, 31):
            self.assertEqual(self.check(lambda device: setattr(device, "silent", number)).problems, READ)
        result = Result()
        self.code.mdr_install_check(result, Facts(**self.facts), None, ctypes.create_string_buffer(PAGE), Table())
        self.assertEqual(result.problems, READ)


if __name__ == "__main__":
    unittest.main()
