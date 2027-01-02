# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""The Android side of the installation without Android: the records of the file, and what is read from the phone.

tools/install_test.py runs the whole program on a real kernel.
"""
import ctypes
from ctypes import POINTER, c_bool, c_char, c_char_p, c_int, c_size_t, c_uint8, c_uint32, c_uint64, c_ulong, c_void_p
import os
from pathlib import Path
import random
import struct
import sys
import tempfile
import unittest

from sequence import HOST_FLAGS, PACKAGE, ROOT, compile_all, shared_library
from storage_fixture import (PAGE, Device, Disk, Extent, Table, contents, entry, file_map, file_pass, load, table,
                             witness)
from test_install_check import GB, GIB, MIB, NO, SLOTS, SMALL, STOCK, SUPER, YES, Facts, Result, unit

BLOCK, UNKNOWN = 4096, 0
LAST, MERGED, UNWRITTEN, ENCRYPTED = 1, 0x1000, 0x800, 0x80
OK, FORMAT, FLAGS, HOLE, OVERLAP, OUTSIDE, CHANGED, HEAD, OTHER = 0, 1, 5, 6, 7, 8, 9, 10, 12


class Part(ctypes.Structure):
    _fields_ = [("start", c_uint64), ("place", c_uint64), ("bytes", c_uint64), ("flags", c_uint32)]


class Records(unittest.TestCase):
    """install/FileRecord.c against the formats as the fixture writes them"""

    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(temp.cleanup)
        cls.code = code = load(temp.name, ["StorageDisk", "Sha256", "FileMap", "../install/FileRecord"],
                               ["mdr_file_open", "mdr_file_witness", "mdr_map_make", "mdr_pass_make"])
        opened = [POINTER(Extent), c_uint32, c_void_p, c_char_p, POINTER(Table), c_char_p, c_size_t]
        code.mdr_file_open.argtypes = [POINTER(Disk), *opened, c_char_p, c_size_t]
        code.mdr_file_witness.argtypes = [POINTER(Disk), c_char_p, *opened]
        code.mdr_map_make.argtypes = [c_char_p, POINTER(c_size_t), POINTER(Part), c_size_t, c_uint64, POINTER(Table),
                                      c_void_p, c_uint64]
        code.mdr_pass_make.argtypes = [c_char_p, c_char_p, c_char_p]
        code.mdr_pass_make.restype = None

    def setUp(self):
        self.data = contents(table([entry("vbmeta_a", 10, 25), entry("vbmeta_b", 30, 45), entry("userdata", 64, 1999)],
                                   2048), BLOCK, 5)
        self.device = Device(self.code, {3: (self.data, BLOCK)})
        self.found, self.page = Table(), ctypes.create_string_buffer(PAGE)
        self.assertEqual(self.code.mdr_table_read(self.device.queue, self.device.unit(3), self.page, self.found), 0)
        self.place = self.found.list[2]

    def make(self, parts, size, head=6 * BLOCK):
        """The map of a file of size bytes, from (place in the file, place in the partition, bytes, flags)"""
        out, length = ctypes.create_string_buffer(1 << 24), c_size_t()
        fault = self.code.mdr_map_make(out, length, (Part * len(parts))(*parts), len(parts), size, self.found,
                                       ctypes.byref(self.place), head)
        return out.raw[:length.value] if not fault else fault

    def now(self):
        parts = [self.data[first * BLOCK:(last + 1) * BLOCK] for first, last in ((64, 1999), (10, 25), (30, 45))]
        return witness(*parts)

    def test_formats(self):
        chance = random.Random(3)
        for count in (1, 2, 7, 40):
            at, extents, lengths = 0, [], [chance.randrange(1, 9) for _ in range(count)]
            # One free block behind each, so that no two touch
            places = [20 + 10 * i for i in range(count)]
            chance.shuffle(places)
            for place, blocks in zip(places, lengths):
                extents.append((at, place, blocks))
                at += blocks
            # However the file system cuts a piece, and whichever of the two flags it sets, the map is the same.
            whole = [(a * BLOCK, p * BLOCK, n * BLOCK, MERGED) for a, p, n in extents]
            single = [((a + i) * BLOCK, (p + i) * BLOCK, BLOCK, LAST if (a, i) == (0, 0) else 0)
                      for a, p, n in extents for i in range(n)]
            expected = file_map(self.found, self.place, extents, at, head=6)
            self.assertEqual(self.make(whole, at * BLOCK), expected)
            self.assertEqual(self.make(single, at * BLOCK), expected)

            # The code of the kernel names the witness and takes the pass for it.
            seen, listing = ctypes.create_string_buffer(32), (Extent * count)()
            common = listing, count, self.device.queue, self.page, Table(), expected, len(expected)
            disk = Disk()
            self.assertEqual(self.code.mdr_file_witness(disk, seen, *common), OK)
            self.assertEqual((disk.blocks, disk.count, disk.writable), (at, count, False))
            self.assertEqual(seen.raw, self.now())
            allowed = ctypes.create_string_buffer(104)
            self.code.mdr_pass_make(allowed, expected, seen)
            self.assertEqual(allowed.raw, file_pass(expected, seen.raw))
            self.assertEqual(self.code.mdr_file_open(disk, *common, allowed.raw, 104), OK)
            self.assertEqual((disk.blocks, disk.count), (at, count))
            self.data[64 * BLOCK] ^= 1
            self.assertEqual(self.code.mdr_file_open(disk, *common, allowed.raw, 104), CHANGED)

    def test_refusals(self):
        good = (0, 40 * BLOCK, 4 * BLOCK, MERGED)
        for parts, size, head, fault in (
                ([(0, 40 * BLOCK, 4 * BLOCK, UNWRITTEN)], 4, 1, FLAGS), ([good[:3] + (ENCRYPTED,)], 4, 1, FLAGS),
                ([(0, 40 * BLOCK + 512, 4 * BLOCK, 0)], 4, 1, OUTSIDE), ([(0, 40 * BLOCK, 100, 0)], 4, 1, OUTSIDE),
                ([(0, 40 * BLOCK, 0, 0)], 4, 1, OUTSIDE), ([good], 4, 8193, HEAD)):
            with self.subTest(parts=parts, head=head):
                self.assertEqual(self.make(parts, size * BLOCK, head * BLOCK), fault)
        self.assertEqual(self.make([good], 4 * BLOCK + 1), OUTSIDE)
        self.assertEqual(self.make([good], 4 * BLOCK, 100), HEAD)
        # The rest is for the check of the map, which has to follow.
        for parts, size, head, fault in (
                ([good], 5, 1, HOLE), ([(4 * BLOCK, 40 * BLOCK, BLOCK, 0)], 5, 1, HOLE), ([good], 3, 1, OUTSIDE),
                ([good, (4 * BLOCK, 41 * BLOCK, BLOCK, 0)], 5, 1, OVERLAP), ([], 4, 1, FORMAT), ([good], 4, 0, HEAD),
                ([(0, 1934 * BLOCK, 4 * BLOCK, 0)], 4, 1, OUTSIDE)):
            with self.subTest(parts=parts, size=size):
                made, listing = self.make(parts, size * BLOCK, head * BLOCK), (Extent * 4)()
                seen = ctypes.create_string_buffer(32)
                disk = Disk()
                self.assertEqual(self.code.mdr_file_witness(disk, seen, listing, 4, self.device.queue, self.page,
                                                            Table(), made, len(made)), fault)
                self.assertFalse(disk.blocks or disk.count)


class Queue(ctypes.Structure):
    _fields_ = [("generation", c_uint64), ("descriptors_iova", c_uint64), ("data_iova", c_uint64),
                ("descriptors", c_void_p), ("data", c_void_p), ("submit", c_void_p), ("sleep", c_void_p),
                ("context", c_void_p), ("writable", c_bool), ("cached", c_uint32), ("sense", c_uint8 * 4)]


class Unit(ctypes.Structure):
    _fields_ = [("file", c_int), ("block_bytes", c_uint32), ("blocks", c_uint64), ("name", c_char * 32)]


class Window(ctypes.Structure):
    _fields_ = [("file", c_int), ("was_locked", c_bool), ("unit", c_uint8), ("first", c_uint64), ("blocks", c_uint64)]


class Android(ctypes.Structure):
    _fields_ = [("root", c_char_p), ("facts", Facts), ("queue", Queue), ("units", Unit * 32), ("window", Window),
                ("table", Table), ("data_table", Table), ("data", c_void_p), ("model", c_char * 96),
                ("release", c_char * 96), ("page", c_uint8 * (PAGE + 8192))]          # and room for the alignment


SERVICE = """#!/bin/sh
[ "$1 $2" = "call android.hardware.boot.IBootControl/default" ] || exit 1
[ $3 != 7 ] || [ "$4 $5" = "i32 $(cat ROOT/boot/2)" ] || exit 1
printf "Result: Parcel(\\t%08x %08x   '........')\\n" $(cat ROOT/boot/exception) $(cat ROOT/boot/$3)
"""


@unittest.skipUnless(sys.platform == "linux", "reads the phone through the interfaces of Linux")
class Reading(unittest.TestCase):
    """install/Android.c in a folder that looks like the root of a phone. Only the device mapper is not a file."""

    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        sources = [PACKAGE / "install/Android.c", PACKAGE / "install/InstallCheck.c", PACKAGE / "links/StorageDisk.c",
                   PACKAGE / "links/PartitionTable.c", ROOT / "tests/install_ioctl.c"]
        objects = compile_all(sources, ["-O2", "-Dioctl=test_ioctl", *HOST_FLAGS], temp.name)
        cls.code = code = ctypes.CDLL(str(shared_library(temp.name, "install", objects)))
        code.mdr_android_read.argtypes, code.mdr_android_read.restype = [c_void_p, c_char_p], None
        code.mdr_android_close.argtypes, code.mdr_android_close.restype = [c_void_p], None
        code.mdr_install_check.argtypes = [POINTER(Result), POINTER(Facts), c_void_p, c_void_p, c_void_p]
        code.mdr_install_check.restype = None
        code.mdr_android_partition.argtypes = [c_void_p, c_char_p, POINTER(Disk), POINTER(Extent)]
        code.mdr_android_unlock.argtypes = [c_void_p, c_void_p, c_uint64, c_uint64]
        code.mdr_android_partition.restype = code.mdr_android_unlock.restype = c_bool
        code.mdr_android_lock.argtypes, code.mdr_android_lock.restype = [c_void_p], None
        code.mdr_queue_write.argtypes = [c_void_p, c_void_p, c_uint64, c_uint32, c_void_p, c_bool]
        code.mdr_queue_flush.argtypes = [c_void_p, c_void_p]
        code.mdr_queue_write.restype = code.mdr_queue_flush.restype = c_bool
        cls.Answer = ctypes.CFUNCTYPE(c_int, c_ulong, c_void_p)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.size = 254 * 10**9 // MIB * MIB
        self.media = {0: unit(self.size, [("super", SUPER), *SMALL.items(), ("userdata", None)])[0],
                      4: unit(2 * GB // MIB * MIB, [(f"{name}_{slot}", size) for name, size in SLOTS.items()
                                                  for slot in "ab"])[0]}
        start = 2 + PAGE // BLOCK + (SUPER + sum(SMALL.values())) // BLOCK
        self.misc = (2 + PAGE // BLOCK + (SUPER + SMALL["xbl_a"]) // BLOCK) * BLOCK
        self.sectors = (self.size // BLOCK - PAGE // BLOCK - 1 - start) * 8
        for number, name in ((0, "sda"), (4, "sdb")):
            self.disk(f"0:0:0:{number}", name, len(self.media[number]))
            self.media[number].save(self.root / f"dev/block/{name}")
        # A disk on USB has a unit 0 as well. Nothing of it may be used.
        self.disk("1:0:0:0", "sdc", 1 << 30)
        self.write("sys/devices/0:0:0:0/block/sda/sda5/start", start * 8)
        self.write("sys/devices/0:0:0:0/block/sda/sda5/size", self.sectors)
        self.write("sys/devices/0:0:0:0/block/sda/sda5/dev", "259:13")
        self.link("sys/class/block/sda5", "../../devices/0:0:0:0/block/sda/sda5")
        self.write("sys/class/block/dm-5/dev", "254:5")
        self.link("sys/class/block/dm-5/slaves/sda5", "../../sda5")
        self.write("sys/fs/f2fs/features/pin_file", "supported")
        self.write("sys/fs/f2fs/dm-5/free_segments", 100000)
        self.write("sys/fs/f2fs/dm-5/ovp_segments", 600)
        self.write("sys/class/power_supply/battery/capacity", 80)
        self.write("proc/bootconfig", 'androidboot.slot_suffix_x = "_a"\nandroidboot.slot_suffix = "_b"\n'
                   'androidboot.vbmeta.device_state = "unlocked"\n')
        self.mounts = ("/dev/block/dm-1 / ext4 ro 0 0\n/dev/block/dm-4 /data ext4 rw 0 0\n"
                       "/dev/block/mapper/userdata /data f2fs rw,seclabel,inlinecrypt 0 0\n"
                       "/dev/block/dm-5 /data/user/0 f2fs rw,checkpoint=disable:0 0 0\n")
        self.write("proc/mounts", self.mounts)
        (self.root / "data").mkdir()
        (self.root / "metadata/ota").mkdir(parents=True)
        self.link("dev/block/mapper/userdata", "../dm-5")
        self.write("dev/device-mapper", "")
        self.superblock()
        for call, value in {"exception": 0, 1: 1, 2: 1, 4: 0, 7: 1}.items():
            self.write(f"boot/{call}", value)
        self.write("system/bin/service", SERVICE.replace("ROOT", str(self.root)), 0o755)
        self.write("system/bin/getprop", f"#!/bin/sh\ncat {self.root}/property/$1\n", 0o755)
        self.write("property/ro.product.device", "madrid")
        self.write("property/ro.build.version.incremental", STOCK)
        self.target = ["default-key", 0, self.sectors, "aes-xts-plain64 - 0 259:13 0 3 allow_discards sector_size:4096 "
                       "iv_large_sectors"]
        self.targets, self.flags, self.result, self.locked = 1, 0, 0, 0

    def write(self, name, text, mode=0o644):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{text}\n" if isinstance(text, int) else text, "utf8")
        path.chmod(mode)

    def link(self, name, target):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.symlink_to(target)

    def disk(self, address, name, size):
        folder = f"sys/devices/{address}/block/{name}"
        for item, value in {"size": size // 512, "queue/logical_block_size": BLOCK, "queue/zoned": "none\n"}.items():
            self.write(f"{folder}/{item}", value)
        self.link(f"{folder}/device", f"../../../{address}")
        self.link(f"sys/class/block/{name}", f"../../devices/{address}/block/{name}")
        self.link(f"sys/class/scsi_disk/{address}/device", f"../../../devices/{address}")
        (self.root / "dev/block").mkdir(parents=True, exist_ok=True)

    def superblock(self, **fields):
        """The fields that count, at the offsets of struct f2fs_super_block"""
        s = bytearray(BLOCK)
        for name, at, value in (("magic", 0, 0xf2f52010), ("block", 16, 12), ("segment", 20, 9), ("section", 24, 1),
                                ("sit", 80, 1536), ("feature", 2180, 1), ("device", 2201, 0)):
            struct.pack_into("<I", s, 1024 + at, fields.get(name, value))
        (self.root / "dev/block/dm-5").write_bytes(s)

    def answer(self, request, data):
        """DM_TABLE_STATUS as the kernel answers it, and the mark that a partition is read-only"""
        if request in (0x125d, 0x125e):
            value = ctypes.c_int.from_address(data)
            if request == 0x125e:
                value.value = self.locked
            else:
                self.locked = value.value
            return 0
        head = ctypes.string_at(data, 312)
        version, size, start = struct.unpack_from("<I", head)[0], *struct.unpack_from("<II", head, 12)
        flags, device = struct.unpack_from("<I", head, 28)[0], struct.unpack_from("<Q", head, 40)[0]
        # From the headers of Linux: the number of the call, version 4, only the table, and the device 254:5
        self.assertEqual((request, version, flags, device), (0xc138fd0c, 4, 16, os.makedev(254, 5)))
        name, first, length, parameters = self.target
        body = struct.pack("<QQiI16s", first, length, 0, 0, name.encode()) + parameters.encode() + b"\0"
        self.assertLessEqual(start + len(body), size)
        ctypes.memmove(data + start, body, len(body))
        ctypes.memmove(data + 20, struct.pack("<I", self.targets), 4)
        ctypes.memmove(data + 28, struct.pack("<I", flags | self.flags), 4)
        return self.result

    def open(self):
        self.call = self.Answer(self.answer)
        self.code.test_answer(self.call)
        self.memory = ctypes.create_string_buffer(ctypes.sizeof(Android) + 4096)
        at = -(-ctypes.addressof(self.memory) // 4096) * 4096
        self.name = str(self.root).encode()
        self.code.mdr_android_read(at, self.name)
        return Android.from_address(at), at

    def read(self, free=200 * GIB):
        """The facts, and the problems that the check finds with them if the phone has this much free space"""
        android, at = self.open()
        facts, result = android.facts, Result()
        values = {field: getattr(facts, field) for field, *_ in Facts._fields_}
        values["known"] = bool(android.data)
        values["units"] = [i for i, item in enumerate(android.units) if item.file]
        facts.free_bytes, facts.entry_bytes = free, 50 * MIB
        page = at + Android.page.offset + -(at + Android.page.offset) % 4096
        self.code.mdr_install_check(result, facts, at + Android.queue.offset, page, at + Android.table.offset)
        self.code.mdr_android_close(at)
        return values, result.problems

    def test_phone(self):
        facts, problems = self.read()
        stat = os.statvfs(self.root / "data")
        self.assertAlmostEqual(facts.pop("free_bytes"), stat.f_bavail * stat.f_frsize, delta=GIB)
        self.assertEqual(facts, {
            "device": b"madrid", "release": STOCK.encode(), "unlocked": YES, "battery": 80, "current_slot": b"b",
            "next_slot": b"b", "successful": YES, "merged": YES, "committed": YES, "no_command": YES, "f2fs": YES,
            "conventional": YES, "covered": YES, "data_bytes": self.sectors * 512, "section_bytes": 2 * MIB,
            "head_bytes": 6 * MIB, "free_segments": 100000, "ovp_segments": 600, "entry_bytes": 0, "known": True,
            "units": [0, 4]})
        self.assertEqual(problems, 0)

    def test_writes(self):
        """Only blocks of the partition that was unlocked, and only until the next one"""
        device = "sys/devices/0:0:0:4/block/sdb"
        android, at = self.open()
        disk, extent, queue = Disk(), Extent(), at + Android.queue.offset
        self.assertFalse(self.code.mdr_android_partition(at, b"recovery", disk, extent))
        self.assertTrue(self.code.mdr_android_partition(at, b"recovery_b", disk, extent))
        first, blocks, unit_at = extent.first, extent.blocks, ctypes.addressof(disk) + Disk.unit.offset
        self.assertEqual((disk.unit.number, blocks * BLOCK, disk.writable), (4, SLOTS["recovery"], False))
        # No device of the kernel has these blocks.
        self.assertFalse(self.code.mdr_android_unlock(at, unit_at, first, blocks))
        for name, start, size in (("sdb5", first, blocks), ("sdb6", first + blocks, 16), ("sdb7", first, 16)):
            self.write(f"{device}/{name}/start", start * 8)
            self.write(f"{device}/{name}/size", size * 8)
            (self.root / f"dev/block/{name}").write_bytes(bytes(64 * BLOCK))
        data = ctypes.create_string_buffer(3 * BLOCK)
        page = -(-ctypes.addressof(data) // BLOCK) * BLOCK
        ctypes.memmove(page, b"\x5a" * BLOCK, BLOCK)

        def put(where, count=1, durable=False):
            return self.code.mdr_queue_write(queue, unit_at, where, count, page, durable)
        self.assertFalse(put(first) or self.code.mdr_queue_flush(queue, unit_at) or android.queue.writable)
        self.locked = 1
        self.assertTrue(self.code.mdr_android_unlock(at, unit_at, first, blocks))
        self.assertEqual((self.locked, android.queue.writable), (0, True))
        self.assertTrue(put(first + 2) and put(first + 3, durable=True) and self.code.mdr_queue_flush(queue, unit_at))
        for where, count in ((first - 1, 1), (first + blocks, 1), (first + blocks - 1, 2), (0, 1), (first, 0),
                             (first, 5), (2**64 - 1, 2)):
            self.assertFalse(put(where, count), (where - first, count))
        self.assertEqual((self.root / "dev/block/sdb5").read_bytes(),
                         bytes(2 * BLOCK) + b"\x5a" * 2 * BLOCK + bytes(60 * BLOCK))
        self.code.mdr_android_lock(at)
        self.assertEqual((self.locked, android.queue.writable, put(first)), (1, False, False))
        self.assertFalse(self.code.mdr_android_unlock(at, unit_at, first, blocks + 1))
        self.code.mdr_android_close(at)

    def check(self, change, **expected):
        """Change one thing. Only these facts may differ, and the phone may not pass."""
        before, _ = self.read()
        change()
        after, problems = self.read()
        before.pop("free_bytes"), after.pop("free_bytes")
        self.assertEqual({name: value for name, value in after.items() if value != before[name]}, expected)
        self.assertTrue(problems)
        self.doCleanups()
        self.setUp()

    def test_state(self):
        nothing = {"current_slot": b"\0", "next_slot": b"\0", "successful": UNKNOWN, "merged": UNKNOWN}

        def boot(slot, lock):
            return lambda: self.write("proc/bootconfig", f'androidboot.slot_suffix = "{slot}"\n'
                                      + (f'androidboot.vbmeta.device_state = "{lock}"\n' if lock else ""))

        def state(data):
            return lambda: (self.root / "metadata/ota/state").write_bytes(data)
        for change, expected in (
                (lambda: self.write("property/ro.product.device", "other"), {"device": b"other"}),
                (lambda: (self.root / "system/bin/getprop").unlink(), {"device": b"", "release": b""}),
                (boot("_b", None), {"unlocked": UNKNOWN}), (boot("_b", "locked"), {"unlocked": NO}),
                (boot("_a", "unlocked"), nothing),
                (lambda: (self.root / "proc/bootconfig").unlink(), {"unlocked": UNKNOWN, **nothing}),
                (lambda: self.write("boot/1", 0), {"next_slot": b"a"}),
                (lambda: self.write("boot/1", 2), {"next_slot": b"\0"}),
                (lambda: self.write("boot/7", 0), {"successful": NO}),
                (lambda: self.write("boot/4", 2), {"merged": NO}),
                (lambda: self.write("boot/exception", 1), nothing),
                (lambda: (self.root / "system/bin/service").unlink(), nothing),
                (state(b"\x08\x01"), {"merged": NO}),
                (state(b"\x10\x80\x01\x08\x03"), {"merged": NO}),
                (state(b"\x08"), {"merged": UNKNOWN}),
                (state(b"\x22\x05ab"), {"merged": UNKNOWN}),
                (state(b"none"), {"merged": UNKNOWN}),
                (lambda: (self.root / "metadata/ota").rmdir(), {"merged": UNKNOWN}),
                (lambda: self.write("sys/class/power_supply/battery/capacity", 30), {"battery": 30}),
                (lambda: self.write("sys/class/power_supply/battery/capacity", 300), {"battery": 0})):
            with self.subTest(expected=expected):
                self.check(change, **expected)
        for data in (b"", b"\x10\x80\x01", b"\x22\x02ab\x18\x05"):      # other fields, and no state
            state(data)()
            self.assertEqual(self.read()[0]["merged"], YES, data)

    def test_storage(self):
        def table_of(at, value):
            def change():
                self.target[at] = value
            return change

        def attribute(name, value):
            return lambda: setattr(self, name, value)

        def command():
            with (self.root / "dev/block/sda").open("r+b") as file:
                file.seek(self.misc)
                file.write(b"boot-recovery")
        space = {"section_bytes": 0, "head_bytes": 0, "free_segments": 0, "ovp_segments": 0, "conventional": UNKNOWN}
        nothing = {**space, "f2fs": UNKNOWN, "covered": UNKNOWN, "data_bytes": 0, "no_command": UNKNOWN, "known": False,
                   "units": []}
        for change, expected in (
                (lambda: self.write("proc/mounts", self.mounts.replace("inlinecrypt", "checkpoint=disable:0")),
                 {"committed": NO}),
                (lambda: self.write("proc/mounts", self.mounts + "/dev/block/dm-5 /data ext4 rw 0 0\n"),
                 {**space, "f2fs": NO}),
                (lambda: self.write("proc/mounts", "/dev/block/dm-1 / ext4 ro 0 0\n"),
                 {**nothing, "committed": UNKNOWN}),
                (lambda: self.superblock(magic=1), {**space, "f2fs": NO}),
                (lambda: self.superblock(block=14), {**space, "f2fs": NO}),
                (lambda: self.superblock(segment=8), {**space, "f2fs": NO}),
                (lambda: self.superblock(device=ord("/")), {**space, "f2fs": NO}),
                (lambda: self.superblock(feature=3), {"conventional": NO}),
                (lambda: self.superblock(sit=9000), {"head_bytes": 9000 * BLOCK}),
                (lambda: (self.root / "sys/fs/f2fs/features/pin_file").unlink(), {"f2fs": NO}),
                (lambda: self.write("sys/devices/0:0:0:0/block/sda/queue/zoned", "host-managed\n"),
                 {"conventional": NO}),
                (lambda: (self.root / "sys/fs/f2fs/dm-5/ovp_segments").unlink(),
                 {"free_segments": 0, "ovp_segments": 0}),
                (table_of(0, "linear"), {"covered": NO}), (table_of(1, 8), {"covered": NO}),
                (table_of(2, self.sectors - 8), {"covered": NO}),
                (table_of(3, "aes-xts-plain64 - 8 259:13 0"), {"covered": NO}),
                (table_of(3, "aes-xts-plain64 - 0 259:13 8"), {"covered": NO}),
                (table_of(3, "aes-xts-plain64 - 0 259:14 0"), {"covered": NO}),
                (table_of(3, ""), {"covered": NO}), (attribute("targets", 2), {"covered": NO}),
                (attribute("flags", 256), {"covered": UNKNOWN}), (attribute("result", -1), {"covered": UNKNOWN}),
                (command, {"no_command": NO}),
                # The data partition of the table has to be the one that is mounted.
                (lambda: self.write("sys/devices/0:0:0:0/block/sda/sda5/start", 8),
                 {"known": False, "covered": NO}),
                (lambda: (self.root / "dev/block/sdb").unlink(), {"known": False, "no_command": UNKNOWN, "units": [0]}),
                (lambda: self.write("sys/devices/0:0:0:4/block/sdb/queue/logical_block_size", 8192),
                 {"known": False, "no_command": UNKNOWN, "units": [0]})):
            with self.subTest(expected=expected):
                if change is command or "units" not in expected or expected["units"] != [0]:
                    self.check(change, **expected)
                else:                                                   # which units were opened before is open
                    change()
                    facts, problems = self.read()
                    self.assertEqual((facts["known"], facts["no_command"], facts["covered"]), (False, UNKNOWN, NO))
                    self.assertTrue(problems)
                    self.doCleanups()
                    self.setUp()


if __name__ == "__main__":
    unittest.main()
