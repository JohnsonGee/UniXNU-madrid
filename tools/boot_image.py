#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Read a boot image back and refuse it if two of its statements disagree.

usage: boot_image.py IMAGE [--limit BYTES]

The boot loader of the phone reads the Android header. BootShim and UEFI, which UniXNU puts into the place of
the kernel, rely on the ARM64 header, the firmware volume and the device tree. This follows the same chain and
prints where each part is. It only reads the file and has no connection to a phone.

The format is described at source.android.com/docs/core/architecture/bootloader/boot-image-header.
"""
import argparse
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import struct
import sys
import zlib

from tree import Tree, board_tree, require
from unixnu.util import Error

# Size of the header by version
HEADERS = {0: 1632, 1: 1648, 2: 1660, 3: 1580, 4: 1584}
# Upper bound for the unpacked firmware, so that a damaged size cannot fill the memory
LARGEST = 1 << 28
# PHONE_IMAGE in package/uefi/MadridPkg/Include/PhoneBoot.h, behind the 64 bytes of the ARM64 header
RECORD, MAGIC, VERSION = struct.Struct("<8s2I2Q4I2Q2IQ"), b"MDRPHONE", 3


@dataclass(frozen=True)
class Part:
    offset: int
    data: bytes
    address: int | None


@dataclass(frozen=True)
class Image:
    version: int
    page: int
    os_version: str
    cmdline: str
    parts: dict


def text(field, name):
    """A string in a field of fixed size. What follows its end has to be empty."""
    value, end, rest = field.partition(b"\0")
    require(end, f"{name} has no end")
    require(not any(rest), f"{name} has bytes after its end")
    require(all(32 <= byte < 127 for byte in value), f"{name} is not plain text")
    return value.decode("ascii")


def release(value):
    """Android 16.0.0 with the patches of 2026-12 is one number."""
    if not value:
        return "none"
    number, patch = value >> 11, value & 0x7ff
    return f"{number >> 14}.{number >> 7 & 127}.{number & 127}, {2000 + (patch >> 4)}-{patch & 15:02}"


def no_overlap(rows):
    """Two parts at one address would overwrite each other while the boot loader copies them."""
    rows = sorted(rows)
    for (_, end, name), (start, _, other) in zip(rows, rows[1:]):
        require(end <= start, f"{name} and {other} overlap in memory")


def parse(data):
    """Split an image into its parts. Every byte has to belong to one of them or be empty."""
    require(data[:8] == b"ANDROID!", "not an Android boot image")
    require(len(data) >= 44, "the image ends inside its header")
    version, = struct.unpack_from("<I", data, 40)
    require(version in HEADERS, f"unknown header version {version}")
    header = HEADERS[version]
    require(len(data) >= header, "the image ends inside its header")
    if version >= 3:
        page = 4096
        kernel, ramdisk, system, stated = struct.unpack_from("<4I", data, 8)
        require(not any(data[24:40]), "the reserved fields of the header are in use")
        cmdline = text(data[44:1580], "the command line")
        rows = [("kernel", kernel, None), ("ramdisk", ramdisk, None)]
        if version == 4:
            rows.append(("signature", *struct.unpack_from("<I", data, 1580), None))
    else:
        (kernel, kernel_at, ramdisk, ramdisk_at, second, second_at, tags, page, _,
         system) = struct.unpack_from("<10I", data, 8)
        require(page in (2048, 4096, 8192, 16384), f"impossible page size {page}")
        text(data[48:64], "the product name")
        cmdline = text(data[64:576], "the command line") + text(data[608:1632], "the rest of the command line")
        rows = [("kernel", kernel, kernel_at), ("ramdisk", ramdisk, ramdisk_at), ("second", second, second_at)]
        stated = header
        if version >= 1:
            size, recovery_at, stated = struct.unpack_from("<IQI", data, 1632)
            rows.append(("recovery_dtbo", size, None))
        if version == 2:
            rows.append(("dtb", *struct.unpack_from("<IQ", data, 1648)))
    require(stated == header, f"the header says it has {stated} bytes, version {version} has {header}")
    require(kernel, "the image has no kernel")

    parts, cursor = {}, page
    require(not any(data[header:page]), "there are bytes between the header and the kernel")
    for name, size, address in rows:
        if not size:
            continue
        end = cursor + size
        require(end <= len(data), f"the image ends inside {name}")
        parts[name] = Part(cursor, data[cursor:end], address)
        cursor = -(-end // page) * page
        require(not any(data[end:cursor]), f"{name} is longer than its size")
    require(cursor == len(data), f"the parts need {cursor} bytes, the image has {len(data)}")

    if version < 3:
        if version >= 1:
            place = parts["recovery_dtbo"].offset if "recovery_dtbo" in parts else 0
            require(recovery_at == place, "recovery_dtbo is not where the header says")
        check = hashlib.sha1()
        for name, size, _ in rows:
            check.update(parts[name].data if size else b"")
            check.update(struct.pack("<I", size))
        require(data[576:608] == check.digest().ljust(32, b"\0"), "the checksum of the parts is wrong")
        no_overlap([(address, address + size, name) for name, size, address in rows if size and address is not None]
                   + [(tags, tags + page, "tags")])
    keys = [word.partition("=")[0] for word in cmdline.split()]
    for key in keys:
        require(keys.count(key) == 1, f"the command line has {key} more than once")
    return Image(version, page, release(system), cmdline, parts)


def shim_header(data):
    """Load address and size that BootShim states in its ARM64 header."""
    require(len(data) >= 64 and data[56:60] == b"ARM\x64", "the kernel does not start with an ARM64 header")
    load, size = struct.unpack_from("<QQ", data, 8)
    require(64 <= size <= LARGEST, f"impossible size {size:#x} in the ARM64 header")
    require(load and load % 4096 == 0, f"impossible load address {load:#x} in the ARM64 header")
    return load, size


def unpack(kernel):
    """Return the load address, BootShim with the firmware, and what follows them."""
    if kernel[:2] != b"\x1f\x8b":
        load, size = shim_header(kernel)
        require(size <= len(kernel), "the firmware is shorter than its ARM64 header says")
        return load, kernel[:size], kernel[size:]
    stream = zlib.decompressobj(16 + zlib.MAX_WBITS)
    try:
        head = stream.decompress(kernel, 64)
        load, size = shim_header(head)
        # One byte more than stated is enough to notice a longer stream.
        firmware = head + stream.decompress(stream.unconsumed_tail, size - len(head) + 1)
    except zlib.error as error:
        raise ValueError(f"the compressed kernel is damaged: {error}") from None
    require(len(firmware) <= size, "the firmware is longer than its ARM64 header says")
    require(stream.eof, "the compressed kernel is cut off")
    require(len(firmware) == size, "the firmware is shorter than its ARM64 header says")
    return load, firmware, stream.unused_data


def record(firmware):
    """What tools/phone_image.py tells the firmware for the phone, or None for another firmware."""
    if len(firmware) < 64 + RECORD.size:
        return None
    magic, version, *rest, zero, handed = RECORD.unpack_from(firmware, 64)
    names = ("firmware", "payload_offset", "payload_bytes", "crc32", "width", "height", "stride", "dram_base",
             "dram_bytes", "seconds")
    return {**dict(zip(names, rest)), "record": handed} if (magic, version, zero) == (MAGIC, VERSION, 0) else None


def firmware_volume(firmware):
    """Offset and size of the UEFI volume that BootShim jumps to."""
    start = firmware.find(b"_FVH", 64 + 40, 1 << 16) - 40
    require(0 < start <= len(firmware) - 72, "there is no UEFI volume behind BootShim")
    size, _, _, header, _ = struct.unpack_from("<Q4sIHH", firmware, start + 32)
    require(72 <= header <= size <= len(firmware) - start and header % 2 == 0, "the UEFI volume has a wrong size")
    words = struct.unpack_from(f"<{header // 2}H", firmware, start)
    require(sum(words) % 65536 == 0, "the header of the UEFI volume is damaged")
    return start, size


def models(blob):
    """The names of the board that a device tree is for."""
    require(len(blob) >= 8 and blob[:4] == b"\xd0\x0d\xfe\xed", "the image has no device tree, so its phone is unknown")
    stated, = struct.unpack_from(">I", blob, 4)
    require(stated == len(blob), f"the device tree says it has {stated} bytes, there are {len(blob)}")
    try:
        return Tree(blob)["/"].strings("compatible")
    except (Error, ValueError, struct.error, RecursionError) as error:
        raise ValueError(f"the device tree is damaged: {error}") from None


def check(data, board, limit=None):
    """Return what the image contains, or raise ValueError with the first contradiction."""
    require(limit is None or len(data) <= limit, f"the image has {len(data)} bytes, the partition has {limit}")
    image = parse(data)
    load, firmware, tree = unpack(image.parts["kernel"].data)
    start, size = firmware_volume(firmware)
    if "dtb" in image.parts:
        require(not tree, "the image has two device trees")
        tree = image.parts["dtb"].data
    names = models(tree)
    require(board in names, f"the image is for {', '.join(names) or 'an unnamed board'}, not for {board}")
    found = record(firmware)
    return {
        "header_version": image.version, "page": image.page, "bytes": len(data), "limit": limit,
        "sha256": hashlib.sha256(data).hexdigest(), "android": image.os_version, "cmdline": image.cmdline,
        "parts": {name: {"offset": part.offset, "bytes": len(part.data), "address": part.address,
                         "sha256": hashlib.sha256(part.data).hexdigest()} for name, part in image.parts.items()},
        "firmware": {"load": load, "bytes": len(firmware), "volume": start, "volume_bytes": size},
        "device_tree": {"bytes": len(tree), "compatible": names},
        "probe": found is not None and found["payload_bytes"] == 0,     # an image without a kernel
    }


def board_name():
    return board_tree()["/"].strings("compatible")[0]


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("image", type=Path)
    parser.add_argument("--limit", type=lambda value: int(value, 0), help="size of the boot partition in bytes")
    options = parser.parse_args()
    try:
        print(json.dumps(check(options.image.read_bytes(), board_name(), options.limit), indent=2))
    except (OSError, ValueError) as error:
        sys.exit(f"{options.image}: {error}")


if __name__ == "__main__":
    main()
