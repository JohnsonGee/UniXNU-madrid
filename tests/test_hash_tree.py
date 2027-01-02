# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Read a made-up disk through links/HashTree.c, with trees that tools/system_disk.py made."""
import ctypes
import random
import struct
import sys
import tempfile
import unittest

from storage_fixture import PAGE, Device, Disk, Extent, load
from sequence import ROOT
from test_storage_disk import DONE, FAILED, GONE, OUTSIDE, Sink

sys.path.insert(0, str(ROOT / "tools"))
import system_disk  # noqa: E402

CHANGED, BLOCK, CACHE = 4, 4096, 256


class Tree(ctypes.Structure):
    _fields_ = [("data", ctypes.c_void_p), ("tree", ctypes.c_void_p), ("hash", ctypes.c_void_p),
                ("root", ctypes.c_uint8 * 40), ("levels", ctypes.c_uint32), ("first", ctypes.c_uint64 * 5),
                ("changed", ctypes.c_bool), ("held", ctypes.c_uint64 * CACHE),
                ("cache", ctypes.c_uint8 * (CACHE * BLOCK))]


def make(data):
    """The tree of data and its root"""
    tree, last = system_disk.tree(system_disk.digests(data))
    return bytearray(tree), struct.pack("<Q", len(data) // BLOCK) + last


class HashTree(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(temp.cleanup)
        names = ["mdr_sha256", "mdr_tree_blocks", "mdr_tree_open", "mdr_tree_read"]
        cls.code = code = load(temp.name, ["StorageDisk", "Sha256", "HashTree"], names)
        void, number = ctypes.c_void_p, ctypes.c_uint64
        code.mdr_tree_blocks.argtypes, code.mdr_tree_blocks.restype = [number], number
        code.mdr_tree_open.argtypes = [ctypes.POINTER(Tree), ctypes.POINTER(Disk), ctypes.POINTER(Disk),
                                       ctypes.c_char_p, void]
        code.mdr_tree_open.restype = ctypes.c_bool
        code.mdr_tree_read.argtypes = [ctypes.POINTER(Tree), number, number, ctypes.c_char_p, Sink, void,
                                       ctypes.POINTER(number)]

    def put(self, data, tree, block=BLOCK):
        """Unit 0 is the disk and unit 1 the tree."""
        self.data, self.digests = data, tree
        self.device = Device(self.code, {0: (data, block), 1: (tree, BLOCK)})
        self.disks = [self.disk(0), self.disk(1)]
        self.page = ctypes.create_string_buffer(PAGE)

    def disk(self, number):
        unit = self.device.unit(number)
        extent = Extent(0, 0, unit.blocks)
        disk = Disk(self.device.queue, unit, unit.blocks, ctypes.pointer(extent), 1)
        disk.keep = extent
        return disk

    def open(self, root, disks=None):
        tree = Tree()
        data, digests = disks or self.disks
        ready = self.code.mdr_tree_open(tree, data, digests, root, ctypes.cast(self.code.mdr_sha256, ctypes.c_void_p))
        return tree if ready else None

    def read(self, tree, first, blocks):
        taken, done = bytearray(), ctypes.c_uint64(99)

        def sink(_, offset, data, count):
            self.assertEqual(offset, len(taken))
            taken.extend(ctypes.string_at(data, count))
            return True
        result = self.code.mdr_tree_read(tree, first, blocks, self.page, Sink(sink), None, done)
        self.assertEqual(done.value, len(taken))
        return result, bytes(taken)

    def small(self, blocks=130):
        """Two levels: the digests of the last two blocks have a block of their own."""
        data = bytearray(random.Random(blocks).randbytes(blocks * BLOCK))
        tree, root = make(data)
        self.put(data, tree)
        return root

    def test_sizes(self):
        for blocks in (1, 2, 127, 128, 129, 16384, 16385, 2525696, 128**5):
            self.assertEqual(self.code.mdr_tree_blocks(blocks), sum(system_disk.levels(blocks)), blocks)
        for blocks in (0, 128**5 + 1, 2**64 - 1):
            self.assertEqual(self.code.mdr_tree_blocks(blocks), 0, blocks)

    def test_read(self):
        for blocks in (1, 5, 128, 130):
            tree = self.open(self.small(blocks))
            for first in range(0, blocks, 1 if blocks < 9 else 7):
                for count in {1, 2, 5, blocks - first}:
                    if first + count <= blocks:
                        self.assertEqual(self.read(tree, first, count),
                                         (DONE, bytes(self.data[first * BLOCK:(first + count) * BLOCK])))
            for first, count in ((0, 0), (blocks, 1), (0, blocks + 1), (1, 2**64 - 1)):
                self.assertEqual(self.read(tree, first, count), (OUTSIDE, b""))

    def test_cache(self):
        """Three levels and more blocks than the cache holds"""
        data = bytearray((CACHE * 128 + 300) * BLOCK)
        for at in range(0, len(data), 37 * BLOCK):
            data[at:at + 8] = struct.pack("<Q", at + 1)
        tree, root = make(data)
        self.put(data, tree)
        tree = self.open(root)
        self.assertEqual(tree.levels, 3)
        # Blocks of the tree 256 apart take the same place, also one of the first level and its parent.
        for block in (0, 1, CACHE * 128, 0, CACHE * 128 + 299, 128, CACHE * 128 + 129, 5 * 128, 0):
            self.assertEqual(self.read(tree, block, 1), (DONE, bytes(data[block * BLOCK:(block + 1) * BLOCK])))
        self.assertEqual(self.read(tree, 0, CACHE * 128 + 300), (DONE, bytes(data)))
        self.device.reads = []
        self.assertEqual(self.read(tree, CACHE * 128, 4)[0], DONE)
        self.assertEqual(self.device.reads, [(0, CACHE * 128, 4)])

    def test_changes(self):
        """Any changed bit ends the disk, and the changed block does not get out."""
        root = self.small()
        for unit, block in [(0, 0), (0, 3), (0, 4), (0, 129), (1, 0), (1, 1), (1, 2)]:
            target = (self.data, self.digests)[unit]
            target[block * BLOCK + 9] ^= 1
            tree = self.open(root)
            result, taken = self.read(tree, 0, 130)
            self.assertEqual(result, CHANGED)
            reached = {0: block // 4 * 4, 1: 128 if block == 1 else 0}[unit]
            self.assertEqual(taken, bytes(self.data[:reached * BLOCK]), (unit, block))
            target[block * BLOCK + 9] ^= 1
            self.device.reads = []
            self.assertEqual(self.read(tree, 64, 1), (CHANGED, b""))
            self.assertEqual(self.device.reads, [])
            self.assertEqual(self.read(self.open(root), 0, 130), (DONE, bytes(self.data)))

    def test_moved_blocks(self):
        root = self.small()
        first, last = bytes(self.data[:BLOCK]), bytes(self.data[-BLOCK:])
        self.data[:BLOCK], self.data[-BLOCK:] = last, first
        self.assertEqual(self.read(self.open(root), 129, 1), (CHANGED, b""))
        # The same with the digests moved along
        self.digests[:32], self.digests[BLOCK + 32:BLOCK + 64] = self.digests[BLOCK + 32:BLOCK + 64], self.digests[:32]
        self.assertEqual(self.read(self.open(root), 129, 1), (CHANGED, b""))

    def test_roots(self):
        root = self.small()
        self.assertEqual(self.read(self.open(root[:-1] + bytes([root[-1] ^ 1])), 0, 1), (CHANGED, b""))
        for blocks in (0, 129, 131, 2, 1 << 40, 2**64 - 1):
            self.assertIsNone(self.open(struct.pack("<Q", blocks) + root[8:]), blocks)
        # The first level of the tree is no disk with the same root, because the root has the size.
        level = self.digests[:2 * BLOCK]
        self.put(level, self.digests[2 * BLOCK:])
        self.assertIsNone(self.open(root))

    def test_other_disks(self):
        root = self.small()
        self.assertIsNone(self.open(root, (None, self.disks[1])))
        self.assertIsNone(self.open(root, (self.disks[0], None)))
        self.assertIsNone(self.open(None))
        self.assertFalse(self.code.mdr_tree_open(None, *self.disks, root, 1))
        self.assertFalse(self.code.mdr_tree_open(Tree(), *self.disks, root, None))
        data, tree = self.data, self.digests
        self.put(data, tree[:-BLOCK])
        self.assertIsNone(self.open(root))
        self.put(data[:130 * 512], tree, 512)
        self.assertEqual(self.disks[0].blocks, 130)
        self.assertIsNone(self.open(root))
        self.put(data, tree)
        self.device.restart()
        self.assertIsNone(self.open(root))

    def test_failed_reads(self):
        """A read that fails says nothing about the contents, so a later one may succeed."""
        root = self.small()
        for at in range(6):
            tree = self.open(root)
            self.device.reads, self.device.fail_at = [], at
            result, taken = self.read(tree, 124, 6)
            # 124 to 127, the last block of the tree and the first one, then 128 and 129 and the second one
            self.assertEqual((result, len(taken)), (DONE if at == 5 else FAILED, (0, 0, 0, 4, 4, 6)[at] * BLOCK))
            self.device.fail_at = None
            self.assertEqual(self.read(tree, 124, 6), (DONE, bytes(self.data[124 * BLOCK:])))

    def test_lost_link(self):
        root = self.small()
        tree = self.open(root)
        self.assertEqual(self.read(tree, 0, 1)[0], DONE)
        self.device.restart()
        self.assertEqual(self.read(tree, 0, 1), (GONE, b""))
        self.put(self.data, self.digests)
        tree, old = self.open(root), self.disks[1].unit.generation
        self.disks[1].unit.generation = old + 1
        self.assertEqual(self.read(tree, 0, 1), (GONE, b""))
        self.disks[1].unit.generation = old
        self.assertEqual(self.read(tree, 0, 1)[0], DONE)


if __name__ == "__main__":
    unittest.main()
