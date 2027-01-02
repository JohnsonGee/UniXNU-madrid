#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Make what mdr-install writes into the file for iOS: the system and an empty data volume in one disk.

usage: install_disk.py OUTPUT GIB SYSTEM

SYSTEM is a disk of tools/system_disk.py, and GIB the size of the file under Android. The disk of iOS gets the same
partitions at the same places, and behind them ios_data, which takes the rest and has what iOS needs in
/private/var (tools/data_volume.py). OUTPUT must be a new file. It has files of Apple if SYSTEM has them, so it is not
for others. Nothing is written to a device.

OUTPUT lists runs of blocks with their SHA-256 and then has their contents, see package/install/Contents.h. Blocks of
the system that are zero are in the list only, and the free blocks of the data volume are in no run.
"""
import argparse
from hashlib import sha256
from pathlib import Path
import struct
import sys
import uuid

import apfs
from data_volume import contents, identity
from system_disk import BLOCK, MIB, Partition, layout, table

RUN, RUNS, DATA = 1024, 65536, "ios_data"
ZERO = bytes(BLOCK)


def partitions(disk):
    """The partitions of a disk of tools/system_disk.py in their order"""
    disk.seek(2 * BLOCK)
    rows = []
    while any((entry := disk.read(128))[:16]):
        first, last = struct.unpack_from("<QQ", entry, 32)
        rows.append(Partition(entry[56:].decode("utf-16-le").rstrip("\0"), first, last - first + 1))
    return rows


def volume(blocks, root):
    """The blocks of the data volume that count, by number. Those up to the last one that is in use are zero if they
    are not there, and the others are free."""
    own = identity()
    return apfs.container(blocks, root, "Data", own, uuid.uuid5(own, "container"), root.times[1])


def listing(rows, blocks):
    """Both copies of the partition table as pieces: the blocks at the start with the first one, and those at the end"""
    parts = {at: data + bytes(-len(data) % BLOCK) for at, data in table(rows, blocks)}
    return (0, parts.pop(0) + parts.pop(1) + parts.pop(2)), sorted(parts.items())


def pieces(disk, rows, data, blocks):
    """Everything that is written, as first block and contents, in the order of the disk. No piece has more than RUN
    blocks."""
    start, backup = listing(rows, blocks)
    yield start
    for row in rows[:-1]:
        for at in range(0, row.blocks, RUN):
            disk.seek((row.first + at) * BLOCK)
            yield row.first + at, disk.read(min(RUN, row.blocks - at) * BLOCK)
    first, parts_of_data = rows[-1].first, {}
    for at, piece in data.items():
        for i in range(0, len(piece), BLOCK):
            parts_of_data[at + i // BLOCK] = piece[i:i + BLOCK].ljust(BLOCK, b"\0")
    end = max(parts_of_data) + 1
    for at in range(0, end, RUN):
        yield first + at, b"".join(parts_of_data.get(i, ZERO) for i in range(at, min(at + RUN, end)))
    yield from backup


def runs(parts):
    """Split the pieces where zeros begin and end, and join zeros that touch."""
    zeros = None
    for first, piece in parts:
        if len(piece) % BLOCK:
            raise ValueError(f"the piece at block {first} has {len(piece)} bytes")
        blocks, start = len(piece) // BLOCK, 0
        empty = [first + i > 1 and piece[i * BLOCK:(i + 1) * BLOCK] == ZERO for i in range(blocks)]
        for at in range(1, blocks + 1):
            if at < blocks and empty[at] == empty[start]:
                continue
            if empty[start]:
                if zeros and sum(zeros) == first + start:
                    zeros = zeros[0], zeros[1] + at - start
                else:
                    if zeros:
                        yield *zeros, None
                    zeros = first + start, at - start
            else:
                if zeros:
                    yield *zeros, None
                    zeros = None
                yield first + start, at - start, piece[start * BLOCK:at * BLOCK]
            start = at
    if zeros:
        yield *zeros, None


def save(output, blocks, parts):
    """Write the file for a disk of so many blocks from its pieces. Returns the runs and the bytes that they have."""
    total, described, body = 0, [], Path(f"{output}.part")
    # The list comes first but is known last, so the contents go through a file of their own.
    try:
        with open(body, "xb") as out:
            for first, count, piece in runs(parts):
                digest = sha256(piece).digest() if piece else bytes(32)
                described.append(struct.pack("<QII32s", first, count, piece is None, digest))
                total += out.write(piece or b"")
        if len(described) > RUNS:
            raise ValueError(f"{len(described)} runs")
        fields = struct.pack("<QII", blocks, BLOCK, len(described)) + b"".join(described)
        head = b"MDRDISK1" + sha256(fields).digest() + fields
        with open(output, "xb") as out, open(body, "rb") as source:
            out.write(head + bytes(-len(head) % BLOCK))
            while part := source.read(MIB):
                out.write(part)
    finally:
        body.unlink(missing_ok=True)
    return len(described), total


def write(output, size, system):
    """Make the file for a disk of size bytes. Returns the partitions, the runs and the bytes that they have."""
    with open(system, "rb") as disk:
        found = partitions(disk)
        sizes = {row.name: row.blocks * BLOCK for row in found}
        if not found or DATA in sizes:
            raise ValueError("this is no disk of tools/system_disk.py")
        _, used = layout(sizes)
        # layout begins each partition at a whole mebibyte and leaves one at the end.
        rows, blocks = layout({**sizes, DATA: size - used * BLOCK})
        if rows[:-1] != found or blocks * BLOCK != size:
            raise ValueError("the partitions of the system are not where they are expected")
        data = volume(rows[-1].blocks, contents(system))
        return rows, *save(output, blocks, pieces(disk, rows, data, blocks))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("output", type=Path)
    parser.add_argument("size", type=int, metavar="GIB")
    parser.add_argument("system", type=Path)
    options = parser.parse_args()
    try:
        rows, count, total = write(options.output, options.size << 30, options.system)
    except (OSError, ValueError) as error:
        sys.exit(f"install_disk: {error}")
    for row in rows:
        print(f"{row.name}: {row.blocks} blocks from block {row.first}")
    print(f"{count} runs with {total / MIB:.0f} MiB")


if __name__ == "__main__":
    main()
