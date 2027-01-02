#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Cut the power of the virtual board while XNU writes to the data volume of iOS, and look at what is left (S5).

usage: data_test.py KERNEL --report FILE --folder FOLDER [--size MIB] [--rounds N] [--losses N] [--starts N] [--seed N]
                    (--made-up | --disk FILE --root UUID --roots FILE --trust-cache FILE) [--firmware FILE] ...

FOLDER must be new. It gets the disks, the logs of what was written and the logs of the machine. The other options are
those of kernel_boot.py. With --made-up the system volumes come from tools/apfs.py. They have nothing of Apple, only the
UUIDs that the kernel looks for. XNU mounts them and runs the test, but there is no launchd, so step 5 is left out.

1. A new disk of tools/data_volume.py gets N rounds of package/links/DataTest.h. Then the volume is filled, looked at
   while it is full, and freed again. QEMU writes down every request to the disk.
2. No request may touch a block that is not the volume's or the one of the mark, and the blocks next to it have to be as
   they were.
3. From the log the tool makes the disks that a loss of power at many points would have left. On each of them our own
   reader (tools/apfs.py) has to find everything that was confirmed before.
4. XNU starts from some of these disks. It has to find the same, and go on writing. That start is written down, too, and
   the power goes again.
5. The last of them starts with launchd, which has to go through its boot tasks. It does the same with a volume that the
   test has filled, and the start after that one has to find everything and get the space back.

