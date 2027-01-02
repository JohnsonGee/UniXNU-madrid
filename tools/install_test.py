#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Run the Android side of the installation on a kernel of Android in QEMU, and read the result like iOS does (I1.6).

usage: install_test.py KERNEL --folder FOLDER [--files N] [--timeout SECONDS]

KERNEL is a bzImage for x86_64 of Android's common kernel with the options of tests/install_kernel.config. FOLDER must
be new. It gets the disks, which need about 1 GiB, and the logs. The program needs qemu-system-x86_64, a busybox without
shared libraries, mkfs.f2fs, dmsetup, cpio and clang.

The machine has two units of flash with partitions like those of a phone of 256 GB, and the data partition has F2FS on
dm-default-key. It starts three times with tests/install_guest.sh:

1. The program makes a file of 64 GiB and leaves a map and a pass. The phone is made unfit in many ways before, and each
   has to be refused. Then links/FileMap.c opens the disk here with both, and made-up data are written into it, past
   Android, as iOS would.
2. Android starts again, writes, deletes and cleans, and leaves a new pass. The pass of before has to be refused. The
   data have to be in the disk, and the files of Android have to be as they were.
3. An update is not committed yet, and the file is let loose, moved, deleted and replaced. Each has to be refused.

Exit status: 0 everything passed, 1 something did not, 2 wrong call.
"""
import argparse
import base64
import ctypes
import hashlib
import mmap
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys

from build import PACKAGE
from tree import ROOT

sys.path.append(str(ROOT / "tests"))
from storage_fixture import PAGE, Device, Disk, Extent, Table, load, unit as make_unit

MIB, GIB, BLOCK = 1 << 20, 1 << 30, 4096
EXTENTS = 524288
UNITS = {0: (254 * 10**9 // MIB * MIB, [("super", 13 * GIB), ("misc", MIB), ("metadata", 64 * MIB),
                                        ("userdata", None)]),
         4: (2 * 10**9 // MIB * MIB, [(f"{name}_{slot}", size) for name, size in (
             ("vbmeta", 65536), ("boot", 96 * MIB), ("recovery", 100 * MIB)) for slot in "ab"])}
BOOT = 'androidboot.slot_suffix = "_b"\nandroidboot.vbmeta.device_state = "unlocked"\n'
FAULTS = {0: "opened", 9: "changed", 12: "for another map"}


def make_root(folder):
    """The first file system of the machine, with the program in it"""
    root = folder / "root"
    for name in ("bin", "system/bin", "proc", "sys", "dev", "tmp", "data", "metadata"):
        (root / name).mkdir(parents=True)
    programs = {name: shutil.which(name) for name in ("busybox", "mkfs.f2fs", "dmsetup")}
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
    (root / "image").write_bytes(bytes(MIB))
    names = subprocess.run(["find", "."], cwd=root, capture_output=True, check=True).stdout
    archive = subprocess.run(["cpio", "-o", "-H", "newc", "--quiet"], cwd=root, input=names, capture_output=True,
                             check=True).stdout
    boot = BOOT.encode().ljust(-(-len(BOOT) // 4) * 4, b"\0")
    archive = archive.ljust(-(-len(archive) // 4) * 4, b"\0")
    (folder / "initrd").write_bytes(archive + boot + struct.pack("<II", len(boot), sum(boot)) + b"#BOOTCONFIG\n")


def start(options, folder, part):
    """Start the machine for one part, and return what it says and the files that it hands over."""
    command = ["qemu-system-x86_64", "-accel", "tcg,thread=multi", "-cpu", "max", "-smp", "2", "-m", "2048",
               "-nographic", "-no-reboot", "-kernel", options.kernel, "-initrd", folder / "initrd",
               "-append", f"console=ttyS0 quiet loglevel=4 panic=-1 bootconfig part={part} FILES={options.files}",
               "-device", "virtio-scsi-pci,id=flash"]
    for unit in UNITS:
        command += ["-drive", f"if=none,id=unit{unit},file={folder / f'unit{unit}'},format=raw,cache=unsafe,"
                    "discard=unmap,detect-zeroes=unmap", "-device", f"scsi-hd,drive=unit{unit},bus=flash.0,scsi-id=0,"
                    f"lun={unit},logical_block_size={BLOCK},physical_block_size={BLOCK}"]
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
    parts = re.findall(r"^begin (\S+)\n(.*?)^end \1$", text, re.M | re.S) if good else []
    return good, {name: base64.b64decode(data) for name, data in parts}


class Flash:
    """Both units, read by the code of the kernel"""

    def __init__(self, folder):
        self.code = load(folder, ["StorageDisk", "FileMap", "Sha256"], ["mdr_file_open"])
        self.code.mdr_file_open.argtypes = [
            ctypes.POINTER(Disk), ctypes.POINTER(Extent), ctypes.c_uint32, ctypes.c_void_p, ctypes.c_char_p,
            ctypes.POINTER(Table), ctypes.c_char_p, ctypes.c_size_t, ctypes.c_char_p, ctypes.c_size_t]
        self.media = {}
        for unit in UNITS:
            with (folder / f"unit{unit}").open("r+b") as file:
                self.media[unit] = mmap.mmap(file.fileno(), 0), BLOCK

    def open(self, files):
        device, self.disk, self.extents = Device(self.code, self.media), Disk(), (Extent * EXTENTS)()
        page, listing = ctypes.create_string_buffer(PAGE), Table()
        described, allowed = files["ios.map"], files["ios.pass"]
        return self.code.mdr_file_open(self.disk, self.extents, EXTENTS, device.queue, page, listing, described,
                                       len(described), allowed, len(allowed))

    def samples(self):
        """Blocks of the disk of iOS and their places on the unit: the ends of each piece, and one in every 16 MiB"""
        for extent in self.extents[:self.disk.count]:
            blocks = {0, extent.blocks - 1, *range(-extent.start % 4096, extent.blocks, 4096)}
            for block in blocks:
                yield extent.start + block, (extent.first + block) * BLOCK

    def content(self, block):
        return hashlib.sha256(struct.pack("<Q", block)).digest() * (BLOCK // 32)

    def write(self):
        media, count = self.media[self.disk.unit.number][0], 0
        for block, place in self.samples():
            media[place:place + BLOCK] = self.content(block)
            count += 1
        return count

    def wrong(self):
        media = self.media[self.disk.unit.number][0]
        return sum(media[place:place + BLOCK] != self.content(block) for block, place in self.samples())


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("kernel", type=Path)
    parser.add_argument("--folder", type=Path, required=True)
    parser.add_argument("--files", type=int, default=60, help="files of 2 MiB that Android writes in between")
    parser.add_argument("--timeout", type=int, default=900, help="seconds for each start")
    options = parser.parse_args()
    folder = options.folder.resolve()
    folder.mkdir(parents=True)
    make_root(folder)
    for unit, (size, parts) in UNITS.items():
        make_unit(size, parts).save(folder / f"unit{unit}")
    good, first = start(options, folder, "first")
    if not good:
        return 1
    flash = Flash(folder)
    fault = flash.open(first)
    print(f"iOS: {FAULTS.get(fault, fault)}, {flash.disk.blocks * BLOCK / GIB:g} GiB in {flash.disk.count} pieces")
    if fault or flash.disk.blocks * BLOCK != 64 * GIB:
        return 1
    print(f"iOS: wrote {flash.write()} blocks", flush=True)
    good, second = start(options, folder, "second")
    if not good:
        return 1
    faults = [flash.open({**second, "ios.pass": first["ios.pass"]}), flash.open(second)]
    print(f"iOS: old pass: {FAULTS.get(faults[0], faults[0])}, new pass: {FAULTS.get(faults[1], faults[1])}")
    if faults != [9, 0] or first["ios.map"] != second["ios.map"]:
        return 1
    if wrong := flash.wrong():
        print(f"iOS: {wrong} blocks are not as they were written")
        return 1
    print("iOS: every block is as it was written", flush=True)
    good, _ = start(options, folder, "third")
    return not good


if __name__ == "__main__":
    sys.exit(main())
