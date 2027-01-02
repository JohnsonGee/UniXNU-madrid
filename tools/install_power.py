#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Cut the power at every step of the installation on a kernel of Android in QEMU, and go on from there (I1.2).

usage: install_power.py KERNEL --folder FOLDER [--cuts N] [--seed N] [--only PART ...]

KERNEL is the one of tools/install_test.py, which needs the same programs. FOLDER must be new.

The program mdr-install runs once from the empty phone to a phone that starts iOS, and once back to the empty phone.
Every command is given twice. tools/block_server.py notes all writes. Each has to be in the file for iOS or come from
F2FS outside of that file, and the second time the program may not write into the file. What it hands over is only in
memory (tools/entry_test.py), so after a loss of power Android starts.

Then the power goes during N requests of each command, of which the disks lose what no flush made certain. Every time:

1. Android starts. Its files have to be there.
2. The command that was interrupted is given again and has to do its work. For create, which takes a minute, this is
   done twice, and otherwise what it left behind is removed.
3. After a switch iOS has to find its whole disk, and what it writes then may not reach Android. Once Android has
   written anything the same pass has to be refused.

At last the flash refuses a write of the disk of iOS, and the module refuses the last part of what is handed over.

--only takes the commands during which the power goes, and "refuse" for the last step. The parts do not depend on each
other, so they can run at the same time in folders of their own.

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
from install_test import GIB, MIB, SIZE, Flash, content, handed, machine, make_root, make_unit, places
from system_disk import layout

UNITS = {0: (254 * 10**9 // MIB * MIB, [("super", 13 * GIB), ("misc", MIB), ("metadata", 64 * MIB),
                                        ("userdata", None)]),
         4: (2 * 10**9 // MIB * MIB, [(f"{name}_{slot}", size) for name, size in (
             ("vbmeta", 65536), ("boot", 96 * MIB), ("vendor_boot", 100 * MIB)) for slot in "ab"])}
OPENED, CHANGED = 0, 9
INSTALL = {"create": "mdr-install create 64", "write": "mdr-install write /contents",
           "switch": "mdr-install switch /image"}