Exit status: 0 everything was there, 1 something was missing or a start failed, 3 nothing was started.
"""
import ctypes
from ctypes import c_int, c_uint32, c_uint64, c_void_p
import json
import os
from pathlib import Path
import random
import shutil
import struct
import subprocess
import sys
import tomllib
from typing import NamedTuple
import uuid

import apfs
from boot_log import cut as shorten, redact
from build import PACKAGE
import data_volume
import kernel_boot
from qemu import Stopped
from system_disk import BLOCK, MIB, write as write_system
from tree import ROOT, require
from unixnu.util import Error

KINDS = "log", "new", "pages", "fill"
BUFFER, MARK = 65536, 0x4b52414d            # of links/DataTest.h and iokit/VirtualStorage.cpp
# UniXNU calls iokit/DataTest.cpp after it has mounted the data, where it would look for a driver of a GPU.
HOOK = "gpu-addon=1"
TIME = 1_800_000_000 * 10 ** 9              # of every file that is made up


class Calls(ctypes.Structure):
    """struct MdrDataFiles of package/links/DataTest.h"""
    Size = ctypes.CFUNCTYPE(c_int, c_void_p, c_int, c_uint32, ctypes.POINTER(c_uint64))
    Move = ctypes.CFUNCTYPE(c_int, c_void_p, c_int, c_uint32, c_uint64, c_void_p, c_uint32)
    Resize = ctypes.CFUNCTYPE(c_int, c_void_p, c_int, c_uint32, c_uint64)
    Sync = ctypes.CFUNCTYPE(c_int, c_void_p, c_int, c_uint32)
    Mark = ctypes.CFUNCTYPE(c_int, c_void_p, c_uint32)
    _fields_ = [("context", c_void_p), ("size", Size), ("read", Move), ("write", Move), ("resize", Resize),
                ("sync", Sync), ("mark", Mark), ("buffer", c_void_p)]


class Fault(ctypes.Structure):
    _fields_ = [("kind", c_int), ("number", c_uint32), ("offset", c_uint64), ("error", c_int)]


def load(out):
    """Compile the test for this computer."""
    path = Path(out) / "data_test.so"
    subprocess.run(["clang", "-shared", "-fPIC", "-O2", "-std=c11", f"-I{PACKAGE}", PACKAGE / "links/DataTest.c", "-o",
                    path], check=True)
    return describe(ctypes.CDLL(str(path)))


def describe(library):
    """Say what the functions of the test take and return."""
    files = ctypes.POINTER(Calls)
    library.mdr_data_prepare.argtypes = library.mdr_data_release.argtypes = [files]
    library.mdr_data_round.argtypes = [files, c_uint32]
    library.mdr_data_check.argtypes = [files, c_uint32, ctypes.POINTER(Fault)]
    library.mdr_data_check.restype = ctypes.c_bool
    library.mdr_data_fill.argtypes = [files, ctypes.POINTER(c_uint64)]
    return library


class Test:
    """package/links/DataTest.c on files of Python: an object with size, read, write, resize, sync and mark, which get
    the kind and number of a file. Errors of the system are OSError. Anything else that they raise ends the call."""

    def __init__(self, library, files):
        self.library, self.files, self.raised = library, files, None
        self.buffer = ctypes.create_string_buffer(BUFFER)

        def call(work):
            try:
                work()
                return 0
            except KeyError:
                return 2                    # ENOENT
            except OSError as error:
                return error.errno
            except Exception as error:
                self.raised = error
                return -1
        name = {kind: text for kind, text in enumerate(KINDS)}
        self.calls = Calls(
            None,
            Calls.Size(lambda _, kind, number, size: call(
                lambda: size.__setitem__(0, files.size((name[kind], number))))),
            Calls.Move(lambda _, kind, number, at, data, size: call(
                lambda: ctypes.memmove(data, files.read((name[kind], number), at, size), size))),
            Calls.Move(lambda _, kind, number, at, data, size: call(
                lambda: files.write((name[kind], number), at, ctypes.string_at(data, size)))),
            Calls.Resize(lambda _, kind, number, size: call(lambda: files.resize((name[kind], number), size))),
            Calls.Sync(lambda _, kind, number: call(lambda: files.sync((name[kind], number)))),
            Calls.Mark(lambda _, number: call(lambda: files.mark(number))),
            ctypes.addressof(self.buffer))

    def done(self, error):
        if self.raised:
            raise self.raised
        if error:
            raise OSError(error, os.strerror(error))

    def prepare(self):
        self.done(self.library.mdr_data_prepare(self.calls))

    def round(self, number):
        self.done(self.library.mdr_data_round(self.calls, number))

    def check(self, mark):
        """None if everything up to the mark is there, or the kind and number of the file, the place and the error"""
        fault = Fault()
        good = self.library.mdr_data_check(self.calls, mark, fault)
        self.done(0)
        return None if good else (KINDS[fault.kind], fault.number, fault.offset, fault.error)

    def fill(self):
        """Returns the bytes that fitted, and the error."""
        size = c_uint64()
        error = self.library.mdr_data_fill(self.calls, size)
        return size.value, error

    def release(self):
        self.done(self.library.mdr_data_release(self.calls))


class Entry(NamedTuple):
    """One request of the log of QEMU. Blocks have 4096 bytes."""
    first: int
    data: bytes
    flush: bool                             # everything that was written before is on the media
    durable: bool                           # and so is this

    @property
    def blocks(self):
        return range(self.first, self.first + len(self.data) // BLOCK)


def read_log(path):
    """What QEMU wrote down with its driver blklogwrites, in the format of dm-log-writes of Linux. The machine may have
    been stopped at any time, so the number of entries in the first block can be too small."""
    data = Path(path).read_bytes()
    magic, version, _, size = struct.unpack_from("<QQQI", data)
    if (magic, version, size) != (0x6a736677736872, 1, BLOCK):
        raise ValueError(f"{path} is no log of writes")
    out, at = [], BLOCK
    while at + BLOCK <= len(data):
        first, blocks, flags, _ = struct.unpack_from("<4Q", data, at)
        at += BLOCK
        if not blocks and not flags:
            break
        if flags & ~3 or at + blocks * BLOCK > len(data):
            raise ValueError(f"{path} has an entry with flags {flags:#x} and {blocks} blocks")
        out.append(Entry(first, data[at:at + blocks * BLOCK], bool(flags & 1), bool(flags & 2)))
        at += blocks * BLOCK
    return out


def outside(log, rows):
    """The first entry that writes to a block that is not the volume's and not the one of the mark"""
    rows = {row.name: row for row in rows}
    volume, marks = rows["ios_data"], rows["mdr_marks"]
    for number, entry in enumerate(log):
        if entry.data and not (volume.first <= entry.first and entry.blocks.stop <= volume.first + volume.blocks or
                               entry.blocks == range(marks.first, marks.first + 1)):
            return f"request {number} writes the blocks {entry.blocks.start} to {entry.blocks.stop - 1}"
    return None


