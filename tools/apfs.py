#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Read files out of an APFS volume and make a new container with one volume.

It follows the Apple File System Reference that Apple published in 2020. Only what tools/data_volume.py needs is here:
volumes that are not sealed or encrypted, without snapshots, in blocks of 4096 bytes.
"""
from dataclasses import dataclass, field
import functools
import struct
import unicodedata
import uuid

BLOCK, CHUNK = 4096, 32768                  # bytes in a block, and blocks that one block of bitmap covers
PHYSICAL, EPHEMERAL = 0x40000000, 0x80000000
# Types of objects
SUPERBLOCK, TREE, NODE, SPACEMAN, CHUNKS, BITMAP, FREE_QUEUE, OMAP, MAP, VOLUME, FILES, EXTENTS, SNAPSHOTS, REAPER, \
    REAP_LIST = 1, 2, 3, 5, 7, 8, 9, 0xb, 0xc, 0xd, 0xe, 0xf, 0x10, 0x11, 0x12
# Types of records in the tree of files and the tree of extents
EXTENT, INODE, XATTR, STREAM, FILE_EXTENT, ENTRY = 2, 3, 4, 6, 8, 9
ROOT, LEAF, FIXED = 1, 2, 4                 # flags of a node
DIRECTORY, REGULAR, LINK, KIND = 0o040000, 0o100000, 0o120000, 0o170000
NORMALIZED = 8                              # names are compared after decomposition, but with their case
EMBEDDED = 3804                             # the longest attribute without extents
SYMLINK = "com.apple.fs.symlink"
INFO = 40                                   # bytes at the end of the root of a tree
NONE16, NONE32 = 0xffff, 0xffffffff


@dataclass
class File:
    """A file, directory or symbolic link. Attributes have their flags without the two that say where they are."""
    mode: int
    owner: int = 0
    group: int = 0
    flags: int = 0
    times: tuple = (0, 0, 0, 0)             # made, changed, status changed, read, in nanoseconds
    attributes: dict = field(default_factory=dict)
    data: bytes = b""
    unpacked: int = 0                       # bytes of a compressed file, which has them in an attribute
    children: dict = field(default_factory=dict)


def checksum(data):
    """The Fletcher sum over all but the first eight bytes, which hold it"""
    low = high = 0
    for word, in struct.iter_unpack("<I", data):
        low += word
        high += low
    first = NONE32 - (low + high) % NONE32
    return (NONE32 - (low + first) % NONE32) << 32 | first


def intact(data):
    return struct.unpack_from("<Q", data)[0] == checksum(data[8:])


def sealed(data):
    return struct.pack("<Q", checksum(data[8:])) + data[8:]


@functools.cache
def crc_table():
    table = []
    for value in range(256):
        for _ in range(8):
            value = value >> 1 ^ (0x82f63b78 if value & 1 else 0)
        table.append(value)
    return table


def name_hash(name):
    value, table = NONE32, crc_table()
    for byte in unicodedata.normalize("NFD", name).encode("utf-32-le"):
        value = value >> 8 ^ table[(value ^ byte) & 255]
    return value & 0x3fffff


def head(number, kind):
    return struct.pack("<Q", kind << 60 | number)


def entry_key(parent, name):
    text = name.encode() + b"\0"
    return head(parent, ENTRY) + struct.pack("<I", name_hash(name) << 10 | len(text)) + text


def order(key):
    """What the records of a volume are sorted by"""
    first, = struct.unpack_from("<Q", key)
    number, kind, rest = first & (1 << 60) - 1, first >> 60, key[8:]
    if kind == ENTRY:
        return number, kind, struct.unpack_from("<I", rest)[0] >> 10, rest[4:]
    if kind == XATTR:
        return number, kind, 0, rest[2:]
    return number, kind, int.from_bytes(rest[:8], "little"), b""


def rows(node):
    """The level of a node, and its keys and values"""
    flags, level, count, start, room = struct.unpack_from("<HHIHH", node, 32)
    keys, end = 56 + start + room, len(node) - (INFO if flags & ROOT else 0)
    out = []
    for index in range(count):
        if flags & FIXED:
            key, value = struct.unpack_from("<HH", node, 56 + start + 4 * index)
            out.append((node[keys + key:keys + key + 16], node[end - value:end - value + 16]))
        else:
            key, size, value, length = struct.unpack_from("<4H", node, 56 + start + 8 * index)
            out.append((node[keys + key:keys + key + size], node[end - value:end - value + length]))
    return level, out


class Volume:
    """The first volume of the container that begins at this offset of an open file"""

    def __init__(self, disk, offset=0):
        self.disk, self.offset = disk, offset
        first = self.block(0)
        if first[32:36] != b"NXSB" or struct.unpack_from("<I", first, 36)[0] != BLOCK:
            raise ValueError("there is no APFS container with blocks of 4096 bytes")
        count, base = struct.unpack_from("<I", first, 104)[0], struct.unpack_from("<Q", first, 112)[0]
        found = [data for index in range(count & 0x7fffffff) if (data := self.raw(base + index))[32:36] == b"NXSB" and
                 intact(data)]
        found.sort(key=lambda data: struct.unpack_from("<Q", data, 16)[0], reverse=True)
        self.container = next(filter(self.complete, found), None)
        if not self.container:
            raise ValueError("the container has no state without a fault")
        objects = self.objects(struct.unpack_from("<Q", self.container, 160)[0])
        self.volume = self.block(objects.get(struct.unpack_from("<Q", self.container, 184)[0], 0))
        features, = struct.unpack_from("<Q", self.volume, 56)
        flags, = struct.unpack_from("<Q", self.volume, 264)
        if self.volume[32:36] != b"APSB" or features & ~NORMALIZED or not flags & 1:
            raise ValueError("the volume is sealed, encrypted or in a format that is not known here")
        self.virtual = self.objects(struct.unpack_from("<Q", self.volume, 128)[0])
        self.root, = struct.unpack_from("<Q", self.volume, 136)
        self.nodes = {}                     # of the tree of files, as far as they were read

    def complete(self, top):
        """Whether everything is there that the kernel had in memory for this state"""
        count, _, base = struct.unpack_from("<IIQ", top, 104)
        start, length = struct.unpack_from("<II", top, 136)
        for index in range(length - 1):
            data = self.raw(base + (start + index) % count)
            if struct.unpack_from("<I", data, 24)[0] != PHYSICAL | MAP or not intact(data):
                return False
            for row in range(struct.unpack_from("<I", data, 36)[0]):
                _, _, size, _, _, number, at = struct.unpack_from("<4I3Q", data, 40 + 40 * row)
                own = b"".join(self.raw(at + part) for part in range(size // BLOCK))
                if not intact(own) or own[8:24] != struct.pack("<Q", number) + top[16:24]:
                    return False
        return True

    def raw(self, number):
        if number >> 40:
            raise ValueError(f"block {number} is behind the end of any disk")
        self.disk.seek(self.offset + number * BLOCK)
        data = self.disk.read(BLOCK)
        if len(data) != BLOCK:
            raise ValueError(f"block {number} is behind the end of the file")
        return data

    def block(self, number):
        data = self.raw(number)
        if not intact(data):
            raise ValueError(f"block {number} is damaged")
        return data

    def node(self, number, subtype):
        """The rows of a node. After a loss of power another object can be in its place, which is intact, too."""
        data = self.block(number)
        kind, found = struct.unpack_from("<II", data, 24)
        if kind & NONE16 not in (TREE, NODE) or found != subtype:
            raise ValueError(f"block {number} is no node of the tree")
        return rows(data)

    def objects(self, number):
        """Where the latest state of every object in an object map is"""
        found = {}

        def walk(at):
            level, out = self.node(at, OMAP)
            for key, value in out:
                if level:
                    walk(struct.unpack_from("<Q", value)[0])
                else:
                    found[struct.unpack_from("<Q", key)[0]] = struct.unpack_from("<Q", value, 8)[0]
        walk(struct.unpack_from("<Q", self.block(number), 48)[0])
        return found

    def records(self, number):
        """The records of one file, as (type, rest of the key, value)"""
        def walk(at):
            if at not in self.nodes:
                if at not in self.virtual:
                    raise ValueError(f"object {at} is not in the object map")
                self.nodes[at] = self.node(self.virtual[at], FILES)
            level, out = self.nodes[at]
            for index, (key, value) in enumerate(out):
                own = order(key)[0]
                if not level:
                    if own == number:
                        yield struct.unpack_from("<Q", key)[0] >> 60, key[8:], value
                elif own <= number and (index + 1 == len(out) or order(out[index + 1][0])[0] >= number):
                    yield from walk(struct.unpack_from("<Q", value)[0])
        return walk(self.root)

    def find(self, path):
        """The number of a file. Symbolic links are not followed."""
        number = 2
        for name in filter(None, path.split("/")):
            number = self.list(number).get(name)
            if number is None:
                raise ValueError(f"{path} does not exist")
        return number

    def list(self, number):
        """The names in a directory, with the numbers of the files"""
        return {key[4:-1].decode(): struct.unpack_from("<Q", value)[0] for kind, key, value in self.records(number)
                if kind == ENTRY}

    def stream(self, number, size):
        out = bytearray(size)
        for kind, key, value in self.records(number):
            if kind == FILE_EXTENT:
                start, (length, block) = int.from_bytes(key, "little"), struct.unpack_from("<QQ", value)
                if block and start < size:
                    self.disk.seek(self.offset + block * BLOCK)
                    data = self.disk.read(min(length & (1 << 56) - 1, size - start))
                    out[start:start + len(data)] = data
        return bytes(out)

    def copy(self, number, without=()):
        """A file with everything below it, except for these names in the first directory. Hard links become files."""
        records = list(self.records(number))
        inode = next((value for kind, _, value in records if kind == INODE), None)
        if inode is None:
            raise ValueError(f"file {number} has no inode")
        _, private, *times = struct.unpack_from("<6Q", inode)
        flags, owner, group, mode = struct.unpack_from("<IIIH", inode, 68)
        kind = mode & KIND
        if kind not in (DIRECTORY, REGULAR, LINK):
            raise ValueError(f"file {number} is no file, directory or symbolic link")
        out = File(mode, owner, group, flags, tuple(times), unpacked=struct.unpack_from("<Q", inode, 84)[0])
        size = struct.unpack_from("<Q", fields(inode[92:])[8])[0] if 8 in fields(inode[92:]) else 0
        if kind == REGULAR and size:
            out.data = self.stream(private, size)
        for kind, key, value in records:
            if kind == XATTR:
                marks, length = struct.unpack_from("<HH", value)
                data = self.stream(*struct.unpack_from("<QQ", value, 4)) if marks & 1 else value[4:4 + length]
                out.attributes[key[2:-1].decode()] = marks & ~3, data
            elif kind == ENTRY and key[4:-1].decode() not in without:
                out.children[key[4:-1].decode()] = self.copy(struct.unpack_from("<Q", value)[0])
        return out


def fields(data):
    """The extended fields of an inode by type"""
    out = {}
    if data:
        count, _ = struct.unpack_from("<HH", data)
        at = 4 + 4 * count
        for index in range(count):
            kind, _, size = struct.unpack_from("<BBH", data, 4 + 4 * index)
            out[kind] = data[at:at + size]
            at += -(-size // 8) * 8
    return out


def container(blocks, root, name, identity, disk_identity, when):
    """The blocks of a new container by number, without those that are zero. root is the first directory of its volume,
    and when the time in nanoseconds at which it was made. The result depends on nothing else."""
    return Container(blocks, disk_identity).make(root, name, identity, when)


class Container:
    XID = 1
    BITMAPS = 16                            # states of the bitmap of the internal pool, one for each transaction
    TABLE = 2568                            # where the addresses of the lists of chunks begin in the space manager
    SPACE, REAP, FIRST, LIST, POOL_QUEUE, QUEUE, FILE_ROOT = range(1024, 1031)     # numbers of the objects

    def __init__(self, blocks, identity):
        self.identity, self.blocks = identity, blocks
        self.chunks = -(-blocks // CHUNK)
        self.lists = -(-self.chunks // 126)
        if blocks < 16384 or self.TABLE + 8 * self.lists + 8 > BLOCK:
            raise ValueError("a container has from 64 MiB to 2 TiB")
        # The two areas of the checkpoints grow with the disk as those that newfs_apfs made for disks of iOS
        self.states, self.memory = min(28 + 5 * self.chunks // 8, 280), min(2192 + 64 * self.chunks, 31616)
        self.pool = 3 * (self.chunks + self.lists)
        self.data, self.next = {}, 1
        self.state_base, self.memory_base = self.take(self.states), self.take(self.memory)
        self.bitmap_base, self.pool_base = self.take(self.BITMAPS), self.take(self.pool)

    def take(self, count=1):
        """Reserve the next blocks. Everything up to them is in use at the end."""
        first, self.next = self.next, self.next + count
        if self.next > self.blocks:
            raise ValueError("the files do not fit into the container")
        return first

    def put(self, at, number, kind, subtype, body):
        """Write an object. It may be longer than one block."""
        data = struct.pack("<8xQQII", number, self.XID, kind, subtype) + body
        self.data[at] = sealed(data + bytes(-len(data) % BLOCK))

    def physical(self, kind, subtype, body):
        at = self.take()
        self.put(at, at, PHYSICAL | kind, subtype, body)
        return at

    @staticmethod
    def room(level, count, fixed):
        """The bytes of the table of a node"""
        if not fixed:
            return max(64, -(-count // 8) * 64)
        # There is room for as many entries as the node can have. Above the leaves the values are numbers.
        return -(-(BLOCK - 56 - INFO) // (fixed[0] + (8 if level else fixed[1]) + 4) * 4 // 32) * 32

    def node(self, level, out, fixed, info):
        """The body of a node. info is the end of the root and empty for other nodes."""
        flags = (ROOT if info else 0) | (0 if level else LEAF) | (FIXED if fixed else 0)
        room = self.room(level, len(out), fixed)
        table, keys, values = b"", b"", b""
        for key, value in out:
            values = value + values
            table += struct.pack("<HH", len(keys), len(values)) if fixed else \
                struct.pack("<4H", len(keys), len(key), len(values), len(value))
            keys += key
        free = BLOCK - 56 - len(info) - room - len(keys) - len(values)
        return struct.pack("<HHI8H", flags, level, len(out), 0, room, len(keys), free, NONE16, 0, NONE16, 0) + \
            table.ljust(room, b"\0") + keys + bytes(free) + values + info

    def tree(self, records, subtype, flags, fixed=(), virtual=None):
        """Write a tree from its sorted records. Returns the address or number of the root and the nodes.

        virtual gives the numbers of the nodes of a virtual tree and notes where they are."""
        longest = [max((len(record[index]) for record in records), default=0) for index in (0, 1)] \
            if not fixed else fixed
        level, nodes, out = 0, 0, list(records)
        count = len(out)

        def write(kind, body):
            nonlocal nodes
            nodes += 1
            if virtual is None:
                return self.physical(kind, subtype, body)
            number, at = self.FILE_ROOT if kind == TREE else self.FILE_ROOT + len(virtual) + 1, self.take()
            self.put(at, number, kind, subtype, body)
            virtual[number] = at
            return number

        def fits(part, end):
            cost = sum(len(key) + len(value) for key, value in part)
            return 56 + self.room(level, len(part), fixed) + cost + end <= BLOCK
        while not fits(out, INFO):
            upper, part = [], []
            for record in out + [None]:
                if record is None or not fits(part + [record], 0):
                    upper.append((part[0][0], struct.pack("<Q", write(NODE, self.node(level, part, fixed, b"")))))
                    part = []
                part.append(record)
            out, level = upper, level + 1
        info = struct.pack("<6I2Q", flags, BLOCK, *(fixed or (0, 0)), *longest, count, nodes + 1)
        return write(TREE, self.node(level, out, fixed, info)), nodes

    def map(self, objects, flags):
        """Write an object map. Returns its address and its blocks."""
        records = [(struct.pack("<QQ", number, self.XID), struct.pack("<IIQ", 0, BLOCK, at))
                   for number, at in sorted(objects.items())]
        root, nodes = self.tree(records, OMAP, 0x12, (16, 16))
        return self.physical(OMAP, 0, struct.pack("<4I5Q", flags, 0, PHYSICAL | TREE, PHYSICAL | TREE, root, 0, 0, 0,
                                                  0)), nodes + 1

    def make(self, root, name, identity, when):
        files, extents, counts = self.files(root, when)
        objects = {}
        self.tree(files, FILES, 0x42, virtual=objects)
        mapping, used = self.map(objects, 0)
        places, more = self.tree(extents, EXTENTS, 0x52)
        snapshots, _ = self.tree([], SNAPSHOTS, 0x52)
        data = sum(struct.unpack_from("<Q", value)[0] & (1 << 60) - 1 for _, value in extents)
        used += len(objects) + more + 1 + data
        volume = struct.pack("<4s I 3Q Q 3Q", b"APSB", 0, 2, 0, NORMALIZED, 0, 0, 0, used)
        volume += struct.pack("<HHIIIHH", 5, 0, 0, 6, 0, 1, 0)
        volume += struct.pack("<3I 6Q", TREE, PHYSICAL | TREE, PHYSICAL | TREE, mapping, self.FILE_ROOT, places,
                              snapshots, 0, 0)
        volume += struct.pack("<8Q", *counts, 0, data, 0)
        volume += identity.bytes + struct.pack("<QQ", when, 1)
        volume += struct.pack("<32sQQ", b"UniXNU madrid data_volume", when, self.XID) + bytes(48 * 8)
        volume += name.encode().ljust(256, b"\0") + struct.pack("<IHH", 3, 0, 0)
        at = self.take()
        self.put(at, self.FIRST, VOLUME, 0, volume)
        outer, _ = self.map({self.FIRST: at}, 1)
        self.checkpoint(outer, self.FILE_ROOT + len(objects))
        return self.data

    def files(self, root, when):
        """The records of all files and their extents, with the next number and the files of each kind"""
        records, extents, counts, number = [], [], {REGULAR: 0, DIRECTORY: -2, LINK: 0}, 16

        def stream(own, data):
            """Write the contents of a file or a long attribute"""
            if data:
                blocks = -(-len(data) // BLOCK)
                at = self.take(blocks)
                self.data[at] = data + bytes(-len(data) % BLOCK)
                records.append((head(own, FILE_EXTENT) + bytes(8), struct.pack("<QQQ", blocks * BLOCK, at, 0)))
                extents.append((head(at, EXTENT), struct.pack("<QQI", 1 << 60 | blocks, own, 1)))
            records.append((head(own, STREAM), struct.pack("<I", 1)))
            return struct.pack("<5Q", len(data), -(-len(data) // BLOCK) * BLOCK, 0, len(data), 0)

        def add(file, name, parent, own):
            nonlocal number
            kind, marks = file.mode & KIND, 0x8000
            if kind not in counts or len(name.encode()) > 255 or kind != DIRECTORY and file.children:
                raise ValueError(f"{name} cannot be a file here")
            counts[kind] += 1
            for title, (flags, data) in file.attributes.items():
                if title == "com.apple.ResourceFork":
                    marks = marks & ~0x8000 | 0x4000
                place = struct.pack("<HH", flags | 2, len(data)) + data
                if len(data) > EMBEDDED or title == "com.apple.ResourceFork":
                    number += 1
                    place = struct.pack("<HHQ", flags | 1, 48, number - 1) + stream(number - 1, data)
                text = title.encode() + b"\0"
                records.append((head(own, XATTR) + struct.pack("<H", len(text)) + text, place))
            text = name.encode() + b"\0"
            extra = [(4, 2, text)]
            if kind == REGULAR and (file.data or not file.unpacked):
                extra.append((8, 0x20, stream(own, file.data)))
            marks |= 0x40000 if file.unpacked else 0
            inode = struct.pack("<7Q", parent, own, *file.times, marks)
            inode += struct.pack("<IIIIIIHHQ", len(file.children) if kind == DIRECTORY else 1, 0, 1, file.flags,
                                 file.owner, file.group, file.mode, 0, file.unpacked)
            padded = [data + bytes(-len(data) % 8) for _, _, data in extra]
            inode += struct.pack("<HH", len(extra), sum(map(len, padded)))
            inode += b"".join(struct.pack("<BBH", kind, flags, len(data)) for kind, flags, data in extra)
            records.append((head(own, INODE), inode + b"".join(padded)))
            records.append((entry_key(parent, name), struct.pack("<QQH", own, when, kind >> 12)))
            for title, child in file.children.items():
                number += 1
                add(child, title, own, number - 1)
        add(root, "root", 1, 2)
        add(File(DIRECTORY | 0o644, times=(when,) * 4), "private-dir", 1, 3)
        return sorted(records, key=lambda record: order(record[0])), extents, \
            (number, counts[REGULAR], counts[DIRECTORY], counts[LINK], 0)

    def limit(self, blocks):
        """The most nodes in the tree of blocks that become free, out of so many. XNU refuses any other number."""
        share = 64 if self.blocks < 1 << 18 else 32 if self.blocks < 1 << 20 else 16
        nodes = min(-(-blocks // share // 71), 512)
        return 3 if nodes == 2 else nodes

    def checkpoint(self, objects, number):
        """Write what the kernel keeps in memory, the bitmaps of the disk and the superblock"""
        used, lists = self.next, []
        pool = self.pool_base + self.lists
        for first in range(0, self.chunks, 126):
            rows_ = b""
            part = range(first, min(first + 126, self.chunks))
            for chunk in part:
                start = chunk * CHUNK
                size, taken = min(CHUNK, self.blocks - start), max(0, min(CHUNK, used - start))
                if taken:
                    self.data[pool] = ((1 << taken) - 1).to_bytes(BLOCK, "little")
                rows_ += struct.pack("<QQIIQ", self.XID, start, size, size - taken, pool if taken else 0)
                pool += 1 if taken else 0
            at = self.pool_base + first // 126
            self.put(at, at, PHYSICAL | CHUNKS, 0, struct.pack("<II", first // 126, len(part)) + rows_)
            lists.append(at)
        self.data[self.bitmap_base] = ((1 << pool - self.pool_base) - 1).to_bytes(BLOCK, "little")
        queues = [(0, self.POOL_QUEUE, 0, self.limit(self.pool), 0, 0, 0),
                  (0, self.QUEUE, 0, self.limit(self.blocks), 0, 0, 0), (0,) * 7]
        space = struct.pack("<4I", BLOCK, CHUNK, 126, 507)
        space += struct.pack("<QQIIQIIQ", self.blocks, self.chunks, self.lists, 0, self.blocks - used, self.TABLE, 0, 0)
        space += struct.pack("<QQIIQIIQ", 0, 0, 0, 0, 0, self.TABLE + 8 * self.lists, 0, 0)
        space += struct.pack("<IIQIIQQQQ", 1, self.BITMAPS, self.pool, 1, self.BITMAPS, self.bitmap_base,
                             self.pool_base, 0, 0)
        space += b"".join(struct.pack("<QQQHHIQ", *queue) for queue in queues)
        space += struct.pack("<HH5I", 1, self.BITMAPS - 1, 2520, 2528, 2536, 1, 2520)
        space = space.ljust(2520 - 32, b"\0") + struct.pack("<QQ", self.XID, 0)
        space += struct.pack("<16H", NONE16, *range(2, self.BITMAPS), NONE16) + struct.pack(f"<{len(lists)}Q", *lists)
        reaper = struct.pack("<4Q4I3QII", 1, 0, self.LIST, self.LIST, 1, 1, 0, 0, 0, 0, 0, 0, BLOCK - 112)
        listing = struct.pack("<Q6I", 0, 0, 100, 0, NONE32, NONE32, 0)
        listing += b"".join(struct.pack("<I36x", index + 1 if index < 99 else NONE32) for index in range(100))
        empty = self.node(0, [], (16, 8), struct.pack("<6I2Q", 0xe, BLOCK, 16, 8, 16, 0, 0, 1))
        memory = [(self.REAP, REAPER, 0, reaper), (self.LIST, REAP_LIST, 0, listing), (self.SPACE, SPACEMAN, 0, space),
                  (self.POOL_QUEUE, TREE, FREE_QUEUE, empty), (self.QUEUE, TREE, FREE_QUEUE, empty)]
        places = b""
        for index, (own, kind, subtype, body) in enumerate(memory):
            self.put(self.memory_base + index, own, EPHEMERAL | kind, subtype, body)
            places += struct.pack("<4I3Q", EPHEMERAL | kind, subtype, BLOCK, 0, 0, own, self.memory_base + index)
        self.put(self.state_base, self.state_base, PHYSICAL | MAP, 0, struct.pack("<II", 1, len(memory)) + places)
        top = struct.pack("<4sIQ3Q", b"NXSB", BLOCK, self.blocks, 0, 0, 2) + self.identity.bytes
        top += struct.pack("<QQ", number, self.XID + 1)
        top += struct.pack("<IIQQ6I", self.states, self.memory, self.state_base, self.memory_base, 2, len(memory), 0, 2,
                           0, len(memory))
        top += struct.pack("<3QII", self.SPACE, objects, self.REAP, 0, min(100, -(-self.blocks // CHUNK // 4)))
        top += struct.pack("<100Q", self.FIRST, *[0] * 99) + bytes(8 * 32 + 72) + struct.pack("<Q", 0x800040001)
        for at in (0, self.state_base + 1):
            self.put(at, 1, EPHEMERAL | SUPERBLOCK, 0, top)