UNDO = {"remove": "mdr-install remove"}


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
        make_root(folder, folder / "contents", MIB)
        self.disks = Disks({unit: size for unit, (size, _) in UNITS.items()}, folder / "disks")
        self.media = self.disks.media()
        for unit, (size, parts) in UNITS.items():
            for at, data in make_unit(size, parts).pieces.items():
                self.media[unit][0][at:at + -(-len(data) // BLOCK) * BLOCK] = \
                    data.ljust(-(-len(data) // BLOCK) * BLOCK, b"\0")
        self.userdata = sum(places(UNITS[0][1])["metadata"]) // BLOCK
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

    def __contains__(self, block):
        """Whether the block of the large unit is one of the file for iOS"""
        at = bisect.bisect_right(self.starts, block) - 1
        return at >= 0 and block < sum(self.extents[at])

    def kinds(self, log):
        """What was written, in blocks by place"""
        out = Counter()
        for entry in log:
            for block in range(entry.first, entry.first + len(entry.data) // BLOCK):
                kind = "file" if block in self else "android"
                if entry.disk or block < self.userdata:
                    kind = "other"
                out[kind] += 1
        return out

    def holds_disk(self):
        """Whether everything that was written into the file for iOS is there"""
        return all(self.flash.read(block) == data for block, data in self.contents.items())


def record(phone, commands):
    """Run the commands, each twice, and return the part of the log of each command."""
    log, parts = phone.disks.log, {}
    for name, command in commands.items():
        start = len(log)
        phone.do(command)
        parts[name] = range(start, len(log))
        if name == "switch":
            phone.do("touch /data/dead", 1)                     # the data partition was stopped
            phone.handed = handed(phone.do("handed"))
            continue
        again = len(log)
        phone.do(command, 1 if name == "create" else 0,
                 {"create": "a file already", "write": "nothing was written", "remove": "removed"}[name])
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


def start_ios(phone, chance):
    """iOS opens its disk with what was handed over and writes. Then Android starts again."""
    fault = phone.flash.open(phone.handed)
    require(fault == OPENED, f"iOS does not find its disk: fault {fault}")
    require(phone.holds_disk(), "the disk of iOS is not whole")
    first = SIZE // BLOCK // 2
    written = [first + chance.randrange(first - 1000) for _ in range(200)]
    for block in written:
        phone.flash.write(block, content(block))
    phone.do("on && intact")
    # As long as Android has written nothing, no block is used again and the pass is still right.
    phone.do("echo > /data/written && sync")
    phone.do("mdr-install verify", 0, "^disk: finished")
    require(all(phone.flash.read(block) == content(block) for block in written), "iOS lost what it wrote")
    require(phone.flash.open(phone.handed) == CHANGED, "the old pass is still good")


def lose_power(phone, start, log, point, name, command, chance, short):
    """Check one loss of power. short only removes what an interrupted create left behind, as the file takes a minute
    in the machine."""
    phone.disks.blocks = start | cut(log, point, chance, chance.choice((0, 0.1, 0.5, 0.9, 1)))
    phone.disks.log = new = []
    phone.do("on && intact")
    if name == "create" and short:
        phone.do("mdr-install list", 0, "^change file (no|begun|yes) ")
        phone.do("mdr-install remove && [ ! -e /data/unixnu ]")
    elif name == "create":                                      # the file is there if that was after the last step
        phone.do(f"{command} || mdr-install verify", 0, "^kept")
        phone.do("mdr-install list", 0, "^change file yes ")
    else:
        phone.do(command)
    if name == "switch":
        phone.handed = handed(phone.do("handed"))
        phone.do("off")
        start_ios(phone, chance)
    phone.do("off")
    require(not phone.kinds(new)["other"], "a write to another partition")


def cut_all(phone, start, log, parts, commands, options, chance):
    for name, command in commands.items():
        if name not in options.only:
            continue
        begun, chosen = time.monotonic(), points(log, parts[name], options.cuts, chance)
        for turn, point in enumerate(chosen):
            try:
                lose_power(phone, start, log, point, name, command, chance, turn not in (1, len(chosen) - 1))
            except Failed as error:
                raise Failed(f"{name}: request {point - parts[name].start} of {len(parts[name])}: {error}")
        print(f"{name}: {len(chosen)} losses of power among {len(parts[name])} requests, "
              f"{(time.monotonic() - begun) / max(len(chosen), 1):.1f} s each", flush=True)


def refuse_writes(phone, empty, full, chance):
    """The flash refuses a write of the disk of iOS, and the module refuses the record after the data partition was
    stopped. empty is a phone with the file alone, and full one with the disk in it."""
    phone.disks.blocks = dict(empty)
    phone.do("on")
    for forever in (False, True):
        phone.disks.fail(0, phone, 20, forever)
        phone.do(INSTALL["write"], 1, "^failed: ")
        phone.do("intact && mdr-install list", 0, "^change disk no ")
    phone.disks.broken = None
    phone.do(INSTALL["write"])
    phone.do("off")

    phone.disks.blocks = dict(full)
    phone.do("on && mkdir -p /small && mount -t tmpfs -o size=4m small /small && : > /small/unixnu")
    phone.do("rm $DEVICE && ln -s /small/unixnu $DEVICE")
    phone.do(INSTALL["switch"], 3, "^failed: entry")
    phone.do("touch /data/dead", 1)
    phone.do("umount /small; rm $DEVICE; well; off; on && intact")
    phone.do(INSTALL["switch"])
    phone.handed = handed(phone.do("handed"))
    phone.do("off")
    start_ios(phone, chance)
    phone.do("off")
    print("writes that were refused: nothing was lost, and the next call did its work", flush=True)


def run(options, folder):
    chance, phone = random.Random(options.seed), Phone(options, folder)
    try:
        phone.do("mkfs.f2fs -f -q $METADATA && mount -t f2fs $METADATA /metadata && mkdir /metadata/ota")
        phone.do("umount /metadata && mount -t f2fs -o ro $METADATA /metadata")
        phone.do("layer && mkfs.f2fs -f -q /dev/dm-0 && start_data && use a 6 && off")
        empty = dict(phone.disks.blocks)

        phone.disks.log = there = []
        phone.do("on")
        there_parts = record(phone, INSTALL)
        phone.do("off")
        fault = phone.flash.open(phone.handed)
        require(fault == OPENED, f"iOS does not find its disk: fault {fault}")
        require(phone.holds_disk(), "the disk of iOS is not whole")
        phone.note_file()
        for name, part in there_parts.items():
            kinds = phone.kinds(there[part.start:part.stop])
            print(f"{name}: wrote {', '.join(f'{count} blocks of {kind}' for kind, count in sorted(kinds.items()))}")
            require(not kinds["other"], "a write to another partition")
            require("again" not in name or not kinds["file"], "the second call wrote")
        full = dict(phone.disks.blocks)

        phone.disks.log = back = []
        phone.do("on")
        back_parts = record(phone, UNDO)
        phone.do("intact && [ ! -e /data/unixnu ] && off")
        for name, part in back_parts.items():
            kinds = phone.kinds(back[part.start:part.stop])
            print(f"{name}: wrote {', '.join(f'{count} blocks of {kind}' for kind, count in sorted(kinds.items()))}")
            require(not kinds["other"], "a write to another partition")
            require("again" not in name or not kinds["file"], "the second call wrote")
        changed = {at for at in phone.disks.blocks.keys() | empty.keys()
                   if phone.disks.blocks.get(at, bytes(BLOCK)) != empty.get(at, bytes(BLOCK))}
        require(not any(disk or block < phone.userdata for disk, block in changed), "something else is changed")
        print("at the end every partition but the one for data is byte by byte as before", flush=True)

        cut_all(phone, empty, there, there_parts, INSTALL, options, chance)
        cut_all(phone, full, back, back_parts, UNDO, options, chance)
        if "refuse" in options.only:
            refuse_writes(phone, empty | cut(there, there_parts["write"].start, chance, 1), full, chance)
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
    parts = [*INSTALL, *UNDO, "refuse"]
    parser.add_argument("--only", nargs="+", choices=parts, default=parts)
    options = parser.parse_args()
    folder = options.folder.resolve()
    folder.mkdir(parents=True)
    return not run(options, folder)


if __name__ == "__main__":
    sys.exit(main())