def losses(log, cuts, chance):
    """The blocks that changed if the power goes while each of these requests runs, in ascending order.

    The device keeps what it confirmed after a flush, and everything that was written durable. Of each other block it
    may have any version that was written since, or none."""
    kept, recent, at = {}, {}, 0
    for cut in sorted(cuts):
        for entry in log[at:cut]:
            if entry.flush:
                kept |= {block: versions[-1] for block, versions in recent.items()}
                recent = {}
            for block, start in zip(entry.blocks, range(0, len(entry.data), BLOCK)):
                part = entry.data[start:start + BLOCK]
                if entry.durable:
                    kept[block] = part
                    recent.pop(block, None)
                else:
                    recent.setdefault(block, []).append(part)
        at = cut
        running = log[cut]
        open_ = {block: list(versions) for block, versions in recent.items()}
        for block, start in zip(running.blocks, range(0, len(running.data), BLOCK)):
            open_.setdefault(block, []).append(running.data[start:start + BLOCK])
        share = chance.choice((0, 0.1, 0.5, 0.9, 1))
        yield cut, kept | {block: chance.choice(versions) if share != 1 else versions[-1]
                           for block, versions in open_.items() if chance.random() < share}


class Media:
    """A disk as it was made, with other contents in some blocks"""

    def __init__(self, disk, blocks):
        self.disk, self.blocks, self.at = disk, blocks, 0

    def seek(self, at):
        self.at = at

    def read(self, size):
        out = bytearray()
        while size:
            block, start = divmod(self.at, BLOCK)
            part = min(size, BLOCK - start)
            if (data := self.blocks.get(block)) is None:
                self.disk.seek(self.at)
                data, start = self.disk.read(part), 0
            out += data[start:start + part]
            self.at, size = self.at + part, size - part
        return bytes(out)

    def mark(self, rows):
        """The last round that was confirmed, or None"""
        self.seek(next(row.first for row in rows if row.name == "mdr_marks") * BLOCK)
        magic, number = struct.unpack("<II", self.read(8))
        return number if magic == MARK else None


class Left:
    """The files of the test on a volume, as tools/apfs.py reads them"""

    def __init__(self, media, rows):
        volume = apfs.Volume(media, next(row.first for row in rows if row.name == "ios_data") * BLOCK)
        prefix = "mdr-data."
        self.volume, self.cache = volume, {}
        self.names = {(kind, int(number)): at for name, at in volume.list(2).items() if name.startswith(prefix)
                      for kind, number in [name[len(prefix):].split(".")]}

    def data(self, name):
        if name not in self.cache:
            self.cache[name] = self.volume.copy(self.names[name]).data
        return self.cache[name]

    def size(self, name):
        return len(self.data(name))

    def read(self, name, at, size):
        if at + size > len(self.data(name)):
            raise OSError(5, "the file is too short")
        return self.data(name)[at:at + size]


def missing(library, media, rows):
    """What a loss of power took although it was confirmed, or None"""
    mark = media.mark(rows)
    try:
        fault = Test(library, Left(media, rows)).check(mark) if mark is not None else None
    except ValueError as error:
        return f"round {mark}: {error}"
    return fault and f"round {mark}: {fault[0]} {fault[1]} at byte {fault[2]}, error {fault[3]}"


def image(path, new, blocks):
    """Write the disk that was new, with other contents in some blocks"""
    shutil.copyfile(new, path)
    with open(path, "r+b") as disk:
        for block, data in blocks.items():
            disk.seek(block * BLOCK)
            disk.write(data)


