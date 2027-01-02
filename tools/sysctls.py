#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""List the sysctls that the kernel of iOS has and the prelinked kernel of this port lacks.

usage: sysctls.py KERNELCACHE KERNEL

KERNELCACHE is the decompressed kernel of the IPSW, KERNEL the result of tools/prelink.py. A program that asks for a
sysctl that does not exist gets ENOENT. Most go on without it, but a few abort, and then the last thing in the log is an
exit without a reason. Every sysctl is a struct sysctl_oid in the data of the kernel, which needs no symbols to be found.

Exit status: 0 if the kernel has those of NEEDED, 1 if not, 2 wrong arguments.
"""
import argparse
from pathlib import Path
import struct
import sys

from hid_target import MH_FILESET, Refused, require
from prelink_check import COLLECTION, read, segments

# These end the program that asks if the kernel has no answer. libsystem_darwin aborts in os_lockdown_mode_enabled().
NEEDED = ("security.mac.lockdown_mode_state_public",)
# struct sysctl_oid of bsd/sys/sysctl.h: parent, next, number, kind, arg1, arg2, name, handler, format, description,
# version, references
OID = struct.Struct("<QQiIQi4xQQQQii")
NODE, TYPE, OID2, VERSION = 1, 0xf, 0x400000, 1
TARGET = (1 << 30) - 1   # of a pointer in a kernel collection, as an offset from its first segment


def sysctls(data):
    """The full names of the sysctls in a kernel collection"""
    rows = segments(read(data, 0, MH_FILESET, COLLECTION), COLLECTION)
    base = min(row.va for row in rows if row.size)

    def text(pointer):
        va = base + (pointer & TARGET)
        row = next((row for row in rows if row.va <= va < row.va + row.filesize), None)
        at = row.fileoff + va - row.va if row else len(data)
        name = data[at:at + 64].partition(b"\0")[0]
        return name.decode("ascii") if name and all(0x20 < byte < 0x7f for byte in name) else None

    found, view = [], memoryview(data)
    for row in rows:
        if "DATA" not in row.segment:
            continue
        for at in range(row.fileoff, row.fileoff + row.filesize - OID.size + 1, 8):
            if data[at + 72] != VERSION or data[at + 22] & OID2 >> 16 == 0:
                continue
            parent, _, _, kind, children, _, name, *_, version, _ = OID.unpack_from(view, at)
            if version == VERSION and 1 <= kind & TYPE <= 5 and (name := text(name)):
                found.append((name, parent & TARGET, children & TARGET if kind & TYPE == NODE else None))
    nodes = {children: (name, parent) for name, parent, children in found if children}

    def full(name, parent):
        names = [name]
        while parent in nodes and len(names) < 10:
            name, parent = nodes[parent]
            names.append(name)
        return ".".join(reversed(names))
    return {full(name, parent) for name, parent, _ in found}


def main():
    parser = argparse.ArgumentParser(description=__doc__.partition("\n")[0])
    parser.add_argument("cache", type=Path, metavar="KERNELCACHE")
    parser.add_argument("kernel", type=Path, metavar="KERNEL")
    found = parser.parse_args()
    try:
        theirs, ours = (sysctls(path.read_bytes()) for path in (found.cache, found.kernel))
        require(theirs and ours, "a kernel without any sysctl")
    except (OSError, Refused) as error:
        parser.error(str(error))
    missing = sorted(theirs - ours)
    print("\n".join(missing))
    print(f"sysctls: {len(theirs)} in the kernel of iOS, {len(ours)} in this one, {len(missing)} missing", file=sys.stderr)
    if lost := [name for name in NEEDED if name not in ours]:
        print(f"sysctls: programs abort without {', '.join(lost)}", file=sys.stderr)
    return bool(lost)


if __name__ == "__main__":
    sys.exit(main())
