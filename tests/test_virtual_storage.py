# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""The disk of the virtual board: the controller of QEMU on simulated registers and the files of system_disk.py."""
import ctypes
from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
from io import StringIO
import json
import random
import struct
import unittest
from unittest.mock import patch
import uuid

from sequence import PACKAGE, Sequence
from storage_fixture import PAGE, Device, Table, load
import system_disk as tool

MIB = 1 << 20
VOLUME = uuid.UUID("0a1b2c3d-0000-4000-8000-00000000000f")


def superblock(version, name="Made up", number=1026, damage=0):
    """The superblock of an APFS volume with the fields that the tool reads"""
    block = bytearray(4096)
    struct.pack_into("<QQ", block, 8, number, version)
    block[32:36] = b"APSB"
    block[240:256] = VOLUME.bytes
    block[704:704 + len(name)] = name.encode()
    struct.pack_into("<Q", block, 0, tool.checksum(block[8:]) ^ damage)
    return bytes(block)


class VirtualUfs(Sequence):
    def test_controller(self):
        runs, failures = self.simulate("virtual_ufs", [PACKAGE / f"links/{name}.c"
                                                       for name in ("VirtualUfs", "StorageQueue")])
        self.assertGreater(runs, 100)
        # The others hit a write that changes nothing or a register that is read again.
        self.assertGreater(failures, runs // 4)


class SystemDisk(Sequence):
    def images(self):
        rows = {"ios_system": random.Random(1).randbytes(MIB + 4096) + superblock(7, "Older") + bytes(2 * MIB - 4096) +
                              superblock(9) + superblock(11, "Damaged", damage=1) + superblock(8, "Old") +
                              b"end".ljust(4096, b"\0"),
                "ios_cryptex": random.Random(2).randbytes(4096)}
        for name, data in rows.items():
            (self.out / name).write_bytes(data)
        return rows, {name: self.out / name for name in rows}

    def test_disk(self):
        """Our own reader finds every partition, and each has the bytes of its image."""
        rows, paths = self.images()
        disk = self.out / "disk.img"
        written, volumes = tool.write(disk, paths)
        self.assertEqual(volumes, {"ios_system": [(VOLUME, "Made up")], "ios_cryptex": []})
        data = disk.read_bytes()
        code = load(self.out, [], [])
        device, table = Device(code, {0: (data, 4096)}), Table()
        fault = code.mdr_table_read(device.queue, device.unit(0), ctypes.create_string_buffer(PAGE), table)
        self.assertEqual(fault, 0)
        found = table.list[:table.count]
        self.assertEqual(["".join(map(chr, row.name)).rstrip("\0") for row in found], list(rows))
        for row, place, contents in zip(found, written, rows.values()):
            self.assertEqual((row.first, row.blocks), (place.first, place.blocks))
            self.assertEqual(row.first % (MIB // 4096), 0)
            self.assertEqual(bytes(row.type), tool.APFS.bytes_le)
            self.assertEqual(data[row.first * 4096:][:len(contents)], contents)
        self.assertEqual(len({bytes(row.id) for row in found} | {bytes(table.disk)}), 3)
        # The same images give the same file.
        tool.write(self.out / "again.img", paths)
        self.assertEqual((self.out / "again.img").read_bytes(), data)

    def test_trees(self):
        """Every image gets a partition with its tree. Where the images are does not change."""
        rows, paths = self.images()
        plain, disk, roots = self.out / "plain.img", self.out / "disk.img", {}
        before, _ = tool.write(plain, paths)
        written, volumes = tool.write(disk, paths, roots)
        self.assertEqual(written[:2], before)
        self.assertEqual([row.name for row in written[2:]], ["ios_system.tree", "ios_cryptex.tree"])
        self.assertEqual(volumes, {"ios_system": [(VOLUME, "Made up")], "ios_cryptex": []})
        data = disk.read_bytes()
        for row, place in zip(written, written[2:]):
            image = rows[row.name]
            leaves = [sha256(image[at:at + 4096]).digest() for at in range(0, len(image), 4096)]
            above = data[place.first * 4096:][:place.blocks * 4096]
            self.assertEqual(above[:32 * len(leaves)], b"".join(leaves))
            # 773 blocks have 7 blocks of digests and one above them. A single block has one.
            self.assertEqual(place.blocks, {773: 8, 1: 1}[row.blocks])
            self.assertEqual(roots[place.name], struct.pack("<Q", row.blocks) + sha256(above[-4096:]).digest())
            self.assertEqual(data[row.first * 4096:][:len(image)], image)
        with self.assertRaisesRegex(ValueError, "the name of a tree"):
            tool.write(self.out / "new.img", {"a": paths["ios_cryptex"], "a.tree": paths["ios_cryptex"]}, {})
        self.assertFalse((self.out / "new.img").exists())

    def test_checksum(self):
        """Both sums over an object and its checksum are zero, as the specification of APFS asks."""
        for seed in range(20):
            data = random.Random(seed).randbytes(4088)
            low = high = 0
            for word, in struct.iter_unpack("<I", data + struct.pack("<Q", tool.checksum(data))):
                low, high = (low + word) % 0xffffffff, (high + low + word) % 0xffffffff
            self.assertEqual((low, high), (0, 0))

    def test_refused(self):
        for sizes, reason in (({}, "0 partitions"), ({"a": 4095}, "no whole blocks"), ({"a": 0}, "no whole blocks"),
                              ({"": 4096}, "cannot name"), ({"a" * 37: 4096}, "cannot name"), ({"\n": 4096}, "cannot"),
                              ({"卷": 4096}, "cannot name"), ({f"p{i}": 4096 for i in range(129)}, "129 partitions")):
            with self.subTest(reason), self.assertRaisesRegex(ValueError, reason):
                tool.layout(sizes)
        self.assertEqual(len(tool.layout({f"p{i}": 4096 for i in range(128)})[0]), 128)

    def test_command(self):
        _, paths = self.images()
        disk = self.out / "disk.img"
        names = [f"{name}={path}" for name, path in paths.items()]

        def run(*args):
            out = StringIO()
            with patch("sys.argv", ["system_disk.py", *map(str, args)]), redirect_stdout(out), redirect_stderr(out):
                tool.main()
            return out.getvalue()
        self.assertEqual(run(disk, *names), 
                         "ios_system: 773 blocks from block 256\n"
                         "  volume 0A1B2C3D-0000-4000-8000-00000000000F Made up\n"
                         "ios_cryptex: 1 blocks from block 1280\n")
        data = disk.read_bytes()
        # An existing file, maybe a device, is never written.
        with self.assertRaisesRegex(SystemExit, "exists"):
            run(disk, *names)
        self.assertEqual(disk.read_bytes(), data)
        roots = self.out / "roots.json"
        self.assertIn("ios_cryptex.tree: 1 blocks from block", run(self.out / "trees.img", *names, "--roots", roots))
        found = json.loads(roots.read_text("utf8"))
        self.assertEqual(list(found), ["ios_system.tree", "ios_cryptex.tree"])
        self.assertEqual([len(bytes.fromhex(value)) for value in found.values()], [40, 40])
        for args in ([names[0], names[0]], ["ios_system"], ["ios_system=" + str(self.out / "none")]):
            with self.subTest(args), self.assertRaises(SystemExit):
                run(self.out / "new.img", *args)
            self.assertFalse((self.out / "new.img").exists())


if __name__ == "__main__":
    unittest.main()
