#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Cut the power at every step of the installation on a kernel of Android in QEMU, and go on from there (I1.2).

usage: install_power.py KERNEL --folder FOLDER [--cuts N] [--seed N]

KERNEL is the one of tools/install_test.py, which needs the same programs. FOLDER must be new.

The program mdr-install runs once from the empty phone to a phone that starts iOS, and once back to the empty phone.
Every command is given twice. tools/block_server.py notes all writes. Each has to be in the file for iOS, in the
recovery partition of the current slot, or come from F2FS outside of that file, and the second time the program may
write neither into the file nor into recovery.

Then the power goes during N requests of each command, of which the disks lose what no flush made certain. Every time:

1. The phone starts iOS right away. It may only find its disk if the disk is whole and the pass was written, and what it
   writes then may not reach Android.
2. Android starts. Its files have to be there, mdr-install restore has to put recovery back, and iOS may not find its
   disk any more. With the next checkpoint of F2FS the pass has to be out of date, too.
3. The command that was interrupted is given again and has to do its work. For create, which takes a minute, this is
   done twice, and otherwise what it left behind is removed.

At last the recovery partition refuses writes once, and then for a longer time.

Exit status: 0 everything passed, 1 something did not, 2 wrong call.
"""
import argparse
import bisect
from collections import Counter
from pathlib import Path
import random
import re
import subprocess
import sys
import time

from block_server import BLOCK, Disks, cut
import install_disk
from install_test import GIB, MIB, SIZE, Flash, content, machine, make_root, make_unit, places, stock
from system_disk import layout

UNITS = {0: (254 * 10**9 // MIB * MIB, [("super", 13 * GIB), ("misc", MIB), ("metadata", 64 * MIB),
                                        ("userdata", None)]),
         4: (2 * 10**9 // MIB * MIB, [(f"{name}_{slot}", size) for name, size in (
             ("vbmeta", 65536), ("boot", 96 * MIB), ("recovery", 16 * MIB)) for slot in "ab"])}
OPENED, CHANGED, NO_PASS = 0, 9, 11
INSTALL = {"create": "mdr-install create /image 64", "write": "mdr-install write /contents",
           "switch": "mdr-install switch /image"}
UNDO = {"restore": "mdr-install restore", "remove": "mdr-install remove"}


class Failed(Exception):
    pass


def require(good, what):
    if not good:
        raise Failed(what)


def make_contents(path):
    """A small disk of iOS. Returns its blocks by number."""
    rows, blocks = layout({"ios_system": 2 * MIB, "ios_data": SIZE - 4 * MIB})
    (start, backup), chance = install_disk.listing(rows, blocks), random.Random(7)
    pieces = [start, *((row.first, chance.randbytes(2 * MIB)) for row in rows), *backup]
    install_disk.save(path, blocks, pieces)
    return {first + i: data[i * BLOCK:(i + 1) * BLOCK] for first, data in pieces for i in range(len(data) // BLOCK)}


class Phone:
    """The machine with its disks"""

    def __init__(self, options, folder):
        self.contents = make_contents(folder / "contents")
        make_root(folder, folder / "contents", MIB + 100)
        self.disks = Disks({unit: size for unit, (size, _) in UNITS.items()}, folder / "disks")
        self.media = self.disks.media()
        for unit, (size, parts) in UNITS.items():
            for at, data in make_unit(size, parts).pieces.items():
                self.media[unit][0][at:at + -(-len(data) // BLOCK) * BLOCK] = \
                    data.ljust(-(-len(data) // BLOCK) * BLOCK, b"\0")
        self.places = {name: (unit, *place) for unit, (_, parts) in UNITS.items()
                       for name, place in places(parts).items()}
        self.stock = {}
        for name, (unit, at, size) in self.places.items():
            if name.startswith("recovery"):
                self.stock[name] = stock(size, name, 31 * MIB // 2)
                self.media[unit][0][at:at + size] = self.stock[name]
        self.recovery = range(self.places["recovery_b"][1] // BLOCK, sum(self.places["recovery_b"][1:]) // BLOCK)
        self.userdata = sum(self.places["metadata"][1:]) // BLOCK
        drives = [["-blockdev", f"driver=nbd,node-name=unit{unit},server.type=unix,server.path={self.disks.path},"
                   f"export={unit}"] for unit in UNITS]
        self.log = (folder / "log").open("w", encoding="utf8")
        self.process = subprocess.Popen(
            machine(options.kernel, folder, "serve", dict(zip(UNITS, drives)),
                    ",dpofua=on,werror=report,rerror=report"),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        self.flash = Flash(folder, self.media)
        self.extents = self.starts = None
        self.answer()

    def answer(self):
        """The status of the last command and what it said"""
        said = []
        for line in iter(self.process.stdout.readline, b""):
            line = line.decode("utf8", "replace").strip("\r\n")
            self.log.write(f"{line}\n")
            self.log.flush()
            if found := re.fullmatch(r"=== (\d+)", line):
                return int(found[1]), "\n".join(said)
            said.append(line)
        raise Failed("the machine stopped")

    def do(self, command, status=0, words=""):
        self.log.write(f"> {command}\n")
        self.process.stdin.write(f"{command}\n".encode())
        self.process.stdin.flush()
        got, said = self.answer()
        require(got == status and re.search(words, said, re.M), f"{command}: status {got}\n{said}")
        return said

    def close(self):
        self.process.stdin.close()
        self.process.kill()
        self.process.wait()
        self.disks.close()

    def note_file(self):
        """Remember where the file for iOS is."""
        extents = sorted((e.first, e.blocks) for e in self.flash.extents[:self.flash.disk.count])
        self.starts, self.extents = [first for first, _ in extents], extents

    def in_file(self, block):
        at = bisect.bisect_right(self.starts, block) - 1
        return at >= 0 and block < sum(self.extents[at])

    def kinds(self, log):
        """What was written, in blocks by place"""
        out = Counter()
        for entry in log:
            for block in range(entry.first, entry.first + len(entry.data) // BLOCK):
                if entry.disk:
                    kind = "recovery" if block in self.recovery else "other"
                elif block < self.userdata:
                    kind = "other"
                else:
                    kind = "file" if self.in_file(block) else "android"
                out[kind] += 1
        return out

    def is_stock(self):
        return all(self.media[unit][0][at:at + size] == self.stock[name]
                   for name, (unit, at, size) in self.places.items() if name in self.stock)

    def holds_disk(self):
        """Whether everything that was written into the file for iOS is there"""
        return all(self.flash.read(block) == data for block, data in self.contents.items())


def record(phone, commands):
    """Run the commands, each twice, and return the log with the part of each command."""
    log, parts = phone.disks.log, {}
    for name, command in commands.items():
        start = len(log)
        phone.do(command)
        parts[name] = range(start, len(log))
        if name == "switch":
            phone.do("touch /data/dead", 1)                     # the data partition was stopped
            continue
        again = len(log)
        phone.do(command, 1 if name == "create" else 0,
                 {"create": "a file already", "write": "nothing was written", "restore": "nothing to restore",
                  "remove": "removed"}[name])
        parts[f"{name} again"] = range(again, len(log))
    return parts


def points(log, part, count, chance):
    """Requests of a command during which the power goes: the flushes and the writes right before them, the writes that
    are durable, and others at random"""
    out = {at for at in part if not log[at].data or log[at].durable or at + 1 in part and not log[at + 1].data}
    out = set(chance.sample(sorted(out), min(len(out), count - count // 3)))
    while len(out) < min(count, len(part)):
        out.add(chance.choice(part))
    return sorted(out)


def lose_power(phone, start, log, point, name, command, chance, short):
    """Check one loss of power. short only removes what an interrupted create left behind, as the file takes a minute
    in the machine. Returns whether iOS found its disk right after the loss."""
    phone.disks.blocks = start | cut(log, point, chance, chance.choice((0, 0.1, 0.5, 0.9, 1)))
    phone.disks.log = new = []
    fault = phone.flash.open()
    found, written = fault == OPENED, []
    if found:
        require(name in ("switch", "restore"), "iOS found a disk that it may not have")
        require(phone.holds_disk(), "iOS found a disk that is not whole")
        unit, at, size = phone.places["recovery_b"]
        kept = phone.media[unit][0][at + 2 * MIB:at + size]
        first = SIZE // BLOCK // 2
        written = [first + chance.randrange(first - 1000) for _ in range(200)]
        for block in written:
            phone.flash.write(block, content(block))
    phone.do("on")
    phone.do("intact")
    phone.do("mdr-install restore")
    phone.do("ls /data/unixnu 2>/dev/null | grep -v '^ios'", 1)            # no copies are left
    require(phone.is_stock(), "recovery is not as it was")
    require(phone.flash.open() != OPENED, "iOS still finds its disk")
    if found:
        # Until F2FS writes its next checkpoint it uses no block again, and the pass is still right.
        phone.do("sync")
        require(phone.flash.open(kept) == CHANGED, "the old pass is still good")
        phone.do("mdr-install verify", 0, "^disk: finished")
    if name == "create" and short:
        phone.do("mdr-install list", 0, "^change file (no|begun|yes) ")
        phone.do("mdr-install remove && [ ! -e /data/unixnu ]")
    elif name == "create":                                      # the file is there if that was after the last step
        phone.do(f"{command} || mdr-install verify", 0, "^kept")
        phone.do("mdr-install list", 0, "^change file yes ")
    else:
        phone.do(command)
    phone.do("off")
    require(phone.is_stock() or name == "switch", "recovery is not as it was after the command")
    if name == "switch":
        require(phone.flash.open() == OPENED and phone.holds_disk(), "iOS does not find its disk")
        require(all(phone.flash.read(block) == content(block) for block in written), "iOS lost what it wrote")
    require(not phone.kinds(new)["other"], "a write to another partition")
    return found


def cut_all(phone, start, log, parts, commands, count, chance):
    for name, command in commands.items():
        begun, found, chosen = time.monotonic(), 0, points(log, parts[name], count, chance)
        for turn, point in enumerate(chosen):
            try:
                found += lose_power(phone, start, log, point, name, command, chance, turn not in (1, len(chosen) - 1))
            except Failed as error:
                raise Failed(f"{name}: request {point - parts[name].start} of {len(parts[name])}: {error}")
        print(f"{name}: {len(chosen)} losses of power among {len(parts[name])} requests, iOS found its disk after "
              f"{found}, {(time.monotonic() - begun) / max(len(chosen), 1):.1f} s each", flush=True)


def break_recovery(phone, start):
    """The recovery partition does not take writes."""
    unit = phone.places["recovery_b"][0]
    phone.disks.blocks = dict(start)
    phone.do("on")
    phone.do("mdr-install restore")
    phone.disks.fail(unit, phone.recovery, 20, False)
    phone.do(INSTALL["switch"], 1, "^failed: recovery")
    require(not phone.disks.broken, "no write failed")
    require(phone.is_stock(), "recovery is not as it was after one error")
    phone.do("touch /data/alive && mdr-install list", 0, "^change recovery_b no")
    phone.disks.fail(unit, phone.recovery, 20, True)
    phone.do(INSTALL["switch"], 4)
    require(not phone.is_stock(), "the error came too late")
    require(phone.flash.open() == NO_PASS, "iOS found its disk")
    phone.do("touch /data/alive && mdr-install list", 0, "^change recovery_b yes")
    phone.disks.broken = None
    phone.do("mdr-install restore", 0, "was restored")
    require(phone.is_stock(), "recovery is not as it was after many errors")
    phone.do("intact && off")
    print("errors of the flash: recovery was put back", flush=True)


def run(options, folder):
    chance, phone = random.Random(options.seed), Phone(options, folder)
    try:
        phone.do("mkfs.f2fs -f -q $METADATA && mount -t f2fs $METADATA /metadata && mkdir /metadata/ota")
        phone.do("umount /metadata && mount -t f2fs -o ro $METADATA /metadata")
        phone.do("layer && mkfs.f2fs -f -q /dev/dm-0 && start_data && use a 6 && off")
        empty = dict(phone.disks.blocks)
        require(phone.flash.open() == NO_PASS, "iOS found a disk")

        phone.disks.log = there = []
        phone.do("on")
        there_parts = record(phone, INSTALL)
        phone.do("off")
        fault = phone.flash.open()
        require(fault == OPENED, f"iOS does not find its disk: fault {fault}")
        require(phone.holds_disk(), "the disk of iOS is not whole")
        phone.note_file()
        for name, part in there_parts.items():
            kinds = phone.kinds(there[part.start:part.stop])
            print(f"{name}: wrote {', '.join(f'{count} blocks of {kind}' for kind, count in sorted(kinds.items()))}")
            require(not kinds["other"], "a write to another partition")
            require("again" not in name or not kinds["file"] and not kinds["recovery"], "the second call wrote")
        full = dict(phone.disks.blocks)

        phone.disks.log = back = []
        phone.do("on")
        back_parts = record(phone, UNDO)
        phone.do("intact && [ ! -e /data/unixnu ] && off")
        for name, part in back_parts.items():
            kinds = phone.kinds(back[part.start:part.stop])
            print(f"{name}: wrote {', '.join(f'{count} blocks of {kind}' for kind, count in sorted(kinds.items()))}")
            require(not kinds["other"], "a write to another partition")
            require("again" not in name or not kinds["file"] and not kinds["recovery"], "the second call wrote")
        changed = {at for at in phone.disks.blocks.keys() | empty.keys()
                   if phone.disks.blocks.get(at, bytes(BLOCK)) != empty.get(at, bytes(BLOCK))}
        require(not any(disk or block < phone.userdata for disk, block in changed), "something else is changed")
        print("at the end every partition but the one for data is byte by byte as before", flush=True)

        cut_all(phone, empty, there, there_parts, INSTALL, options.cuts, chance)
        cut_all(phone, full, back, back_parts, UNDO, options.cuts, chance)
        break_recovery(phone, full)
        phone.do("on")
        phone.do("off && layer && fsck.f2fs --dry-run /dev/dm-0", 0, "Done")
        return True
    except Failed as error:
        print(f"FAILED: {error}")
        return False
    finally:
        phone.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("kernel", type=Path)
    parser.add_argument("--folder", type=Path, required=True)
    parser.add_argument("--cuts", type=int, default=30, help="losses of power during each command")
    parser.add_argument("--seed", type=int, default=1)
    options = parser.parse_args()
    folder = options.folder.resolve()
    folder.mkdir(parents=True)
    return not run(options, folder)


if __name__ == "__main__":
    sys.exit(main())
