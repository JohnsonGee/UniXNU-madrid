#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Run the Android side of the installation on a kernel of Android in QEMU, and read the result like iOS does.

usage: install_test.py KERNEL --folder FOLDER [--files N] [--timeout SECONDS]

KERNEL is a bzImage for x86_64 of Android's common kernel with the options of tests/install_kernel.config. FOLDER must
be new. It gets the disks, which need about 1 GiB, and the logs. The program needs qemu-system-x86_64, a busybox without
shared libraries, mkfs.f2fs, dmsetup, cpio and clang.

The machine has two units of flash with partitions like those of a phone of 256 GB, and the data partition has F2FS on
dm-default-key. It starts three times with tests/install_guest.sh:

1. The program makes a file of 64 GiB, writes a disk of tools/install_disk.py into it and hands an image and the places
   of the file over. The phone is made unfit in many ways before, and each has to be refused. Then links/FileMap.c opens
   the disk here as iOS would. Its contents have to be right, and made-up data are written into it, past Android.
2. Android starts again, writes, deletes and cleans, and hands over once more. The pass of before has to be refused. The
   data have to be in the disk, and the files of Android have to be as they were.
3. An update is not committed yet, and the file is let loose, moved, deleted and replaced. Each has to be noticed. At
   the end everything is removed, and no other partition has changed.

A file stands in for install/module, which tools/entry_test.py tests. tools/install_power.py cuts the power in between.

Exit status: 0 everything passed, 1 something did not, 2 wrong call.
"""
import argparse
import base64
import bisect
import ctypes
import gzip
import hashlib
import mmap
from pathlib import Path
import random
import re
import shutil
import struct
import subprocess
import sys
from types import SimpleNamespace

import apfs
from build import PACKAGE
from data_test import made_up
import install_disk
from phone_image import HANDED, entry_header
from tree import ROOT

sys.path.append(str(ROOT / "tests"))
from storage_fixture import PAGE, Device, Disk, Extent, Table, Write, load, unit as make_unit

MIB, GIB, BLOCK = 1 << 20, 1 << 30, 4096
EXTENTS, SIZE = 524288, 64 * GIB
UNITS = {0: (254 * 10**9 // MIB * MIB, [("super", 13 * GIB), ("misc", MIB), ("metadata", 64 * MIB),
                                        ("userdata", None)]),
         4: (2 * 10**9 // MIB * MIB, [(f"{name}_{slot}", size) for name, size in (
             ("vbmeta", 65536), ("boot", 96 * MIB), ("vendor_boot", 100 * MIB)) for slot in "ab"])}
BOOT = 'androidboot.slot_suffix = "_b"\nandroidboot.vbmeta.device_state = "unlocked"\n'
FAULTS = {0: "opened", 9: "changed", 11: "no pass", 12: "for another map"}


def places(parts):
    """Where the partitions of a unit are that have a size, in bytes"""
    out, at = {}, 2 * BLOCK + PAGE
    for name, size in parts:
        if size is None:
            break
        out[name] = at, size
        at += size
    return out


def make_root(folder, contents, image=3 * MIB):
    """The first file system of the machine, with the program, the disk of iOS and an image of this size in it"""
    root = folder / "root"
    for name in ("bin", "system/bin", "proc", "sys", "dev", "tmp", "data", "metadata"):
        (root / name).mkdir(parents=True)
    programs = {name: shutil.which(name) for name in ("busybox", "mkfs.f2fs", "fsck.f2fs", "dmsetup")}
    if missing := [name for name, path in programs.items() if not path]:
        raise SystemExit(f"not in PATH: {', '.join(missing)}")
    for name, path in programs.items():
        shutil.copy(path, root / "bin" / name)
        listed = subprocess.run(["ldd", path], capture_output=True, text=True).stdout
        for library in re.findall(r"(/\S+) \(0x", listed):
            target = root / library[1:]
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(library, target)
    (root / "bin/sh").symlink_to("busybox")
    sources = [*(PACKAGE / "install").glob("*.c"), *(PACKAGE / f"links/{name}.c" for name in (
        "FileMap", "Sha256", "PartitionTable", "StorageDisk"))]
    for name, files in (("mdr-install", sources), ("guest", [ROOT / "tests/install_guest.c"])):
        subprocess.run(["clang", "-std=gnu11", "-O2", "-static", f"-I{PACKAGE}", *files, "-o", root / "bin" / name],
                       check=True)
    # Two programs of Android. The answer of the second one has the form of Parcel::print of libbinder.
    answers = {1: "active", 2: "current", 4: "merge", 7: "successful"}
    choices = " ".join(f"{call}) value={name};;" for call, name in answers.items())
    scripts = {
        "init": (ROOT / "tests/install_guest.sh").read_text("utf8"),
        "system/bin/getprop": "#!/bin/sh\ncat /tmp/phone/$1\n",
        "system/bin/service": f"""#!/bin/sh
