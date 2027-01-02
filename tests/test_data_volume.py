# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""The data disk of the virtual board and the test that runs on it. The disks of iOS are not in this repository."""
from contextlib import contextmanager
import ctypes
import io
import json
from pathlib import Path
import random
import shutil
import struct
import subprocess
import sys
from types import SimpleNamespace
import unittest

from sequence import HOST_FLAGS, PACKAGE, ROOT, Sequence, compile_all, shared_library

sys.path.insert(0, str(ROOT / "tools"))
import apfs  # noqa: E402
import data_test as tool  # noqa: E402
import data_volume  # noqa: E402
import qemu  # noqa: E402
from storage_fixture import PAGE, Device, Table, load  # noqa: E402

MIB = 1 << 20


class Cut(Exception):
    pass


class Files:
    """A file system that forgets part of what it was not asked to keep. Without honest it forgets what it was."""

    def __init__(self, chance, honest=True, room=1 << 40):
        self.chance, self.honest, self.room = chance, honest, room
        self.files, self.waiting, self.kept, self.calls, self.cut = {}, [], None, 0, None

    def step(self):
        self.calls += 1
        if self.calls == self.cut:
            raise Cut

    def change(self, name, at, data, size=None):
        file = self.files.setdefault(name, bytearray())
        if size is not None:
            del file[size:]
            file.extend(bytes(size - len(file)))
        else:
            file.extend(bytes(max(0, at + len(data) - len(file))))
            file[at:at + len(data)] = data

    def size(self, name):
        return len(self.files[name])

    def read(self, name, at, size):
        if at + size > len(self.files[name]):
            raise OSError(5, "short")
        return bytes(self.files[name][at:at + size])

    def write(self, name, at, data, size=None):
        self.step()
        if data and sum(map(len, self.files.values())) + len(data) > self.room:
            raise OSError(28, "full")
        self.waiting.append((name, at, data, size))
        self.change(name, at, data, size)

    def resize(self, name, size):
        self.write(name, 0, b"", size)

    def sync(self, name):
        self.step()
        if self.honest:
            self.waiting.clear()
            self.durable = {name: bytes(data) for name, data in self.files.items()}

    def mark(self, number):
        self.step()
        self.kept = number

    durable = {}

    def restart(self):
        """What is there after a loss of power: what was kept, and some of the rest"""
        self.files = {name: bytearray(data) for name, data in self.durable.items()}
        for change in self.waiting:
            if self.chance.random() < 0.5:
                self.change(*change)
        self.waiting.clear()
        self.durable, self.cut = {name: bytes(data) for name, data in self.files.items()}, None


def library(out):
    """The test as the kernel has it"""
    calls = [f"mdr_data_{name}" for name in ("prepare", "round", "check", "fill", "release")]
    objects = compile_all([PACKAGE / "links/DataTest.c"], ["-O2", *HOST_FLAGS], out)
    return tool.describe(ctypes.CDLL(str(shared_library(out, "data_test", objects, calls))))