class Board:
    """Starts the virtual board with a data disk."""

    def __init__(self, found):
        self.ready, self.found, self.rows = kernel_boot.inputs(found), found, None

    def start(self, name, args, until=None):
        """Start from the disk NAME.img. Returns the lines of the log and what was written."""
        folder = self.found.folder
        log = folder / f"{name}.writes"
        log.touch(exist_ok=False)
        lines, (status, reason) = kernel_boot.start(
            **self.ready, args=f"{self.found.args} {args}".strip(), seconds=self.found.seconds, settle=0,
            data=data_volume.identity(), until=until, writable=folder / f"{name}.img", log=log)
        lines = redact(lines)
        (folder / f"{name}.log").write_text("\n".join(lines) + "\n", "utf8")
        for line in lines:
            if "MdrDataTest: " in line:
                print(f"| {shorten(line)}")
        require(status == kernel_boot.PASSED, f"{name}: {shorten(redact([reason])[0])}")
        written = read_log(log)
        wrong = outside(written, self.rows)
        require(not wrong, f"{name}: {wrong}")
        return lines, written

    def test(self, name, rounds, fill=0):
        """Start and run the test in the kernel until so many rounds are done."""
        lines, written = self.start(name, f"{HOOK} mdr-data-rounds={rounds} mdr-data-fill={fill}",
                                    r"MdrDataTest: (?:finished|FAILED), error \d+$")
        self.finished(name, lines)
        return lines, written

    @staticmethod
    def finished(name, lines):
        require(any(line.endswith("MdrDataTest: finished, error 0") for line in lines),
                f"{name}: the test in the kernel did not finish")


def choose(log, count, chance):
    """Requests during which the power goes. Every second one is a request at random. Most of those are in the long time
    without a flush when the volume is filled, so the others come from a flush at random."""
    count, flushes = min(count, len(log)), [-1, *(number for number, entry in enumerate(log) if entry.flush)]
    points, turn = set(), 0
    while len(points) < count:
        turn += 1
        if turn % 2 or len(flushes) < 2:
            points.add(chance.randrange(len(log)))
        else:
            index = chance.randrange(1, len(flushes))
            points.add(chance.randint(flushes[index - 1] + 1, flushes[index]))
    return sorted(points)


def lose(library, rows, new, log, points, chance):
    """Look at the disks after these losses of power. Returns (request, blocks, mark, what is missing) for each."""
    with open(new, "rb") as disk:
        for point, blocks in losses(log, points, chance):
            media = Media(disk, blocks)
            yield point, blocks, media.mark(rows), missing(library, media, rows)


def kept(*state):
    """The same for a disk where nothing may be missing"""
    for point, blocks, mark, wrong in lose(*state):
        require(not wrong, f"a loss of power at request {point} took {wrong}")
        yield point, blocks, mark


def profile():
    """The UUIDs of the system volumes that the kernel was built for"""
    board = tomllib.loads((ROOT / "board.toml").read_text("utf8"))["board"]
    text = (ROOT / "os-profiles" / board["os_profile"] / "profile.toml").read_text("utf8")
    return {name: uuid.UUID(value) for name, value in tomllib.loads(text)["root"].items() if name.endswith("uuid")}


