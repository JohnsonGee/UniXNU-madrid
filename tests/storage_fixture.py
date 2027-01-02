# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""A storage device with made-up contents for the code in package/links, and GUID partition tables for it.

The tables are written here from the UEFI specification, apart from the reader in links/PartitionTable.c.
"""
import ctypes
from ctypes import POINTER, c_bool, c_uint, c_uint8, c_uint16, c_uint32, c_uint64
import hashlib
import random
import struct
import uuid
import zlib

from sequence import HOST_FLAGS, PACKAGE, ROOT, compile_all, shared_library

PAGE = 16384
LINUX_DATA = uuid.UUID("0fc63daf-8483-4772-8e79-3d69d8477de4")
Blocks = ctypes.CFUNCTYPE(c_uint64, c_uint, POINTER(c_uint32))
Read = ctypes.CFUNCTYPE(c_bool, c_uint, c_uint64, c_uint32, POINTER(c_uint8))
Write = ctypes.CFUNCTYPE(c_bool, c_uint, c_uint64, c_uint32, POINTER(c_uint8), c_bool)


class Unit(ctypes.Structure):
    _fields_ = [("generation", c_uint64), ("blocks", c_uint64), ("block_bytes", c_uint32), ("number", c_uint8)]


class Partition(ctypes.Structure):
    _fields_ = [("type", c_uint8 * 16), ("id", c_uint8 * 16), ("first", c_uint64), ("blocks", c_uint64),
                ("attributes", c_uint64), ("entry", c_uint32), ("name", c_uint16 * 36)]


class Table(ctypes.Structure):
    _fields_ = [("unit", Unit), ("disk", c_uint8 * 16), ("first", c_uint64), ("last", c_uint64),
                ("entries", c_uint32), ("count", c_uint32), ("list", Partition * 256), ("backup", c_bool),
                ("entry", c_uint32)]


class Extent(ctypes.Structure):
    _fields_ = [("start", c_uint64), ("first", c_uint64), ("blocks", c_uint64)]


class Disk(ctypes.Structure):
    _fields_ = [("queue", ctypes.c_void_p), ("unit", Unit), ("blocks", c_uint64), ("extents", POINTER(Extent)),
                ("count", c_uint32), ("writable", c_bool), ("start", c_uint64)]


def load(out, sources, exports):
    """Compile sources of package/ with the fixture. The caller adds the types of its functions."""
    names = ("StorageQueue", "PartitionTable", *sources)
    paths = [*(PACKAGE / f"links/{name}.c" for name in names), ROOT / "tests/storage_fixture.c"]
    objects = compile_all(paths, ["-O2", *HOST_FLAGS], out)
    exports = ["test_storage", "test_storage_writes", "mdr_queue_unit", "mdr_table_read", *exports]
    code = ctypes.CDLL(str(shared_library(out, "storage", objects, exports)))
    code.test_storage.argtypes = [Blocks, Read]
    code.test_storage.restype = ctypes.c_void_p
    code.test_storage_writes.argtypes = [Write]
    code.test_storage_writes.restype = None
    code.mdr_queue_unit.argtypes = [ctypes.c_void_p, c_uint, POINTER(Unit)]
    code.mdr_queue_unit.restype = c_bool
    code.mdr_table_read.argtypes = [ctypes.c_void_p, POINTER(Unit), ctypes.c_char_p, POINTER(Table)]
    return code


class Device:
    """Logical units by number, each a pair of its contents and the size of a block"""

    def __init__(self, code, units):
        self.code, self.units, self.reads, self.fail_at, self.silent = code, units, [], None, None
        self.missing = 0x525  # illegal request, no such unit
        self._calls = Blocks(self._blocks), Read(self._read)
        self.restart()

    def restart(self):
        """Start the link again, which ends all units that were opened before."""
        self.queue = self.code.test_storage(*self._calls)

    def _blocks(self, unit, block_bytes):
        if unit == self.silent:
            return 2**64 - 1
        if unit not in self.units:
            block_bytes[0] = self.missing
            return 0
        data, size = self.units[unit]
        block_bytes[0] = size
        return len(data) // size

    def _read(self, unit, first, blocks, out):
        self.reads.append((unit, first, blocks))
        if self.fail_at is not None and len(self.reads) > self.fail_at:
            return False
        data, size = self.units[unit]
        part = bytes(data[first * size:(first + blocks) * size])
        ctypes.memmove(out, part, len(part))
        return len(part) == blocks * size

    def unit(self, number):
        unit = Unit()
        return unit if self.code.mdr_queue_unit(self.queue, number, unit) else None


class Cached(Device):
    """A device that can be written. It keeps writes in a cache, which it loses in part when its power is cut."""

    def __init__(self, code, units, cut=None):
        """cut is the number of the write or flush during which the power goes."""
        self.cut, self.count, self.pending = cut, 0, []
        self._write_call = Write(self._write)
        super().__init__(code, units)

    def restart(self):
        super().restart()
        self.code.test_storage_writes(self._write_call)

    def _read(self, unit, first, blocks, out):
        if not super()._read(unit, first, blocks, out):
            return False
        size = self.units[unit][1]
        for block, data in self.pending:            # all for the same unit
            if first <= block < first + blocks:
                ctypes.memmove(ctypes.addressof(out.contents) + (block - first) * size, data, size)
        return True

    def _write(self, unit, first, blocks, data, durable):
        self.count += 1
        size = self.units[unit][1]
        new = [(first + i, ctypes.string_at(ctypes.addressof(data.contents) + i * size, size))
               for i in range(blocks)]
        if self.count == self.cut:
            self.pending += new
            return False
        if self.cut and self.count > self.cut:
            raise AssertionError("a request after the power was cut")
        if durable:                                 # a flush, or blocks that replace what the cache has for them
            numbers = range(first, first + blocks)
            self.settle(unit, new if blocks else self.pending)
            self.pending = [item for item in self.pending if item[0] not in numbers] if blocks else []
        else:
            self.pending += new
        return True

    def settle(self, unit, items):
        contents, size = self.units[unit]
        for block, data in items:
            contents[block * size:(block + 1) * size] = data

    def lose(self, unit, chance):
        """Cut the power: some of the blocks in the cache reach the media, in any order."""
        kept = [item for item in self.pending if chance.random() < 0.5]
        chance.shuffle(kept)
        self.settle(unit, kept)
        self.pending = []


class Sparse:
    """Zeros of any length with the few pieces that were written"""

    def __init__(self, size):
        self.size, self.pieces = size, {}

    def __len__(self):
        return self.size

    def __setitem__(self, place, data):
        self.pieces[place.start] = bytes(data)

    def __getitem__(self, place):
        out = bytearray(place.stop - place.start)
        for at, data in self.pieces.items():
            begin, end = max(at, place.start), min(at + len(data), place.stop)
            if begin < end:
                out[begin - place.start:end - place.start] = data[begin - at:end - at]
        return out

    def save(self, path):
        """Write a new file, which only takes space for the pieces."""
        with open(path, "xb") as out:
            out.truncate(self.size)
            for at, data in self.pieces.items():
                out.seek(at)
                out.write(data)


def entry(name, first, last, *, kind=LINUX_DATA, identity=None, attributes=0):
    """One partition. Its identity comes from the name unless it is given."""
    identity = uuid.uuid5(uuid.NAMESPACE_URL, name) if identity is None else identity
    return struct.pack("<16s16s3Q72s", kind.bytes_le, identity.bytes_le, first, last, attributes,
                       name.encode("utf-16-le"))


def header(fields, block, size=92):
    """A header from the values of fields, with its checksum"""
    data = struct.pack("<8sIIII4Q16sQIII", b"EFI PART", fields.get("revision", 0x10000), size, 0,
                       fields.get("reserved", 0), fields["self"], fields["other"], fields["first"], fields["last"],
                       fields["disk"], fields["list"], fields["count"], fields["entry_bytes"], fields["sum"])
    data = data.ljust(size, b"\0")
    return (data[:16] + struct.pack("<I", zlib.crc32(data)) + data[20:]).ljust(block, b"\0")


def protection(block, records=None):
    """Block 0, which keeps tools without an idea of GPT away"""
    records = [struct.pack("<B3sB3sII", 0, b"\0\2\0", 0xee, b"\xff" * 3, 1, 0xffffffff)] if records is None else records
    return (bytes(446) + b"".join(records).ljust(64, b"\0") + b"\x55\xaa").ljust(block, b"\0")


def table(entries, blocks, block=4096, *, entry_bytes=128, count=128, size=92, primary=None, backup=None, fill=0,
          data=None):
    """The contents of a unit with both copies of a table. primary and backup change fields of their headers.

    data is an empty medium of this size if a bytearray would be too large."""
    listing = b"".join(e.ljust(entry_bytes, b"\0") for e in entries).ljust(entry_bytes * count, b"\0")
    span = -(-len(listing) // block)
    fields = {"first": 2 + span, "last": blocks - span - 2, "disk": uuid.UUID(int=0x1234 << 64 | 5).bytes_le,
              "count": count, "entry_bytes": entry_bytes, "sum": zlib.crc32(listing)}
    data = bytearray(bytes([fill]) * (blocks * block)) if data is None else data

    def put(at, part):
        data[at * block:at * block + len(part)] = part
    put(0, protection(block))
    put(1, header({**fields, "self": 1, "other": blocks - 1, "list": 2, **(primary or {})}, block, size))
    put(2, listing)
    put(blocks - 1 - span, listing)
    put(blocks - 1, header({**fields, "self": blocks - 1, "other": 1, "list": blocks - 1 - span, **(backup or {})},
                           block, size))
    return data


def unit(size, parts, block=4096):
    """An empty unit with these partitions one after the other, as (name, bytes). None takes what is left at the end."""
    blocks, at, listing = size // block, 2 + PAGE // block, []
    for number, (name, length) in enumerate(parts):
        last = blocks - PAGE // block - 2 if length is None else at + length // block - 1
        listing.append(entry(name, at, last, identity=uuid.uuid5(uuid.NAMESPACE_URL, f"{number} {name} {size}")))
        at = last + 1
    return table(listing, blocks, block, data=Sparse(blocks * block))


def witness(*partitions):
    """What a pass says about the partition of the file, vbmeta_a and vbmeta_b"""
    return hashlib.sha256(b"".join(hashlib.sha256(data[:32 << 20]).digest() for data in partitions)).digest()


def file_map(found, place, extents, blocks, *, flags=0, tail=b"", **fields):
    """A map for links/FileMap.c. extents has (place in the file, place in the partition, blocks)."""
    fields = {"magic": b"MDRFILE2", "disk": bytes(found.disk), "partition": bytes(place.id),
              "first": place.first, "last": place.first + place.blocks - 1, "blocks": blocks,
              "block_bytes": found.unit.block_bytes, "flags": flags, "count": len(extents), "head": 1, **fields}
    magic = fields.pop("magic")
    body = struct.pack("<16s16sQQQIIII", *fields.values()) + b"".join(struct.pack("<QQQ", *e) for e in extents) + tail
    return magic + hashlib.sha256(body).digest() + body


def file_pass(data, seen, magic=b"MDRPASS1"):
    """The pass for a map with the witness of now"""
    body = data[8:40] + seen
    return magic + hashlib.sha256(body).digest() + body


def contents(data, block, seed):
    """Fill the blocks between both copies of a table of 128 entries with bytes of their own."""
    span = PAGE // block
    first, end = (2 + span) * block, len(data) - (span + 1) * block
    made, step = random.Random(seed), 1 << 26   # randbytes of Python 3.12 ends at 256 MiB
    for at in range(first, end, step):
        data[at:min(at + step, end)] = made.randbytes(min(step, end - at))
    return data
