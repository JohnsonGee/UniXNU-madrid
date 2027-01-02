# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Boot images for the tests, put together from the public description of the format.

BootShim, the firmware and the device tree are made up. They have the fields that the next stage reads and no code.
"""
import gzip
from hashlib import sha1
import struct

# PHONE_IMAGE in package/uefi/MadridPkg/Include/PhoneBoot.h
RECORD = struct.Struct("<8s2I2Q4I2Q2IQ")
BOARD = "xiaomi,madrid"
LOAD = 0xa7100000
SYSTEM = (16 << 14) << 11 | (2026 - 2000) << 4 | 12
RAMDISK = b"\x07\x07\x01" * 2000


def volume(size=0x3000):
    """A UEFI volume with one block map entry and a correct checksum."""
    head = bytearray(struct.pack("<16s16sQ4sIHHHBBIIII", b"", b"\x8c" * 16, size, b"_FVH", 0x4feff, 72, 0, 0, 0, 2,
                                 size // 0x1000, 0x1000, 0, 0))
    struct.pack_into("<H", head, 50, -sum(struct.unpack("<36H", head)) % 65536)
    return bytes(head) + b"\xff" * (size - 72)


def shim(firmware, load=LOAD, size=None, record=b""):
    """BootShim is the ARM64 header and a few instructions. Its size includes the firmware."""
    code = record + b"\x1f\x20\x03\xd5" * (48 - len(record) // 4)
    total = 64 + len(code) + len(firmware) if size is None else size
    return struct.pack("<IIQQQQQQ4sI", 0x14000010, 0, load, total, 10, 0, 0, 0, b"ARM\x64", 0) + code + firmware


def tree(*names, extra=()):
    """A device tree whose root has the given compatible names, and more properties if a test needs them."""
    strings, body = b"", struct.pack(">I4x", 1)
    for key, value in (("compatible", b"".join(name.encode() + b"\0" for name in names)), *extra):
        body += struct.pack(">III", 3, len(value), len(strings)) + value + bytes(-len(value) % 4)
        strings += key.encode() + b"\0"
    body += struct.pack(">II", 2, 9)
    start = 40 + 16
    return struct.pack(">10I16x", 0xd00dfeed, start + len(body) + len(strings), start, start + len(body), 40, 17, 16, 0,
                       len(strings), len(body)) + body + strings


def kernel(firmware=None, device_tree=None, compress=True):
    firmware = shim(volume()) if firmware is None else firmware
    device_tree = tree(BOARD, "qcom,sm8975") if device_tree is None else device_tree
    return (gzip.compress(firmware, mtime=0) if compress else firmware) + device_tree


def image(version=4, code=None, ramdisk=RAMDISK, cmdline="log=1 debug=0x14e", page=4096, second=b"", recovery=b"",
          dtb=None, signature=b"", base=0x10000000):
    """The image as mkbootimg writes it. Only version 2 has a device tree of its own."""
    code = (kernel(device_tree=b"") if version == 2 else kernel()) if code is None else code
    dtb = tree(BOARD) if dtb is None and version == 2 else dtb or b""
    line = cmdline.encode()

    def pad(data):
        return data + bytes(-len(data) % page)

    if version >= 3:
        head = struct.pack("<8s4I16xI1536s", b"ANDROID!", len(code), len(ramdisk), SYSTEM,
                           1584 if version == 4 else 1580, version, line)
        if version == 4:
            head += struct.pack("<I", len(signature))
        return b"".join(map(pad, (head, code, ramdisk, signature)))

    parts = [code, ramdisk, second, *([recovery] if version >= 1 else []), *([dtb] if version == 2 else [])]
    digest = sha1(b"".join(part + struct.pack("<I", len(part)) for part in parts)).digest()

    def place(part, offset):
        return base + offset if part else 0

    head = struct.pack("<8s10I16s512s32s1024s", b"ANDROID!", len(code), base + 0x8000, len(ramdisk),
                       place(ramdisk, 0x1000000), len(second), place(second, 0xf00000), base + 0x100, page, version, SYSTEM,
                       b"madrid", line[:511], digest, line[511:])
    if version >= 1:
        before = sum(len(pad(part)) for part in (code, ramdisk, second))
        head += struct.pack("<IQI", len(recovery), page + before if recovery else 0, 1660 if version == 2 else 1648)
    if version == 2:
        head += struct.pack("<IQ", len(dtb), base + 0x1f00000)
    return b"".join(map(pad, (head, *parts)))
