#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Write the data disk of the virtual board: a new APFS volume for iOS between two partitions that nobody may touch.

usage: data_volume.py OUTPUT MIB SYSTEM

SYSTEM is a disk of tools/system_disk.py. iOS keeps what a new data volume has to contain in /private/var of the system
volume. MIB is the size of the volume. OUTPUT must be a new file. Nothing is written to a device.

The disk has these partitions, one right behind the other:

  before     1 MiB of a pattern
  ios_data   the volume. Its UUID is the one in configs/madrid_defconfig.
  after      1 MiB of the pattern
  mdr_marks  1 MiB for the test in package/iokit/DataTest.cpp, which writes the first block

The kernel writes to no other partition than ios_data and mdr_marks. docs/data-volume.md has the tests.
"""
import argparse
from hashlib import sha256
from pathlib import Path
import re
import sys
import uuid

import apfs
from system_disk import BLOCK, MIB, layout, table

ROOT = Path(__file__).resolve().parents[1]
FIRST, GUARD = "ios_system", 1 * MIB
# iOS copies this folder to the data volume by itself when it starts for the first time.
STAGED = "staged_system_apps"
# The system volume lacks this folder, and nothing makes it during a start. usermanagerd keeps its list of users there.
# Without the folder it cannot write a first one, and aborts each time that it starts.
KEYBAGS = "keybags"


def identity():
    """The UUID that the kernel looks for"""
    text = (ROOT / "configs/madrid_defconfig").read_text("utf8")
    return uuid.UUID(re.search(r'^CONFIG_XNU_OWNER_DATA_VOLUME_UUID="(.*)"$', text, re.M)[1])


def pattern(name):
    """The contents of a guard. Each block is different, so a block that moved is noticed."""
    return b"".join(sha256(f"{name} {number}".encode()).digest() * (BLOCK // 32) for number in range(GUARD // BLOCK))


def contents(system):
    """What a new data volume has, and when the system volume was made"""
    with open(system, "rb") as disk:
        volume = apfs.Volume(disk, first(disk, FIRST))
        root = volume.copy(volume.find("private/var"), (STAGED,))
    root.children.setdefault(KEYBAGS, apfs.File(apfs.DIRECTORY | 0o700, times=root.times))
    return root


def first(disk, name):
    """Where the partition with this name begins on a disk of tools/system_disk.py, in bytes"""
    disk.seek(2 * BLOCK)
    for entry in iter(lambda: disk.read(128), b""):
        if not any(entry[:16]):
            break
        if entry[56:].decode("utf-16-le").rstrip("\0") == name:
            return int.from_bytes(entry[32:40], "little") * BLOCK
    raise ValueError(f"the disk has no partition {name}")


def write(output, size, root):
    """Make the disk. size is the one of the volume in bytes. Returns the partitions."""
    own, when = identity(), root.times[1]
    blocks = apfs.container(size // BLOCK, root, "Data", own, uuid.uuid5(own, "container"), when)
    rows, end = layout({"before": GUARD, "ios_data": size, "after": GUARD, "mdr_marks": GUARD})
    parts = [(0, at, data) for at, data in table(rows, end)]
    parts += [(rows[1].first, at, data) for at, data in blocks.items()]
    parts += [(row.first, 0, pattern(row.name)) for row in (rows[0], rows[2])]
    with open(output, "xb") as disk:
        disk.truncate(end * BLOCK)
        for start, at, data in parts:
            disk.seek((start + at) * BLOCK)
            disk.write(data)
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("output", type=Path)
    parser.add_argument("size", type=int, metavar="MIB")
    parser.add_argument("system", type=Path)
    options = parser.parse_args()
    try:
        rows = write(options.output, options.size * MIB, contents(options.system))
    except (OSError, ValueError) as error:
        sys.exit(f"data_volume: {error}")
    for row in rows:
        print(f"{row.name}: {row.blocks} blocks from block {row.first}")
    print(f"  volume {str(identity()).upper()} Data")


if __name__ == "__main__":
    main()
