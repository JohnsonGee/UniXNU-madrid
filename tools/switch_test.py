#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Start XNU from a file of Android on a made-up phone, with and without the permission of Android (I1.8).

usage: switch_test.py KERNEL --report REPORT --folder FOLDER [--firmware MADRID_PHONE.fd] [--mebibytes N] [--rounds N]
                      [--seed N] [--seconds N] [--only CASE]...

KERNEL and REPORT are those of kernel_boot.py, and FOLDER a new one for the disks and the logs. The machine is that of
tests/phone_board.py, so the firmware, the record of Android and the device tree are where the phone has them, and a
restart is a call of the firmware. Its storage has two units: one with both partitions vbmeta, and one with userdata.
The disk of iOS of tools/install_disk.py is in userdata, cut into many pieces in any order. The system volumes come from
tools/apfs.py and have nothing of Apple, so there is no launchd. QEMU writes down every request that writes.

good      XNU mounts both system volumes and the data volume and runs package/links/DataTest.h on that. Every write
          must be to a block of the data volume in the file, and our own reader has to find the files afterwards.
none      The boot program started the image, and the record of an earlier start is still in memory.
stale     Android wrote to its own file system after it gave the permission.
damaged   One bit of the map is wrong.
other     The permission is for another map.
table     The blocks are right, but there is no disk of iOS in them.

All but the first have to end in a restart, and nothing may be written. Needs QEMU 10 (tools/boot_tools.py), mtools, dtc.

Exit status: 0 everything passed, 1 something did not.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import random
import re
import shutil
import struct
import subprocess
import sys
import time
import tomllib
from types import SimpleNamespace

import boot_layout
from boot_log import clean
import data_test
import data_volume
import install_disk
import kernel_boot
from qemu import Stopped, complete, storage
from system_disk import BLOCK, MIB
from tree import ROOT, require
from unixnu.util import Error

sys.path.append(str(ROOT / "tests"))
import phone_board as phone
import phone_image
import storage_fixture as fixture

MEMORY = f"<0 {kernel_boot.MEMORY[0]:#x} 0 {kernel_boot.MEMORY[1]:#x}>, <0 0xc0000000 0 0x40000000>"
SECTION = 2 * MIB // BLOCK                  # F2FS gives out space in these
UNITS = 32                                  # that a UFS device can have
WITNESS = 32 * MIB                          # MDR_FILE_WITNESS
VBMETA = 64 * 1024
DONE = r"MdrDataTest: (?:finished|FAILED), error \d+$"
REFUSED = "MdrRecord: {}, fault {}. Going back to Android"
NOT_ALLOWED = "the record of Android does not allow its file"