class DataTest(Sequence):
    def setUp(self):
        super().setUp()
        self.library = library(self.out)

    def run_rounds(self, files, last):
        """What iokit/DataTest.cpp does. Returns the fault of the check, or None."""
        test = tool.Test(self.library, files)
        if files.kept is None:
            test.prepare()
        elif fault := test.check(files.kept):
            return fault
        for number in range(files.kept + 1, last + 1):
            test.round(number)
        return None

    def test_cuts(self):
        """Power goes at every call of 20 rounds and again later. Nothing that was marked is missing."""
        plain = Files(random.Random(0))
        self.assertIsNone(self.run_rounds(plain, 20))
        self.assertEqual(plain.kept, 20)
        total = plain.calls
        self.assertGreater(total, 300)
        for cut in range(1, total + 1):
            files = Files(random.Random(cut))
            files.cut = cut
            for _ in range(2):
                try:
                    self.assertIsNone(self.run_rounds(files, 20))
                except Cut:
                    files.restart()
                    files.cut = files.calls + cut // 2 + 1
            files.cut = None
            self.assertIsNone(self.run_rounds(files, 21))
            self.assertEqual(files.kept, 21)

    def test_found(self):
        """A file system that does not keep what it confirmed is noticed, and so is every kind of damage."""
        found = 0
        for cut in range(200, 300):
            files = Files(random.Random(cut), honest=False)
            files.cut = cut
            with self.assertRaises(Cut):
                self.run_rounds(files, 20)
            files.restart()
            found += files.kept is not None and self.run_rounds(files, 20) is not None
        self.assertGreater(found, 90)
        files = Files(random.Random(0))
        self.run_rounds(files, 20)
        test = tool.Test(self.library, files)
        self.assertIsNone(test.check(20))
        names = [("log", 0), ("pages", 0), *(("new", number) for number in range(6, 21))]
        for name in names:
            data = files.files[name]
            for at in {0, len(data) // 2, len(data) - 1}:
                data[at] ^= 1
                with self.subTest(name=name, at=at):
                    self.assertEqual(test.check(20), (*name, at, 0))
                data[at] ^= 1
            last = data.pop()
            with self.subTest(name=name, size=len(data)):
                self.assertEqual(test.check(20)[:2], name)
            data.append(last)
            del files.files[name]
            self.assertEqual(test.check(20), (*name, 0, 2))
            files.files[name] = data
        self.assertIsNone(test.check(20))
        # The blocks of an earlier round, and those of another place
        pages = files.files["pages", 0]
        for at in range(0, len(pages), 4096):
            other = (at + 4096) % len(pages)
            saved = bytes(pages)
            pages[at:at + 4096] = pages[other:other + 4096]
            self.assertEqual(test.check(20)[:2], ("pages", 0))
            pages[:] = saved

    def test_full(self):
        """Without room a round fails, what is there stays, and it goes on once there is room."""
        files = Files(random.Random(0), room=8 << 20)
        self.assertIsNone(self.run_rounds(files, 20))
        test = tool.Test(self.library, files)
        written, error = test.fill()
        self.assertEqual(error, 28)
        self.assertGreater(written, 4 << 20)
        self.assertIsNone(test.check(20))
        with self.assertRaisesRegex(OSError, "28"):
            test.round(21)
        self.assertEqual(files.kept, 20)
        self.assertIsNone(test.check(20))
        test.release()
        test.round(21)
        self.assertIsNone(test.check(21))


def tree(chance, files):
    """A made-up directory with every kind of file, and as many more files as asked for"""
    def made(mode, **rest):
        return apfs.File(mode, chance.randrange(1000), chance.randrange(1000), times=tuple(
            1_700_000_000_000_000_000 + chance.randrange(10 ** 9) for _ in range(4)), **rest)

    names = ["a", "B", "b", "é", "e\u0301x", "卷", "a b", "." * 200, "😀", "x" * 255, "ß"]
    plain = {name: made(apfs.REGULAR | 0o644, data=chance.randbytes(chance.choice((0, 1, 4095, 4096, 4097, 70000))))
             for name in names}
    plain["packed"] = made(apfs.REGULAR | 0o755, flags=0x20, unpacked=123456, attributes={
        "com.apple.decmpfs": (0, chance.randbytes(3000)), "com.apple.ResourceFork": (0, chance.randbytes(9000))})
    plain["marked"] = made(apfs.REGULAR | 0o600, data=b"x", attributes={
        "short": (0, b"1"), "empty": (0, b""), "long": (0, chance.randbytes(5000)),
        "most": (0, chance.randbytes(apfs.EMBEDDED))})
    plain["link"] = made(apfs.LINK | 0o755, attributes={apfs.SYMLINK: (4, b"a/b/c\0")})
    many = {f"file {number}": made(apfs.REGULAR | 0o644, data=b"%d" % number) for number in range(files)}
    deep = made(apfs.DIRECTORY | 0o700)
    for number in range(20):
        deep = made(apfs.DIRECTORY | 0o755, children={f"level {number}": deep})
    return made(apfs.DIRECTORY | 0o755, children={
        **plain, "empty": made(apfs.DIRECTORY | 0o1777), "many": made(apfs.DIRECTORY | 0o755, children=many),
        "deep": deep})


def count(file, kind):
    return (file.mode & apfs.KIND == kind) + sum(count(child, kind) for child in file.children.values())


class DataVolume(Sequence):
    def make(self, root, size, name="data.img"):
        path = self.out / name
        rows = data_volume.write(path, size, root)
        return path, {row.name: row for row in rows}

    def test_volume(self):
        """What was written is read again, also from trees with several levels. Our own code finds the partitions."""
        code = load(self.out, [], [])
        for files, size in (0, 64 * MIB), (3000, 200 * MIB):
            root = tree(random.Random(files), files)
            path, rows = self.make(root, size, f"{files}.img")
            data = path.read_bytes()
            with open(path, "rb") as disk:
                volume = apfs.Volume(disk, data_volume.first(disk, "ios_data"))
                self.assertEqual(volume.copy(2), root)
                self.assertEqual(volume.volume[240:256], data_volume.identity().bytes)
                self.assertEqual(volume.find(""), 2)
                self.assertEqual(volume.copy(volume.find("deep/level 19")), root.children["deep"].children["level 19"])
                mapping = volume.block(struct.unpack_from("<Q", volume.volume, 128)[0])
                level, _ = apfs.rows(volume.block(struct.unpack_from("<Q", mapping, 48)[0]))
                self.assertEqual(level, 1 if files else 0)
                with self.assertRaisesRegex(ValueError, "does not exist"):
                    volume.find("nothing")
                with self.assertRaisesRegex(ValueError, "no partition"):
                    data_volume.first(disk, "ios_dat")
            numbers = struct.unpack_from("<4Q", volume.volume, 184)
            self.assertEqual(numbers, (count(root, apfs.REGULAR), count(root, apfs.DIRECTORY) - 1,
                                       count(root, apfs.LINK), 0))
            device, table = Device(code, {0: (data, 4096)}), Table()
            self.assertEqual(code.mdr_table_read(device.queue, device.unit(0), ctypes.create_string_buffer(PAGE),
                                                 table), 0)
            self.assertEqual([("".join(map(chr, row.name)).rstrip("\0"), row.first, row.blocks)
                              for row in table.list[:table.count]], [tuple(row) for row in rows.values()])
            # The guards are right next to the volume, and no two of their blocks are the same.
            self.assertEqual(rows["ios_data"].first, rows["before"].first + rows["before"].blocks)
            self.assertEqual(rows["after"].first, rows["ios_data"].first + size // 4096)
            blocks = [data[at * 4096:][:4096] for name in ("before", "after")
                      for at in range(rows[name].first, rows[name].first + rows[name].blocks)]
            self.assertEqual(len(set(blocks)), 512)
            self.assertEqual(self.make(root, size, f"{files}.again")[0].read_bytes(), data)

    def test_space(self):
        """The bitmaps say exactly which blocks are in use, and every block in use belongs to something."""
        root = tree(random.Random(5), 500)
        blocks = apfs.container(40000, root, "Data", data_volume.identity(), data_volume.identity(), 1)
        used = {at + index for at, data in blocks.items() for index in range(len(data) // 4096)}
        volume = apfs.Volume(io.BytesIO(b"".join(
            blocks.get(at, bytes(4096) if at not in used else b"")[:4096 * 40000] for at in range(40000))))
        top = volume.container
        space = next(data for data in blocks.values() if struct.unpack_from("<I", data, 24)[0] == 0x80000005)
        free, = struct.unpack_from("<Q", space, 72)
        chunks, = struct.unpack_from("<Q", space, struct.unpack_from("<I", space, 80)[0])
        taken = set()
        for index in range(2):
            _, start, size, rest, at = struct.unpack_from("<QQIIQ", blocks[chunks], 40 + 32 * index)
            bits = int.from_bytes(blocks[at], "little") if at else 0
            self.assertEqual(rest, size - bits.bit_count())
            taken |= {start + bit for bit in range(size) if bits >> bit & 1}
        self.assertEqual(free, 40000 - len(taken))
        self.assertLessEqual(used, taken)
        # Only the two areas of the checkpoints and the pool of the space manager have blocks that were not written.
        states, memory = struct.unpack_from("<2I", top, 104)
        pool, _, _, _, at = struct.unpack_from("<QIIQQ", space, 152)
        self.assertEqual(pool, 9)
        self.assertLess(max(taken - used), max(1 + states + memory + 16, at + pool))

    def test_refused(self):
        small = apfs.File(apfs.DIRECTORY | 0o755)
        for size, root, reason in (
                (63 * MIB, small, "from 64 MiB"), (64 * MIB + 1, small, "whole blocks"), (3 << 40, small, "to 2 TiB"),
                (64 * MIB, apfs.File(apfs.DIRECTORY, children={"a": apfs.File(0o020000)}), "cannot be a file"),
                (64 * MIB, apfs.File(apfs.DIRECTORY, children={"x" * 256: apfs.File(apfs.REGULAR)}), "cannot be"),
                (64 * MIB, apfs.File(apfs.DIRECTORY, children={"a": apfs.File(apfs.REGULAR, data=bytes(64 * MIB))}),
                 "do not fit")):
            with self.subTest(reason), self.assertRaisesRegex(ValueError, reason):
                self.make(root, size)
            self.assertFalse((self.out / "data.img").exists())
        path, _ = self.make(small, 64 * MIB)
        with self.assertRaises(FileExistsError):
            self.make(small, 64 * MIB)
        data = bytearray(path.read_bytes())
        start = 512 * 4096
        for at in range(start, start + 200 * 4096, 4096):       # every state of the container
            if data[at + 32:at + 36] == b"NXSB":
                data[at + 100] ^= 1
        with self.assertRaisesRegex(ValueError, "damaged"):
            apfs.Volume(io.BytesIO(data), start)


class Losses(Sequence):
    """What tools/data_test.py makes of the log of QEMU"""
    ROWS = [SimpleNamespace(name=name, first=first, blocks=blocks) for name, first, blocks in (
        ("before", 2, 3), ("ios_data", 5, 10), ("after", 15, 3), ("mdr_marks", 18, 2))]

    def log(self, entries, tail=b"", magic=0x6a736677736872, size=4096):
        path = self.out / "log"
        path.write_bytes(struct.pack("<QQQI", magic, 1, 0, size).ljust(4096, b"\0") + b"".join(
            struct.pack("<4Q", entry.first, len(entry.data) // 4096, entry.flush + 2 * entry.durable, 0)
            .ljust(4096, b"\0") + entry.data for entry in entries) + tail)
        return path

    def test_log(self):
        chance = random.Random(1)
        entries = [tool.Entry(chance.randrange(100), chance.randbytes(4096 * blocks), flush, durable)
                   for blocks, flush, durable in ((1, 0, 0), (0, 1, 0), (16, 0, 1), (2, 1, 1), (1, 0, 0))]
        # The machine was stopped while QEMU wrote, or the file system has given the log more room.
        for tail in b"", bytes(4095), bytes(4096 * 3), b"x" * 4000:
            self.assertEqual(tool.read_log(self.log(entries, tail)), entries)
        self.assertEqual(tool.read_log(self.log([])), [])
        for bad in (self.log(entries, magic=1), self.log(entries, size=512)):
            with self.assertRaisesRegex(ValueError, "is no log"):
                tool.read_log(bad)
        for header in ((0, 1, 4, 0), (0, 2, 0, 0)):         # an unknown flag, and more blocks than there are
            with self.assertRaisesRegex(ValueError, "has an entry"):
                tool.read_log(self.log(entries, struct.pack("<4Q", *header).ljust(8192, b"\0")))

    def test_outside(self):
        def check(first, blocks):
            return tool.outside([tool.Entry(5, b"", True, False), tool.Entry(first, bytes(4096 * blocks), False, False)],
                                self.ROWS)
        for first, blocks in (5, 1), (5, 10), (14, 1), (18, 1):
            self.assertIsNone(check(first, blocks))
        for first, blocks in (4, 1), (4, 2), (14, 2), (15, 1), (18, 2), (19, 1), (0, 1), (1000, 1):
            self.assertEqual(check(first, blocks), f"request 1 writes the blocks {first} to {first + blocks - 1}")

    def test_losses(self):
        """The states after a loss are all that the device may leave, and nothing else. The rules are written down here
        once more, in a slow way."""
        chance = random.Random(2)
        for _ in range(8):
            log = [tool.Entry(chance.randrange(4), b"".join(bytes([number * 4 + at]) * 4096 for at in
                                                            range(chance.choice((0, 1, 1, 2, 3)))),
                              chance.random() < 0.2, chance.random() < 0.2) for number in range(12)]
            seen = {}
            for _ in range(1000):
                for cut, blocks in tool.losses(log, chance.sample(range(12), 3), chance):
                    for block in range(7):
                        seen.setdefault((cut, block), set()).add(blocks.get(block, b"-")[:1])
            for (cut, block), found in seen.items():
                versions = [b"-"]
                for number, entry in enumerate(log[:cut + 1]):
                    if entry.flush and number < cut:
                        versions = versions[-1:]
                    if block in entry.blocks:
                        part = entry.data[(block - entry.first) * 4096:][:1]
                        versions = [part] if entry.durable and number < cut else [*versions, part]
                self.assertEqual(found, set(versions), (cut, block))

    def test_choose(self):
        log = [tool.Entry(0, b"", number in (10, 20), False) for number in range(1000)]
        points = tool.choose(log, 100, random.Random(3))
        self.assertEqual((len(points), points), (100, sorted(set(points))))
        self.assertGreater(sum(point <= 20 for point in points), 15)
        self.assertEqual(tool.choose(log[:5], 100, random.Random(3)), [*range(5)])

    def test_campaign(self):
        """A volume that is written in place instead of somewhere else: between two marks a loss of power takes it. At
        the mark everything is there, unless the disk ignored the flush."""
        code, files, log, images = library(self.out), Files(random.Random(4)), [], []
        test = tool.Test(code, files)
        for number in range(5):
            (test.round if number else lambda _: test.prepare())(number)
            path = self.out / f"{number}.img"
            rows = data_volume.write(path, 64 * MIB, apfs.File(apfs.DIRECTORY | 0o755, children={
                "other": apfs.File(apfs.REGULAR), **{f"mdr-data.{kind}.{index}": apfs.File(
                    apfs.REGULAR | 0o600, data=bytes(data)) for (kind, index), data in files.files.items()}}))
            images.append(path)
        place = {row.name: row.first for row in rows}
        blank = self.out / "blank.img"
        blank.write_bytes(bytes(images[0].stat().st_size))
        old, chance = blank.read_bytes(), random.Random(5)
        for number, path in enumerate(images):
            data = path.read_bytes()
            changed = [at for at in range(0, len(data), 4096) if data[at:at + 4096] != old[at:at + 4096]]
            chance.shuffle(changed)
            log += [tool.Entry(at // 4096, data[at:at + 4096], False, False) for at in changed]
            log += [tool.Entry(0, b"", True, False), tool.Entry(
                place["mdr_marks"], struct.pack("<II", tool.MARK, number).ljust(4096, b"\0"), False, True)]
            old = data
        marks = [number for number, entry in enumerate(log) if entry.durable]
        for _ in range(5):
            found = [mark for _, _, mark in tool.kept(code, rows, blank, log, marks, chance)]
            self.assertTrue(all(mark in (number, number - 1 if number else None) for number, mark in enumerate(found)))
        between = [chance.randrange(a + 2, b - 1) for a, b in zip(marks, marks[1:])]
        with self.assertRaisesRegex(Exception, "a loss of power at request .* took round"):
            [*tool.kept(code, rows, blank, log, between, chance)]
        liar = [entry._replace(flush=False) for entry in log]
        wrong = [bool(state[3]) for _ in range(5) for state in tool.lose(code, rows, blank, liar, marks[1:], chance)]
        self.assertGreater(sum(wrong), 10)
        # The same disk as a file
        point, blocks, mark, _ = next(tool.lose(code, rows, blank, log, [len(log) - 1], chance))
        tool.image(self.out / "left.img", blank, blocks)
        with open(self.out / "left.img", "rb") as disk:
            media = tool.Media(disk, {})
            self.assertEqual((media.mark(rows), tool.missing(code, media, rows)), (mark, None))

    def test_made_up(self):
        """The system volumes have the names that the kernel looks for, and the folders where it mounts the others."""
        found = SimpleNamespace(folder=self.out)
        tool.made_up(found)
        self.assertEqual(json.loads(found.roots.read_text()).keys(), {"ios_system.tree", "ios_cryptex.tree"})
        names = tool.profile()
        for name, identity, folders in (("ios_system", names["os_volume_uuid"], ("dev", "private/var")),
                                        ("ios_cryptex", names["systemos_volume_uuid"], ("usr/lib",))):
            with open(self.out / f"{name}.img", "rb") as disk:
                volume = apfs.Volume(disk, 0)
                self.assertEqual(volume.volume[240:256], identity.bytes)
                for path in folders:
                    self.assertEqual(volume.copy(volume.find(path)).mode, apfs.DIRECTORY | 0o755)
        self.assertEqual(found.root, names["os_volume_uuid"])
        root = data_volume.contents(found.disk)
        self.assertEqual((root.mode, [*root.children]), (apfs.DIRECTORY | 0o755, ["note", "keybags"]))
        folder = root.children["keybags"]           # only for root, and as old as everything else
        self.assertEqual((folder.mode, folder.owner, folder.group), (apfs.DIRECTORY | 0o700, 0, 0))
        self.assertEqual(folder.times, root.times)

    def test_units(self):
        """The disk of the system is always read-only, and only the second unit can be written."""
        def units(*args):
            words = qemu.storage(*args)
            disks = {words[at + 1].split("drive=")[1].split(",")[0]: words[at + 1].split("lun=")[1]
                     for at in range(len(words)) if words[at].startswith("-device") and "ufs-lu" in words[at + 1]}
            return " ".join(map(str, words)), disks
        for args, count in ((("s.img",), 1), (("s.img", "d.img"), 2), (("s.img", "d.img", "d.log"), 2)):
            line, disks = units(*args)
            self.assertEqual(disks, {"disk": "0", "data": "1"} if count == 2 else {"disk": "0"})
            self.assertIn("id=disk,format=raw,readonly=on,file=s.img", line)
            self.assertEqual(line.count("readonly=on"), 1)
            self.assertEqual("blklogwrites" in line, len(args) == 3)
            self.assertEqual(line.count("d.img"), count - 1)


@unittest.skipUnless(shutil.which("fsck_apfs") and shutil.which("hdiutil"), "needs macOS")
class Macos(Sequence):
    def test_compiler(self):
        """The step that cuts the power compiles the test with the clang of Xcode."""
        test = tool.Test(tool.load(self.out), Files(random.Random(0)))
        test.prepare()
        test.round(1)
        self.assertIsNone(test.check(1))

    @contextmanager
    def attach(self, image, *options):
        """Gives the device of the disk."""
        device = subprocess.check_output(["hdiutil", "attach", "-imagekey", "diskimage-class=CRawDiskImage", *options,
                                          image], text=True).split()[0]
        try:
            yield device
        finally:
            subprocess.run(["hdiutil", "detach", "-force", device], check=True)

    def test_volume(self):
        """macOS finds nothing wrong with the file system, and reads what was written."""
        for files in 0, 3000:
            root = tree(random.Random(files), files)
            del root.children["packed"]                     # made up, and nothing that can be unpacked
            image, place = self.out / f"{files}.img", self.out / f"{files}"
            blocks = apfs.container(64 * MIB // 4096, root, "Data", data_volume.identity(), data_volume.identity(), 1)
            with open(image, "xb") as disk:
                disk.truncate(64 * MIB)
                for at, data in blocks.items():
                    disk.seek(at * 4096)
                    disk.write(data)
            with self.attach(image, "-nomount") as device:
                check = subprocess.run(["fsck_apfs", "-n", device], capture_output=True, text=True)
            self.assertEqual(check.returncode, 0, check.stdout + check.stderr)
            self.assertNotRegex(check.stdout + check.stderr, "(?i)warning|error|corrupt|invalid", "fsck_apfs")
            with self.attach(image, "-readonly", "-nobrowse", "-mountpoint", place):
                self.compare(place, root)

    def compare(self, path, file):
        state = path.lstat()
        self.assertEqual((state.st_mode, state.st_mtime_ns), (file.mode, file.times[1]), path)
        if file.mode & apfs.KIND == apfs.DIRECTORY:
            self.assertEqual({entry.name for entry in path.iterdir()} - {".fseventsd"}, file.children.keys(), path)
            for name, child in file.children.items():
                self.compare(path / name, child)
        elif file.mode & apfs.KIND == apfs.LINK:
            self.assertEqual(path.readlink(), Path("a/b/c"))
        else:
            self.assertEqual(path.read_bytes(), file.data, path)
            for name, (_, data) in file.attributes.items():
                text = subprocess.check_output(["xattr", "-px", name, path], text=True)
                self.assertEqual(bytes.fromhex(text), data, (path, name))


if __name__ == "__main__":
    unittest.main()