def made_up(found):
    """Make a system without files of Apple: the folders that XNU needs on its root, and a SystemOS."""
    def folders(*paths, **files):
        top = apfs.File(apfs.DIRECTORY | 0o755, times=(TIME,) * 4)
        for path in paths:
            at = top
            for name in path.split("/"):
                at = at.children.setdefault(name, apfs.File(apfs.DIRECTORY | 0o755, times=(TIME,) * 4))
            for name, data in files.items():
                at.children[name] = apfs.File(apfs.REGULAR | 0o644, times=(TIME,) * 4, data=data)
        return top

    names, images, roots = profile(), {}, {}
    found.root = names["os_volume_uuid"]
    for name, identity, root in (
            ("ios_system", found.root, folders("dev", "usr/lib", "System/Library", "private/var", note=b"made up")),
            ("ios_cryptex", names["systemos_volume_uuid"], folders("usr/lib", "System/Library", note=b"made up"))):
        images[name] = found.folder / f"{name}.img"
        blocks = apfs.container(64 * MIB // BLOCK, root, name, identity, uuid.uuid5(identity, "container"), TIME)
        with open(images[name], "xb") as image:
            image.truncate(64 * MIB)
            for block, data in blocks.items():
                image.seek(block * BLOCK)
                image.write(data)
    found.disk, found.roots = found.folder / "system.img", found.folder / "roots.json"
    write_system(found.disk, images, roots)
    found.roots.write_text(json.dumps({name: value.hex() for name, value in roots.items()}), "utf8")


def run(found):
    folder = found.folder
    folder.mkdir()
    if found.made_up:
        made_up(found)
    board, chance, new, library = Board(found), random.Random(found.seed), folder / "new.img", load(folder)
    board.rows = rows = data_volume.write(new, found.size * MIB, data_volume.contents(found.disk))
    shutil.copyfile(new, folder / "first.img")
    _, written = board.test("first", found.rounds, 1)
    flushes = sum(entry.flush for entry in written)
    print(f"S5: {len(written)} requests with {sum(len(entry.data) for entry in written) // MIB} MiB and {flushes} "
          "flushes, all of them in the volume or the block of the mark", flush=True)
    # The log has everything, or the disks that are made from it would say nothing.
    final = {block: entry.data[at * BLOCK:][:BLOCK] for entry in written for at, block in enumerate(entry.blocks)}
    with open(new, "rb") as old, open(folder / "first.img", "rb") as disk:
        media = Media(old, final)
        while data := disk.read(MIB):
            require(media.read(len(data)) == data, "the disk is not what the log of QEMU says")
    points = choose(written, found.losses, chance)
    states = [state for state in kept(library, rows, new, written, points, chance) if state[2] is not None]
    require(states, "every loss of power came before the first mark")
    print(f"S5: {len(points)} losses of power, {len(states)} of them after a mark, in {len({s[2] for s in states})} "
          "rounds: everything that was confirmed is there", flush=True)
    # A device that confirms a flush and does nothing. Only the mark is kept. The test is worth nothing if it is happy.
    marks = next(row.first for row in rows if row.name == "mdr_marks")
    liar = [entry._replace(flush=False, durable=entry.first == marks) for entry in written]
    wrong = sum(bool(state[3]) for state in lose(library, rows, new, liar, points, chance))
    require(wrong > len(points) // 4, f"without flushes only {wrong} of {len(points)} losses were noticed")
    print(f"S5: if the disk ignores every flush, {wrong} of these losses take something, and the test notices it")
    chosen = sorted(chance.sample(states, min(found.starts, len(states))), key=lambda state: state[0])
    for number, (point, blocks, mark) in enumerate(chosen):
        name = f"start{number}"
        image(folder / f"{name}.img", new, blocks)
        shutil.copyfile(folder / f"{name}.img", folder / f"{name}.before")
        lines, written = board.test(name, mark + 5)
        require(any(line.endswith(f"everything up to round {mark} is there") for line in lines), f"{name}: no check")
        again = [*kept(library, rows, folder / f"{name}.before", written,
                       choose(written, found.losses // found.starts, chance), chance)]
        print(f"S5: XNU started after a loss of power at request {point} and found everything up to round {mark}. "
              f"{len(again)} more losses of power there took nothing", flush=True)
    if found.made_up:
        return
    shutil.copyfile(folder / f"{name}.img", folder / "launchd.img")
    board.start("launchd", "")
    print("S5: launchd went through its boot tasks from the last of these disks", flush=True)
    shutil.copyfile(folder / "launchd.img", folder / "full.img")
    lines, _ = board.start("full", f"{HOOK} mdr-data-rounds={found.rounds} mdr-data-fill=2")
    board.finished("full", lines)
    shutil.copyfile(folder / "full.img", folder / "freed.img")
    board.test("freed", found.rounds + 10, 1)
    print("S5: launchd did the same with a full volume. After that everything was there and the space was free again")


def main():
    found = kernel_boot.options(__doc__, [
        ("--made-up", {"action": "store_true", "help": "use system volumes without files of Apple"}),
        ("--folder", {"type": Path, "required": True, "help": "a new folder for the disks and the logs"}),
        ("--size", {"type": int, "default": 128, "help": "MiB of the volume, by default %(default)s"}),
        ("--rounds", {"type": int, "default": 40, "help": "rounds of the first start, by default %(default)s"}),
        ("--losses", {"type": int, "default": 300, "help": "losses of power to look at, by default %(default)s"}),
        ("--starts", {"type": int, "default": 5, "help": "of them to start XNU from, by default %(default)s"}),
        ("--seed", {"type": int, "default": 1, "help": "for everything that is chosen, by default %(default)s"})],
        test=True)
    try:
        require(found.starts > 0, "--starts has to be more than 0")
        run(found)
    except (OSError, ValueError, Error, Stopped, subprocess.CalledProcessError) as error:
        print(f"S5: failed: {error}")
        return 1
    print("S5: passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