class Storage:
    """The units of the phone, and where the blocks of the file are"""

    def __init__(self, folder, system, size, seed):
        self.chance, self.size = random.Random(seed), size
        contents = folder / "contents"
        self.rows, _, _ = install_disk.write(contents, size, system)
        self.system, self.data = folder / "vbmeta.img", folder / "userdata.img"
        parts = [("vbmeta_a", VBMETA), ("vbmeta_b", VBMETA)]
        unit = fixture.unit(4 * MIB, parts)
        self.vbmeta = [self.chance.randbytes(VBMETA) for _ in parts]
        for number, data in enumerate(self.vbmeta):
            at = (2 + fixture.PAGE // BLOCK) * BLOCK + number * VBMETA
            unit[at:at + VBMETA] = data
        unit.save(self.system)
        # A mark for the test in the kernel, and userdata with room for more than the file
        sections = size // BLOCK // SECTION
        self.unit = fixture.unit((sections * 3 // 2 + 40) * 2 * MIB, [("super", 3 * MIB), ("mdr_marks", MIB),
                                                                     ("userdata", None)])
        self.first = (2 + fixture.PAGE // BLOCK) + 4 * MIB // BLOCK
        self.blocks = len(self.unit) // BLOCK - fixture.PAGE // BLOCK - 1 - self.first
        self.marks = self.first - MIB // BLOCK
        self.head = self.chance.randbytes(WITNESS)
        self.unit[self.first * BLOCK:self.first * BLOCK + WITNESS] = self.head
        self.unit.save(self.data)
        self.pieces = self.scatter(sections)
        self.fill(contents)
        contents.unlink()

    def scatter(self, sections):
        """Every section at another place, and some in smaller pieces. The first ones split the partition table."""
        places = self.chance.sample(range(WITNESS // BLOCK // SECTION, self.blocks // SECTION), sections)
        pieces = []
        for number, place in enumerate(places):
            cuts = [1, 2, 3, 4, 5, 6, 9, 130] if not number else [] if self.chance.random() < 0.7 else sorted(
                self.chance.sample(range(1, SECTION), self.chance.randrange(1, 6)))
            ends = [0, *cuts, SECTION]
            rows = [(number * SECTION + start, end - start) for start, end in zip(ends, ends[1:])]
            # The pieces of a section change places, so neighbors of the file are none on the medium.
            at = place * SECTION
            for start, count in self.chance.sample(rows, len(rows)):
                pieces.append((start, at, count))
                at += count
        return sorted(pieces)

    def place(self, block):
        """The block of the unit that has this block of the file"""
        low, high = 0, len(self.pieces)
        while high - low > 1:
            middle = (low + high) // 2
            low, high = (middle, high) if self.pieces[middle][0] <= block else (low, middle)
        start, at, _ = self.pieces[low]
        return self.first + at + block - start

    def fill(self, contents):
        """Put the runs of tools/install_disk.py where the file has them."""
        with open(contents, "rb") as source, open(self.data, "r+b") as out:
            head = source.read(56)
            count, = struct.unpack_from("<I", head, 52)
            runs = [struct.unpack("<QII32x", source.read(48)) for _ in range(count)]
            source.seek(-(-source.tell() // BLOCK) * BLOCK)
            for first, blocks, zeros in runs:
                for block in range(first, first + blocks if not zeros else first):
                    out.seek(self.place(block) * BLOCK)
                    out.write(source.read(BLOCK))

    def record(self, **fields):
        """What Android hands over: the permission of now and the map"""
        unit = fixture.Unit(1, len(self.unit) // BLOCK, BLOCK, 1)
        found = SimpleNamespace(disk=self.unit[BLOCK + 56:BLOCK + 72], unit=unit)
        entry = self.unit[2 * BLOCK + 2 * 128:2 * BLOCK + 3 * 128]
        place = SimpleNamespace(id=bytes(entry[16:32]), first=self.first, blocks=self.blocks)
        data = fixture.file_map(found, place, self.pieces, self.size // BLOCK, **fields)
        seen = fixture.witness(self.head, *self.vbmeta)
        return fixture.file_pass(data, seen).ljust(4096, b"\0") + data


class File:
    """The disk in the file, as it is on the medium. tools/apfs.py reads from it."""

    def __init__(self, medium, where):
        self.medium, self.where, self.at = medium, where, 0

    def seek(self, at):
        self.at = at

    def read(self, size):
        out = bytearray()
        while size:
            block, start = divmod(self.at, BLOCK)
            part = min(size, BLOCK - start)
            self.medium.seek(self.where.place(block) * BLOCK + start)
            out += self.medium.read(part)
            self.at, size = self.at + part, size - part
        return bytes(out)

    def mark(self, _):
        self.medium.seek(self.where.marks * BLOCK)
        magic, number = struct.unpack("<II", self.medium.read(8))
        return number if magic == data_test.MARK else None


def copy(source, target):
    """A copy that leaves out what is zero, as most of the disk is"""
    with open(source, "rb") as data, open(target, "xb") as out:
        while part := data.read(MIB):
            if part.count(0) < len(part):
                out.seek(data.tell() - len(part))
                out.write(part)
        out.truncate(data.tell())


class Board(phone.Phone):
    """The made-up phone with this storage. The kernel has a serial port, and the firmware only its log in memory. QEMU
    is the secure firmware here, because the one of tests/phone_board/monitor.S would be in the memory of XNU."""

    def __init__(self, image, cpu, disks, log, **record):
        super().__init__(image, phone.compile_tree(phone.source(memory=MEMORY)), cpu=cpu, level=2, **record)
        self.base += storage(*disks, log)
        # QEMU answers a question for a missing unit with an error and not like a real device, so there is none missing.
        for number in range(2, UNITS):
            self.base += ["-drive", f"if=none,id=empty{number},driver=null-co,size=1M,read-zeroes=on",
                          "-device", f"ufs-lu,bus=ufs,drive=empty{number},lun={number}"]

    def text(self):
        data = self.serial.read_bytes() if self.serial.exists() else b""
        return clean(data if self.reason or self.process.poll() is not None else complete(data))


def image(found, folder):
    """What the boot program or Android would start, and the processor for it"""
    source = folder / "virt.dts"
    text = kernel_boot.VIRT.read_text("utf8")
    require(text.count('method = "hvc"') == 1, "the tree of the virtual board has another psci")
    source.write_text(text.replace('method = "hvc"', 'method = "smc"'), "utf8")    # as on the phone
    roots = {name: bytes.fromhex(value) for name, value in json.loads(found.roots.read_text("utf8")).items()}
    nodes = boot_layout.read_adt(kernel_boot.adt(source, volume=found.root, trees=roots))
    tree = kernel_boot.encode(boot_layout.with_record(nodes, phone.RECORD, phone.RECORD_BYTES))
    kernel = found.kernel.read_bytes()
    kernel_boot.check_kernel(kernel, json.loads(found.report.read_text("utf8")), tree)
    args = f"{kernel_boot.ARGUMENTS} {data_test.HOOK} mdr-data-rounds={found.rounds}"
    disk = kernel_boot.payload(folder, kernel, tree, args).read_bytes()
    facts = tomllib.loads(phone_image.FACTS.read_text("utf8"))
    base, size = kernel_boot.MEMORY
    return (phone_image.join(found.firmware.read_bytes(), disk, facts["screen"], {"base": base, "size": size}, 0,
                             phone.RECORD), kernel_boot.cpu(tree))


def cases(where):
    """What Android hands over, how the image starts, what is different on the medium, and the line of XNU"""
    good = where.record()
    flipped = bytearray(good)
    flipped[4096 + 200] ^= 1
    other = where.record(flags=1)[:4096] + good[4096:]
    changed = where.first * BLOCK + 20 * MIB + 5, bytes([where.head[20 * MIB + 5] ^ 1])
    header = where.place(1) * BLOCK, b"another"
    return {"good": (good, None, None, None), "none": (good, 0, None, (NOT_ALLOWED, 11)),
            "stale": (good, None, changed, (NOT_ALLOWED, 9)), "damaged": (bytes(flipped), None, None, (NOT_ALLOWED, 2)),
            "other": (other, None, None, (NOT_ALLOWED, 12)),
            "table": (good, None, header, ("the file of Android has no partition table", 3))}


def start(found, where, ready, name, case):
    """Start the machine once. Returns what it said and what was written."""
    record, handed, change, _ = case
    disk, log = found.folder / f"{name}.img", found.folder / f"{name}.writes"
    copy(where.data, disk)
    if change:
        with open(disk, "r+b") as out:
            out.seek(change[0])
            out.write(change[1])
    log.touch(exist_ok=False)
    end = time.monotonic() + found.seconds
    with Board(*ready, (where.system, disk), log, record=record, handed=handed) as machine:
        while True:
            over, lines = machine.reason is not None or time.monotonic() > end, machine.text()
            if over or any(re.search(DONE, line) or "panic(" in line for line in lines):
                break
            time.sleep(1)
        firmware = machine.log().split("DARWINBOOT: ARM64")[0]
        (found.folder / f"{name}.log").write_text("\n".join([firmware, *lines]) + "\n", "utf8")
        # Nothing writes to it in the machine, whatever happens.
        kept = machine.memory(phone.RECORD, len(record)) == (record if handed is None else bytes(4096) + record[4096:])
        return lines, machine.reason, kept, data_test.read_log(log), disk


def check_good(found, where, library, lines, reason, written, disk):
    row = where.rows[-1]
    for text in ("published ios_system, .* with a tree, read-only", "published ios_cryptex, .* with a tree, read-only",
                 "published ios_data, .* read-write", "MdrDataTest: finished, error 0"):
        require(any(re.search(text, line) for line in lines), f"no line with: {text}")
    require(f"has {where.size // BLOCK} blocks in {len(where.pieces)} pieces" in "\n".join(lines), "another file")
    allowed = {where.place(block) for block in range(row.first, row.first + row.blocks)} | {where.marks}
    for entry in written:
        require(not entry.data or allowed.issuperset(entry.blocks), f"a write to {entry.first}")
    require(len(written) > 50, "XNU wrote next to nothing")
    with open(disk, "rb") as medium:
        media = File(medium, where)
        require(media.mark(None) == found.rounds, "the mark is not that of the last round")
        wrong = data_test.missing(library, media, where.rows)
    require(not wrong, f"afterwards, {wrong}")
    return f"{len(written)} requests with {sum(len(entry.data) for entry in written) // MIB} MiB, all in the data volume"


def run(found):
    folder = found.folder
    folder.mkdir()
    data_test.made_up(found)
    where = Storage(folder, found.disk, found.mebibytes * MIB, found.seed)
    print(f"I1.8: the file has {found.mebibytes} MiB in {len(where.pieces)} pieces", flush=True)
    library, ready = data_test.load(folder), image(found, folder)

    def one(name, case):
        lines, reason, kept, written, disk = start(found, where, ready, name, case)
        try:
            require(kept, "the record in memory is not as Android left it")
            if name == "good":
                return check_good(found, where, library, lines, reason, written, disk)
            line = REFUSED.format(*case[3])
            require(any(line in text for text in lines), f"no line with: {line}")
            require(reason == "guest-reset", f"the machine ended with {reason}")
            require(not any(entry.data for entry in written), "something was written")
            require(not any("published" in text for text in lines), "a disk was published")
            return "nothing was written, and the phone restarted"
        except ValueError as error:
            return error

    chosen = {name: case for name, case in cases(where).items() if not found.only or name in found.only}
    bad = 0
    with ThreadPoolExecutor(found.jobs) as pool:
        for name, done in zip(chosen, pool.map(one, chosen, chosen.values())):
            bad += isinstance(done, Exception)
            if not isinstance(done, Exception):
                (folder / f"{name}.img").unlink()
            print(f"I1.8: {name}: {'failed: ' if isinstance(done, Exception) else ''}{done}", flush=True)
    return bad


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("kernel", type=Path)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--folder", type=Path, required=True)
    parser.add_argument("--firmware", type=Path, default=phone_image.FIRMWARE)
    parser.add_argument("--mebibytes", type=int, default=512, help="size of the file, by default %(default)s")
    parser.add_argument("--rounds", type=int, default=10)
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--seconds", type=float, default=600, help="the longest time of one start")
    parser.add_argument("--jobs", type=int, default=max(1, (os.cpu_count() or 2) // 2))
    parser.add_argument("--only", action="append")
    found = parser.parse_args()
    try:
        for name in ("qemu-system-aarch64", "mformat", "mcopy", "dtc"):
            require(shutil.which(name), f"{name} is not in PATH")
        bad = run(found)
    except (OSError, ValueError, Error, Stopped, subprocess.CalledProcessError) as error:
        print(f"I1.8: failed: {error}\n{getattr(error, 'stderr', None) or ''}".strip())
        return 1
    print("I1.8: failed" if bad else "I1.8: passed")
    return bool(bad)


if __name__ == "__main__":
    sys.exit(main())
