#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Write the disk of the virtual board: a GUID partition table and the system images of iOS behind it.

usage: system_disk.py OUTPUT NAME=IMAGE... [--roots FILE]

Every image becomes a partition of 4096-byte blocks with this name, byte for byte. The kernel publishes the partitions
whose names begin with "ios_" (package/iokit/VirtualStorage.cpp). Blocks of zeros stay holes in OUTPUT, which must be a
new file. Nothing is written to a device. docs/system-volume.md says where the images come from.

It also prints the APFS volumes of every image. tools/kernel_boot.py takes the UUID of the one to mount.

With --roots every image gets a second partition, NAME.tree, with the SHA-256 digests of its blocks as
package/links/HashTree.h reads them. FILE gets the number of blocks and the last digest of each tree. They belong into
the boot image. With tools/kernel_boot.py --roots the kernel refuses a block that does not match.
"""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import struct
import sys
from typing import NamedTuple
import uuid
import zlib

BLOCK, ENTRY, ENTRIES, MIB = 4096, 128, 128, 1 << 20
TABLE = ENTRY * ENTRIES // BLOCK            # blocks of the list of partitions
DIGEST, FANOUT = 32, BLOCK // 32            # of the tree, and the digests in each of its blocks
APFS = uuid.UUID("7c3457ef-0000-11aa-aa11-00306543ecac")
TREE = ".tree"
ZERO = bytes(BLOCK)
ZERO_DIGEST = sha256(ZERO).digest()
NAMES = uuid.UUID("0b6f9f0a-5d0e-4c0c-9a35-6d1c5b7a4e21")   # the same names give the same disk


class Partition(NamedTuple):
    name: str
    first: int
    blocks: int


def layout(sizes):
    """Place the images one after the other, each from a whole mebibyte on. Returns the partitions and all blocks."""
    rows, at = [], MIB // BLOCK
    for name, size in sizes.items():
        if not name.isascii() or not name.isprintable() or not 0 < len(name) <= 36:
            raise ValueError(f"{name!r} cannot name a partition")
        if not size or size % BLOCK:
            raise ValueError(f"{name} has {size} bytes, which are no whole blocks")
        rows.append(Partition(name, at, size // BLOCK))
        at += -(-size // MIB) * MIB // BLOCK
    if not 0 < len(rows) <= ENTRIES:
        raise ValueError(f"{len(rows)} partitions")
    return rows, at + MIB // BLOCK


def table(rows, blocks):
    """The parts of the partition table as block number and contents."""
    disk = uuid.uuid5(NAMES, " ".join(f"{row.name} {row.blocks}" for row in rows))
    listing = b"".join(struct.pack("<16s16s3Q72s", APFS.bytes_le, uuid.uuid5(disk, row.name).bytes_le, row.first,
                                   row.first + row.blocks - 1, 0, row.name.encode("utf-16-le")) for row in rows)
    listing = listing.ljust(TABLE * BLOCK, b"\0")

    def header(own, other, first):
        fields = [b"EFI PART", 0x10000, 92, 0, 0, own, other, 2 + TABLE, blocks - TABLE - 2, disk.bytes_le, first,
                  ENTRIES, ENTRY, zlib.crc32(listing)]
        fields[3] = zlib.crc32(struct.pack("<8s4I4Q16sQ3I", *fields))
        return struct.pack("<8s4I4Q16sQ3I", *fields)

    protection = struct.pack("<446x4B4B2I48x2s", 0, 0, 2, 0, 0xee, 0xff, 0xff, 0xff, 1, min(blocks - 1, 0xffffffff),
                             b"\x55\xaa")
    return [(0, protection), (1, header(1, blocks - 1, 2)), (2, listing), (blocks - 1 - TABLE, listing),
            (blocks - 1, header(blocks - 1, 1, blocks - 1 - TABLE))]


def volumes(data):
    """The superblocks of APFS volumes in whole blocks, as (number, version, UUID, name)."""
    at = -1
    while (at := data.find(b"APSB", at + 1)) >= 0:
        block = data[at - 32:at - 32 + BLOCK]
        if at % BLOCK == 32 and checksum(block[8:]) == struct.unpack_from("<Q", block)[0]:
            name = block[704:960].partition(b"\0")[0].decode("utf8", "replace")
            yield *struct.unpack_from("<QQ", block, 8), uuid.UUID(bytes=block[240:256]), name


def checksum(data):
    """The Fletcher sum that begins every object of APFS"""
    low = high = 0
    for word, in struct.iter_unpack("<I", data):
        low += word
        high += low
    size = 0xffffffff
    first = size - (low + high) % size
    return (size - (low + first) % size) << 32 | first


def levels(blocks):
    """The blocks in each level of the tree of so many blocks"""
    sizes = []
    while not sizes or blocks > 1:
        blocks = -(-blocks // FANOUT)
        sizes.append(blocks)
    return sizes


def digests(data):
    return b"".join(ZERO_DIGEST if (block := data[at:at + BLOCK]) == ZERO else sha256(block).digest()
                    for at in range(0, len(data), BLOCK))


def tree(leaves):
    """All levels above the digests of the blocks, and the last digest"""
    out, level = [], leaves
    while True:
        level += bytes(-len(level) % BLOCK)
        out.append(level)
        if len(level) == BLOCK:
            return b"".join(out), sha256(level).digest()
        level = digests(level)


def write(output, images, roots=None):
    """Make the disk from images by name. Returns its partitions and the last state of the volumes in each.

    The trees are made if roots is a dictionary, which gets the root of each."""
    sizes = {name: Path(path).stat().st_size for name, path in images.items()}
    if roots is not None:
        if any(name + TREE in sizes for name in sizes):
            raise ValueError("an image has the name of a tree")
        sizes |= {name + TREE: sum(levels(-(-size // BLOCK))) * BLOCK for name, size in sizes.items()}
    rows, blocks = layout(sizes)
    found = {name: {} for name in images}
    with open(output, "xb") as disk:
        disk.truncate(blocks * BLOCK)
        for at, data in table(rows, blocks):
            disk.seek(at * BLOCK)
            disk.write(data)
        for row in rows[:len(images)]:
            leaves = []
            with open(images[row.name], "rb") as image:
                for at in range(0, row.blocks * BLOCK, MIB):
                    data = image.read(MIB)
                    if data.count(0) != len(data):
                        disk.seek(row.first * BLOCK + at)
                        disk.write(data)
                    for number, version, *volume in volumes(data):
                        found[row.name][number] = max(found[row.name].get(number, (0,)), (version, *volume))
                    if roots is not None:
                        leaves.append(digests(data))
            if roots is not None:
                data, last = tree(b"".join(leaves))
                disk.seek(next(other.first for other in rows if other.name == row.name + TREE) * BLOCK)
                disk.write(data)
                roots[row.name + TREE] = struct.pack("<Q", row.blocks) + last
    return rows, {name: [volume[1:] for volume in rows.values()] for name, rows in found.items()}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("output", type=Path)
    parser.add_argument("images", nargs="+", metavar="NAME=IMAGE")
    parser.add_argument("--roots", type=Path, metavar="FILE", help="add the trees and write their roots here")
    options = parser.parse_args()
    images = dict(text.partition("=")[::2] for text in options.images)
    if len(images) != len(options.images) or not all(images.values()):
        parser.error("every image needs a name of its own, like ios_system=FILE")
    roots = {} if options.roots else None
    try:
        rows, found = write(options.output, images, roots)
        if options.roots:
            options.roots.write_text(json.dumps({name: value.hex() for name, value in roots.items()}, indent=2) + "\n")
    except (OSError, ValueError) as error:
        sys.exit(f"system_disk: {error}")
    for row in rows:
        print(f"{row.name}: {row.blocks} blocks from block {row.first}")
        for identity, name in found.get(row.name, ()):
            print(f"  volume {str(identity).upper()} {name}")


if __name__ == "__main__":
    main()