[ "$1 $2" = "call android.hardware.boot.IBootControl/default" ] || exit 1
case $3 in {choices} *) exit 1;; esac
printf "Result: Parcel(\\t00000000 %08x   '........')\\n" $(cat /tmp/phone/$value)
"""}
    for name, text in scripts.items():
        (root / name).write_text(text, "utf8")
        (root / name).chmod(0o755)
    # The places do not matter here.
    rows = [(0xc7880000, image), (0xd7600000, 2 * MIB), (0xd6900000, HANDED)]
    (root / "image").write_bytes(entry_header(rows[0][0], rows, rows[1][0], rows[2][0]) +
                                 random.Random(1).randbytes(image))
    shutil.copy(contents, root / "contents")
    names = subprocess.run(["find", "."], cwd=root, capture_output=True, check=True).stdout
    archive = subprocess.run(["cpio", "-o", "-H", "newc", "--quiet"], cwd=root, input=names, capture_output=True,
                             check=True).stdout
    boot = BOOT.encode().ljust(-(-len(BOOT) // 4) * 4, b"\0")
    archive = archive.ljust(-(-len(archive) // 4) * 4, b"\0")
    (folder / "initrd").write_bytes(archive + boot + struct.pack("<II", len(boot), sum(boot)) + b"#BOOTCONFIG\n")


def machine(kernel, folder, words, drives, more=""):
    """The command of QEMU. drives has the options for the contents of each unit, which are called unit and its number,
    and more those for all units."""
    command = ["qemu-system-x86_64", "-accel", "tcg,thread=multi", "-cpu", "max", "-smp", "2", "-m", "2048",
               "-display", "none", "-monitor", "none", "-serial", "stdio", "-no-reboot", "-kernel", kernel,
               "-initrd", folder / "initrd", "-append",
               f"console=ttyS0 quiet loglevel=4 panic=-1 bootconfig part={words}",
               "-device", "virtio-scsi-pci,id=flash"]
    for unit, drive in drives.items():
        command += [*drive, "-device", f"scsi-hd,drive=unit{unit},bus=flash.0,scsi-id=0,lun={unit},"
                    f"logical_block_size={BLOCK},physical_block_size={BLOCK}{more}"]
    return command


def start(options, folder, part):
    """Start the machine for one part. Returns whether all went well, and the record that was handed over at the end."""
    command = machine(options.kernel, folder, f"{part} FILES={options.files}", {
        unit: ["-drive", f"if=none,id=unit{unit},file={folder / f'unit{unit}'},format=raw,cache=unsafe,discard=unmap,"
               "detect-zeroes=unmap"] for unit in UNITS})
    with (folder / f"{part}.log").open("wb") as log:
        try:
            subprocess.run(command, stdin=subprocess.DEVNULL, stdout=log, stderr=log, timeout=options.timeout)
        except subprocess.TimeoutExpired:
            pass
    text = (folder / f"{part}.log").read_text("utf8", "replace").replace("\r", "")
    lines = [line for line in text.splitlines() if re.match(r"pass: |FAIL: |done: ", line)]
    good = not any(line.startswith("FAIL") for line in lines) and f"done: {part}" in lines
    print("\n".join(lines) if good else text[-6000:], flush=True)
    print(f"{part}: {sum(line.startswith('pass') for line in lines)} passed" if good else f"{part}: FAILED", flush=True)
    return good, handed(text)


def handed(text):
    """The record that the machine printed"""
    found = re.findall(r"^record: (\S+)$", text, re.M)
    return gzip.decompress(base64.b64decode(found[-1])) if found else b""


def make_contents(folder, system):
    """A disk of iOS without files of Apple"""
    found = SimpleNamespace(folder=system, made_up=True)
    system.mkdir()
    made_up(found)
    install_disk.write(folder / "contents", SIZE, found.disk)
    return folder / "contents"


Source = ctypes.CFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_uint32)


class Writable(Device):
    """A device that puts what it gets onto the media at once"""

    def restart(self):
        super().restart()
        self._write_call = Write(self._write)
        self.code.test_storage_writes(self._write_call)

    def _write(self, unit, first, blocks, data, durable):
        media, size = self.units[unit]
        media[first * size:(first + blocks) * size] = ctypes.string_at(data, blocks * size)
        return True


class Flash:
    """Both units, used by the code of the kernel"""

    def __init__(self, folder, media):
        self.code = code = load(folder, ["StorageDisk", "FileMap", "Sha256"],
                                ["mdr_record_open", "mdr_disk_unlock", "mdr_disk_write"])
        code.mdr_disk_unlock.argtypes, code.mdr_disk_unlock.restype = [ctypes.POINTER(Disk)], ctypes.c_bool
        code.mdr_disk_write.argtypes = [
            ctypes.POINTER(Disk), ctypes.c_uint64, ctypes.c_uint64, ctypes.c_bool, ctypes.c_char_p, Source,
            ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint64)]
        code.mdr_record_open.argtypes = [
            ctypes.POINTER(Disk), ctypes.POINTER(Extent), ctypes.c_uint32, ctypes.c_void_p, ctypes.c_char_p,
            ctypes.POINTER(Table), ctypes.c_char_p, ctypes.c_size_t]
        self.media = media

    def open(self, record):
        """Open the disk with what Android handed over. Returns the fault."""
        self.device, self.disk, self.extents = Writable(self.code, self.media), Disk(), (Extent * EXTENTS)()
        self.page = ctypes.create_string_buffer(PAGE)
        return self.code.mdr_record_open(self.disk, self.extents, EXTENTS, self.device.queue, self.page, Table(), record,
                                         len(record))

    def place(self, block):
        """Where a block of the disk of iOS is on its unit, in bytes"""
        extent = self.extents[bisect.bisect_right(self.starts, block) - 1]
        return (extent.first + block - extent.start) * BLOCK

    def read(self, block):
        media, at = self.media[self.disk.unit.number][0], self.place(block)
        return bytes(media[at:at + BLOCK])

    def write(self, block, data):
        """Write with the code of the kernel. read finds the place by itself."""
        def source(_, offset, out, count):
            ctypes.memmove(out, data[offset:offset + count], count)
            return True
        self.code.mdr_disk_unlock(self.disk)
        if self.code.mdr_disk_write(self.disk, block, len(data) // BLOCK, False, self.page, Source(source), None,
                                    ctypes.c_uint64()):
            raise OSError(f"block {block} was not written")

    @property
    def starts(self):
        if not hasattr(self.disk, "starts"):
            self.disk.starts = [extent.start for extent in self.extents[:self.disk.count]]
        return self.disk.starts


class View:
    """The disk of iOS as a file"""

    def __init__(self, flash):
        self.flash, self.at = flash, 0

    def seek(self, at):
        self.at = at

    def read(self, size):
        out = bytearray()
        while len(out) < size:
            block, start = divmod(self.at + len(out), BLOCK)
            out += self.flash.read(block)[start:start + size - len(out)]
        self.at += size
        return bytes(out)


def samples(flash, rows):
    """Free blocks of the data volume: the ends of each piece of the file, and one in every 16 MiB"""
    first = rows[-1].first + rows[-1].blocks // 2
    for extent in flash.extents[:flash.disk.count]:
        for block in {0, extent.blocks - 1, *range(-extent.start % 4096, extent.blocks, 4096)}:
            if first <= extent.start + block < rows[-1].first + rows[-1].blocks - 1:
                yield extent.start + block


def content(block):
    return hashlib.sha256(struct.pack("<Q", block)).digest() * (BLOCK // 32)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("kernel", type=Path)
    parser.add_argument("--folder", type=Path, required=True)
    parser.add_argument("--files", type=int, default=60, help="files of 2 MiB that Android writes in between")
    parser.add_argument("--timeout", type=int, default=900, help="seconds for each start")
    options = parser.parse_args()
    folder = options.folder.resolve()
    folder.mkdir(parents=True)
    make_root(folder, make_contents(folder, folder / "system"))
    media = {}
    for unit, (size, parts) in UNITS.items():
        make_unit(size, parts).save(folder / f"unit{unit}")
        with (folder / f"unit{unit}").open("r+b") as file:
            media[unit] = mmap.mmap(file.fileno(), 0), BLOCK
    others = places(UNITS[4][1])
    for name, (at, size) in others.items():
        media[4][0][at:at + size] = random.Random(name).randbytes(size)
    before = {name: media[4][0][at:at + size] for name, (at, size) in others.items()}
    flash = Flash(folder, media)
    good, record = start(options, folder, "first")
    if not good or len(record) != HANDED:
        return 1
    fault = flash.open(record)
    print(f"iOS: {FAULTS.get(fault, fault)}, {flash.disk.blocks * BLOCK / GIB:g} GiB in {flash.disk.count} pieces")
    if fault or flash.disk.blocks * BLOCK != SIZE:
        return 1
    rows = install_disk.partitions(View(flash))
    names = apfs.Volume(View(flash), rows[-1].first * BLOCK).list(2)
    print(f"iOS: partitions {', '.join(row.name for row in rows)}, files in the data volume: {', '.join(names)}")
    copies = [flash.read(at)[:8] for at in (1, flash.disk.blocks - 1)]
    if rows[-1].name != "ios_data" or not names or copies != [b"EFI PART"] * 2:
        return 1
    blocks = list(samples(flash, rows))
    for block in blocks:
        flash.write(block, content(block))
    print(f"iOS: wrote {len(blocks)} blocks", flush=True)
    good, new = start(options, folder, "second")
    if not good:
        return 1
    faults = [flash.open(record), flash.open(new)]
    print(f"iOS: old pass: {FAULTS.get(faults[0], faults[0])}, new pass: {FAULTS.get(faults[1], faults[1])}")
    if faults != [9, 0]:
        return 1
    if wrong := sum(flash.read(block) != content(block) for block in blocks):
        print(f"iOS: {wrong} blocks are not as they were written")
        return 1
    print("iOS: every block is as it was written", flush=True)
    if not start(options, folder, "third")[0]:
        return 1
    changed = [name for name, (at, size) in others.items() if media[4][0][at:at + size] != before[name]]
    print(f"partitions that changed: {', '.join(changed) or 'none'}")
    return bool(changed)


if __name__ == "__main__":
    sys.exit(main())
