# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Read made-up partition tables with links/PartitionTable.c and refuse everything that is not whole."""
import ctypes
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
import unittest
import uuid

from storage_fixture import PAGE, Device, Partition, Table, Unit, entry, header, load, protection, table

(OK, READ, PROTECTION, HEADER, CHECKSUM, LAYOUT, ENTRY, OVERLAP, FULL, DIFFERS) = range(10)
BLOCKS = 64
PARTS = [entry("boot_a", 6, 9, attributes=1 << 48), entry("super", 10, 30), entry("userdata", 31, 58)]


class PartitionTable(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(temp.cleanup)
        cls.code = code = load(temp.name, ["PartitionTable"], ["mdr_table_read", "mdr_table_find"])
        code.mdr_table_read.argtypes = [ctypes.c_void_p, ctypes.POINTER(Unit), ctypes.c_char_p, ctypes.POINTER(Table)]
        code.mdr_table_find.argtypes = [ctypes.POINTER(Table), ctypes.c_char_p]
        code.mdr_table_find.restype = ctypes.POINTER(Partition)

    def read(self, device, unit=None):
        """The fault and the table of a unit, which is number 0 of a device or the contents of its only unit"""
        if not isinstance(device, Device):
            device = Device(self.code, {0: device if isinstance(device, tuple) else (device, 4096)})
        found = Table()
        ctypes.memset(ctypes.byref(found), 0xa5, ctypes.sizeof(found))
        fault = self.code.mdr_table_read(device.queue, unit or device.unit(0), ctypes.create_string_buffer(PAGE), found)
        self.assertEqual(found.count == 0, fault != OK)
        return fault, found

    def refuse(self, data, fault, *, backup=False, at=0):
        found, place = self.read(data)
        self.assertEqual((found, bool(place.backup), place.entry), (fault, backup, at))

    def names(self, found):
        return [bytes(memoryview(p.name)).decode("utf-16-le").rstrip("\0") for p in found.list[:found.count]]

    def test_units(self):
        """Each unit has its own table, with its own sizes of blocks and entries."""
        units = {}
        for number, (block, size, count, header_bytes) in enumerate((
                (4096, 128, 128, 92), (4096, 128, 32, 92), (512, 128, 128, 512), (4096, 4096, 9, 4096),
                (512, 256, 200, 92), (16384, 16384, 3, 92), (2048, 1024, 5, 92))):
            span = -(-size * count // block)
            blocks = 2 * span + 20
            # The last entry of the list is used, so a list that is read too short shows.
            parts = [entry(f"first_{number}", 2 + span, 5 + span)] + [bytes(size)] * (count - 2)
            parts.append(entry(f"last_{number}", 6 + span, blocks - span - 2, attributes=number))
            units[number] = (table(parts, blocks, block, entry_bytes=size, count=count, size=header_bytes, fill=0xa5),
                             block)
        device = Device(self.code, units)
        for number, (data, block) in units.items():
            unit, device.reads = device.unit(number), []
            with self.subTest(unit=number):
                fault, found = self.read(device, unit)
                self.assertEqual(fault, OK)
                self.assertEqual(self.names(found), [f"first_{number}", f"last_{number}"])
                last = found.list[1]
                self.assertEqual((last.entry, last.attributes), (found.entries - 1, number))
                self.assertEqual(last.first + last.blocks - 1, found.last)
                self.assertEqual(bytes(last.id), uuid.uuid5(uuid.NAMESPACE_URL, f"last_{number}").bytes_le)
                self.assertEqual((found.unit.number, found.unit.blocks), (number, len(data) // block))
                self.assertTrue(all(blocks * block <= PAGE for _, _, blocks in device.reads))
        self.assertIsNone(device.unit(len(units)))

    def test_find(self):
        full = "n" * 36
        parts = [*PARTS[:2], entry("twice", 31, 31), entry("twice", 32, 32, identity=uuid.UUID(int=7)),
                 entry(full, 33, 33)]
        _, found = self.read(table(parts, BLOCKS))
        at = self.code.mdr_table_find(found, b"super").contents
        self.assertEqual((at.first, at.blocks, at.entry), (10, 21, 1))
        self.assertEqual(self.code.mdr_table_find(found, full.encode()).contents.first, 33)
        for name in (b"twice", b"supe", b"super_", b"", b"n" * 35, b"n" * 37, None):
            self.assertFalse(self.code.mdr_table_find(found, name), name)

    def test_damaged_blocks(self):
        """Change one byte in each field of both copies. Nothing but the free blocks may be different."""
        data = table(PARTS, BLOCKS)
        self.assertEqual(self.read(data)[0], OK)
        places = [(446 + 4, False), (510, False), *((4096 * at + offset, at > 2) for at in (1, 63)
                                                    for offset in range(92))]
        places += [(4096 * at + offset, at > 2) for at in (2, 59) for offset in (0, 40, 130, 300, PAGE - 1)]
        for place, backup in places:
            changed = bytearray(data)
            changed[place] ^= 1
            with self.subTest(byte=place):
                fault, found = self.read(changed)
                self.assertIn(fault, (PROTECTION,) if place < 4096 else (HEADER, CHECKSUM))
                self.assertEqual(bool(found.backup), backup)
        for free in (4096 + 92, 6 * 4096, 58 * 4096, 63 * 4096 + 92):
            changed = bytearray(data)
            changed[free] ^= 1
            self.assertEqual(self.read(changed)[0], OK)

    def test_protection(self):
        guard = struct.pack("<B3sB3sII", 0, b"\0\2\0", 0xee, b"\xff" * 3, 1, 63)
        other = struct.pack("<B3sB3sII", 0, b"\0" * 3, 0x83, b"\0" * 3, 10, 21)
        for records, fault in (([bytes(16), guard], OK), ([], PROTECTION), ([guard, other], PROTECTION),
                               ([other], PROTECTION), ([guard, guard], PROTECTION),
                               ([guard[:8] + struct.pack("<II", 2, 62)], PROTECTION)):
            data = table(PARTS, BLOCKS)
            data[:4096] = protection(4096, records)
            self.assertEqual(self.read(data)[0], fault)

    def test_header(self):
        """Wrong values with a right checksum, in one copy and then in the other"""
        for backup in (False, True):
            own, side = (63, "backup") if backup else (1, "primary")
            for change, fault in (
                    ({"revision": 0x10001}, HEADER), ({"reserved": 1}, HEADER), ({"self": own - 1}, HEADER),
                    ({"disk": bytes(16)}, HEADER), ({"count": 0}, HEADER), ({"entry_bytes": 64}, HEADER),
                    ({"entry_bytes": 192}, HEADER), ({"entry_bytes": 32768, "count": 1}, HEADER),
                    ({"entry_bytes": 0}, HEADER), ({"count": 8193}, HEADER), ({"count": 0xffffffff}, HEADER),
                    ({"other": own}, LAYOUT), ({"other": 2}, LAYOUT), ({"other": 1 << 63}, LAYOUT),
                    ({"list": 0}, LAYOUT), ({"list": 1}, LAYOUT), ({"list": 63}, LAYOUT), ({"list": 30}, LAYOUT),
                    ({"list": 2**64 - 1}, LAYOUT), ({"list": 2**64 - 4}, LAYOUT), ({"list": 1 << 63}, LAYOUT),
                    ({"list": 60 if backup else 3}, LAYOUT), ({"first": 59}, LAYOUT), ({"last": 63}, LAYOUT),
                    ({"last": 2**64 - 1}, LAYOUT), ({"count": 8192}, LAYOUT), ({"sum": 1}, CHECKSUM)):
                with self.subTest(backup=backup, change=change):
                    self.refuse(table(PARTS, BLOCKS, **{side: change}), fault, backup=backup)
            self.refuse(table(PARTS, BLOCKS, **{side: {"last": 59 if backup else 5}}), LAYOUT, backup=backup)
        # A header that is longer than its block or too short, with a right checksum for its bytes
        fields = {"self": 1, "other": 63, "first": 6, "last": 58, "disk": b"d" * 16, "list": 2, "count": 128,
                  "entry_bytes": 128, "sum": 0}
        for size in (88, 4100, 0xffffffff):
            data = table(PARTS, BLOCKS)
            data[4096:8192] = header(fields, 4096)
            struct.pack_into("<I", data, 4096 + 12, size)
            self.refuse(data, HEADER)

    def test_copies_differ(self):
        data = table(PARTS, BLOCKS)
        moved = table([*PARTS[:2], entry("userdata", 32, 58)], BLOCKS)
        mixed = data[:32 * 4096] + moved[32 * 4096:]
        self.refuse(mixed, DIFFERS, backup=True)
        for change in ({"disk": b"e" * 16}, {"first": 7}, {"last": 57}, {"count": 64, "entry_bytes": 256}):
            self.refuse(table(PARTS, BLOCKS, backup=change), DIFFERS, backup=True)
        # The same partitions in a list with fewer unused entries
        longer = table(PARTS, BLOCKS, count=64)
        self.refuse(data[:32 * 4096] + longer[32 * 4096:], DIFFERS, backup=True)

    def test_truncated(self):
        """A unit that lost its end, or that grew after the table was written"""
        data = table(PARTS, BLOCKS)
        self.refuse(data[:-4096], LAYOUT)
        self.refuse(data + bytes(4096), LAYOUT)
        for blocks in range(1, 8):
            fault, _ = self.read(data[:blocks * 4096])
            self.assertEqual(fault, READ if blocks < 2 else LAYOUT)

    def test_entries(self):
        for part, fault in ((entry("x", 5, 9), ENTRY), (entry("x", 58, 59), ENTRY), (entry("x", 9, 8), ENTRY),
                            (entry("x", 0, 2**64 - 1), ENTRY), (entry("x", 2**64 - 1, 2**64 - 1), ENTRY),
                            (entry("x", 40, 41, identity=uuid.UUID(int=0)), ENTRY),
                            (entry("x", 30, 30), OVERLAP), (entry("x", 9, 9), OVERLAP), (entry("x", 6, 58), OVERLAP),
                            (entry("x", 12, 13), OVERLAP),
                            (entry("x", 40, 41, identity=uuid.uuid5(uuid.NAMESPACE_URL, "super")), OVERLAP)):
            # After a hole in the list
            with self.subTest(part=part[32:48]):
                self.refuse(table([*PARTS[:2], bytes(128), part], BLOCKS), fault, at=3)
        self.refuse(table([PARTS[1], entry("x", 6, 10)], BLOCKS), OVERLAP, at=1)
        # Neighbours, and a type that is zero with anything behind it
        unused = bytes(16) + entry("x", 0, 99)[16:]
        fault, found = self.read(table([unused, *PARTS], BLOCKS))
        self.assertEqual((fault, self.names(found)), (OK, ["boot_a", "super", "userdata"]))

    def test_many(self):
        for count, fault in ((256, OK), (257, FULL)):
            parts = [entry(f"p{i}", 100 + i, 100 + i) for i in range(count)]
            found, place = self.read(table(parts, 500, count=512))
            self.assertEqual((found, place.count, place.entry), (fault, *((256, 0) if fault == OK else (0, 256))))

    def test_device(self):
        """Every request fails once, and the link starts again between the unit and its table."""
        data = table(PARTS, BLOCKS)
        device = Device(self.code, {0: (data, 4096)})
        unit = device.unit(0)
        self.assertEqual(self.read(device, unit)[0], OK)
        requests = len(device.reads)
        self.assertEqual(requests, 6)
        for at in range(requests):
            device.reads, device.fail_at = [], at
            self.assertEqual(self.read(device, unit)[0], READ)
            self.assertEqual(len(device.reads), at + 1)
        device.reads, device.fail_at = [], None
        device.restart()
        self.assertEqual((self.read(device, unit)[0], device.reads), (READ, []))
        fresh = device.unit(0)
        self.assertEqual(self.read(device, fresh)[0], OK)
        page, found = ctypes.create_string_buffer(PAGE), Table()
        for arguments in ((None, fresh, page, found), (device.queue, None, page, found),
                          (device.queue, fresh, None, found), (device.queue, fresh, page, None)):
            self.assertEqual(self.code.mdr_table_read(*arguments), READ)

    @unittest.skipUnless(shutil.which("sfdisk"), "needs sfdisk of util-linux")
    def test_another_writer(self):
        """A table of sfdisk, which shares no code with the fixture"""
        with tempfile.TemporaryDirectory() as out:
            disk = Path(out) / "disk"
            disk.write_bytes(bytes(4 << 20))
            script = ("label: gpt\nunit: sectors\nstart=2048, size=100, name=\"boot_a\"\n"
                      "start=4096, size=1000, name=\"userdata\", attrs=\"GUID:48\"\n")
            subprocess.run(["sfdisk", "-q", disk], input=script, text=True, check=True, capture_output=True)
            fault, found = self.read((disk.read_bytes(), 512))
        self.assertEqual((fault, self.names(found)), (OK, ["boot_a", "userdata"]))
        self.assertEqual([(p.first, p.blocks, p.attributes) for p in found.list[:2]],
                         [(2048, 100, 0), (4096, 1000, 1 << 48)])


if __name__ == "__main__":
    unittest.main()
