# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""A made-up fileset with the structure of the release and a made-up K2 kernel. Only the local LZFSE decoder is
replaced in the IPSW reader."""
from contextlib import nullcontext, redirect_stdout
from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO, StringIO
import json
from pathlib import Path
import plistlib
import re
from struct import pack, pack_into
import subprocess
import sys
import tempfile
from threading import Thread
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from build import CLANG, TRIPLE, UNIXNU
import hid_bindings as hid
import hid_fetch
import hid_target as target
import test_hid_bindings as made

METHODS = hid.read()
SLOTS = target.slots()
APPLE = 0xfffffe0007004000           # the base of the release, before UniXNU moves it
MOVE = target.LINK - APPLE
BASE = (min(METHODS.values()) & ~4095) - MOVE
EXTRA = (max(METHODS.values()) + 4096 & ~4095) - MOVE     # code that is not in the table
TEXT_SIZE = EXTRA + 4096 - BASE
CONST, CONST_SIZE = APPLE + 0x1000000, 0x4000
OWN, DERIVED = CONST + 16, CONST + 0x1010                 # the first slots of two class tables
META, DERIVED_META = APPLE + 0x4000000, APPLE + 0x4000100
NAME = BASE - 1024
CREATE, CREATE_COPY, GET, GET_DERIVED, DERIVED_C2, DERIVED_D1, DERIVED_D0, ELSEWHERE = range(EXTRA, EXTRA + 512, 64)
C2, D2 = (METHODS[name] - MOVE for name in (target.CONSTRUCTOR, target.DESTRUCTOR))
START, STOP = made.START, "__ZN11IOHIDDevice4stopEP9IOService"
GETTER, = (i for i, (name, _) in enumerate(SLOTS) if "12getMetaClassEv" in name)
RET = 0xd65f03c0


def address_in(register, at, to):
    pages = (to >> 12) - (at >> 12)
    return [0x90000000 | (pages & 3) << 29 | (pages >> 2 & 0x7ffff) << 5 | register,
            0x91000000 | (to & 4095) << 10 | register << 5 | register]


def branch(at, to, link=True):
    return (0x94000000 if link else 0x14000000) | (to - at >> 2 & 0x3ffffff)


def constructor(at, base, table):
    return [target.BTI, 0xd503237f, 0xa9bf7bfd, 0x910003fd, branch(at + 16, base), *address_in(16, at + 20, table - 16),
            *target.STORE, 0xa8c17bfd, 0xd65f0fff]


def registration(at, metaclass=META, size=0xd0):
    return [*address_in(0, at, metaclass), *address_in(1, at + 8, NAME), 0x90000002, 0xf9400042, 0x52800003 | size << 5,
            branch(at + 28, ELSEWHERE)]


def header(kind, commands):
    body = b"".join(commands)
    return pack("<8I", 0xfeedfacf, 0x100000c, 0xc0000002, kind, len(commands), len(body), 0, 0) + body


def segment(label, va, offset, size, prot=1, section=None, flags=0, skip=0):
    body = b""
    if section:
        body = pack("<16s16sQQ8I", section, label, va + skip, size - skip, offset + skip, 2, 0, 0, flags, 0, 0, 0)
    return pack("<II16s4Q4I", 0x19, 72 + len(body), label, va, size, offset, size, prot, prot, bool(body), 0) + body


def entry(name):
    text = name.encode() + b"\0"
    text += bytes(-len(text) % 8)
    return pack("<IIQQII", 0x80000035, 32 + len(text), BASE - 4096, 4096, 32, 0) + text


class Release:
    """IOHIDDevice, one class derived from it and the code around them, as the compiler writes them."""

    def __init__(self):
        self.name = b"IOHIDDevice"
        self.code = {METHODS[name] - MOVE: [target.BTI, RET] for name in METHODS}
        self.code |= {
            C2: constructor(C2, ELSEWHERE, OWN), D2: [target.BTI, branch(D2 + 4, ELSEWHERE, False)],
            CREATE: registration(CREATE), GET: [target.BTI, *address_in(0, GET + 4, META), RET],
            GET_DERIVED: [target.BTI, *address_in(0, GET_DERIVED + 4, DERIVED_META), RET],
            DERIVED_C2: constructor(DERIVED_C2, C2, DERIVED),
            DERIVED_D1: [target.BTI, branch(DERIVED_D1 + 4, D2, False)],
            DERIVED_D0: [target.BTI, 0xd503237f, 0xaa0003f3, branch(DERIVED_D0 + 12, D2), branch(DERIVED_D0 + 16, GET)]}
        own = [METHODS[method] - MOVE if method else APPLE + 0x3000000 + 8 * i for i, (_, method) in enumerate(SLOTS)]
        own[GETTER] = GET
        derived = [DERIVED_D1, DERIVED_D0, *own[2:]]
        derived[GETTER] = GET_DERIVED
        keys = [target.discriminator(name) for name, _ in SLOTS]
        self.tables = {OWN: [list(row) for row in zip(own, keys)], DERIVED: [list(row) for row in zip(derived, keys)]}

    def slot(self, name, table=OWN):
        return next(row for row, (_, method) in zip(self.tables[table], SLOTS) if method == name)

    def build(self, names=(target.FAMILY,), execute=5, flags=0x80000000, sections=(b"__text", b"__const")):
        text, const = bytearray(TEXT_SIZE), bytearray(CONST_SIZE)
        for at, words in self.code.items():
            pack_into(f"<{len(words)}I", text, at - BASE, *words)
        sites = [(table - CONST + 8 * i, row) for table, rows in sorted(self.tables.items())
                 for i, row in enumerate(rows)]
        for n, (site, (to, key)) in enumerate(sites):
            step = (sites[n + 1][0] - site) // 4 if n + 1 < len(sites) else 0
            pack_into("<Q", const, site, 1 << 63 | step << 51 | 1 << 48 | key << 32 | to - APPLE)
        info = plistlib.dumps({"_PrelinkInfoDictionary": []})
        at = 0x2000 + TEXT_SIZE
        chains = pack("<7I", 0, 28, 0, 0, 0, 1, 0) + pack("<4I", 3, 0, 16, 0)
        chains += pack("<IHHQIHH", 24, 0x4000, 8, CONST - APPLE, 0, 1, sites[0][0])
        root = header(12, [
            segment(b"__TEXT", APPLE, 0, 4096), segment(b"__DATA_CONST", CONST, at, CONST_SIZE),
            segment(b"__PRELINK_INFO", META + 0x100000, at + CONST_SIZE, 4096),
            pack("<4I", 0x80000034, 16, at + CONST_SIZE + 4096, len(chains)), *map(entry, names)])
        # File offsets of an embedded Mach-O are relative to the start of the fileset.
        child = header(11, [
            segment(b"__TEXT", BASE - 4096, 4096, 4096, 1, b"__cstring", 2, 3072),
            segment(b"__TEXT_EXEC", BASE, 0x2000, TEXT_SIZE, execute, sections[0], flags),
            segment(b"__DATA_CONST", CONST, at, CONST_SIZE, 3, sections[1])])
        return (root.ljust(4096, b"\0") + child.ljust(3072, b"\0") + self.name.ljust(1024, b"\0") + text + const
                + info.ljust(4096, b"\0") + chains)


def states(data, expected=None):
    """The methods that are not confirmed."""
    return {name: state for state, name, *_ in target.judge(expected or METHODS, target.identify(data))
            if state != "confirmed"}


def executable(methods, base=target.LINK):
    image = made.Image(methods)
    strings, table = bytearray(b"\0"), bytearray()
    for name, va in image.symbols.items():
        table += pack("<IBBHQ", len(strings), 15, 2 if name == "_vm_kernel_slide" else 1, 0, va)
        strings += name.encode() + b"\0"
    link = 3 * 4096
    commands = [segment(b"__TEXT", base, 0, 4096),
                segment(b"__TEXT_EXEC", made.KERNEL, 4096, 4096, 5, b"__text"),
                segment(b"__DATA", made.SLIDE & ~4095, 8192, 4096, 3, b"__data"),
                segment(b"__LINKEDIT", made.SLIDE + 4096, link, len(table + strings)),
                pack("<6I", 2, 24, link, len(table) // 16, link + len(table), len(strings))]
    return (header(2, commands).ljust(4096, b"\0") + image.code).ljust(link, b"\0") + table + strings


class PublicTable(unittest.TestCase):
    def test_slots(self):
        """Every method stands behind a declaration of the same function."""
        def function(name):
            const, rest = re.fullmatch(r"_ZN(K?)(.+)", name).groups()
            size = re.match(r"\d+", rest)[0]
            rest = rest[len(size) + int(size):]
            size = re.match(r"\d+", rest)
            return const, rest[:len(size[0]) + int(size[0])]

        self.assertEqual((len(SLOTS), len({name for name, _ in SLOTS})), (207, 207))
        methods = [(name, method) for name, method in SLOTS if method]
        self.assertEqual({method for _, method in methods} | {target.CONSTRUCTOR, target.DESTRUCTOR}, set(METHODS))
        for name, method in methods:
            self.assertEqual(function(name), function(method[1:]))

    def test_malformed_table(self):
        with tempfile.TemporaryDirectory() as scratch:
            path = Path(scratch) / "made.slots"
            path.write_text("# comment\n\n_declaration\n_declaration _method\n", "ascii")
            with patch.object(target, "SLOTS", path):
                self.assertEqual(target.slots.__wrapped__(), (("_declaration", None), ("_declaration", "_method")))
                path.write_text("_declaration _method more\n", "ascii")
                with self.assertRaisesRegex(target.Refused, "invalid class table"):
                    target.slots.__wrapped__()

    def test_discriminators(self):
        """The compiler signs with the same numbers."""
        names = [name for name, _ in SLOTS] + ["1234567", "12345678", "_ZTV15OSMetaClassBase"]
        source = ",".join(f'__builtin_ptrauth_string_discriminator("{name}")' for name in names)
        done = subprocess.run([*CLANG, "-target", TRIPLE, "-fptrauth-intrinsics", "-S", "-x", "c", "-", "-o", "-"],
                              input=f"const unsigned table[] = {{{source}}};", capture_output=True, text=True,
                              check=True)
        self.assertEqual([int(number) for number in re.findall(r"\.long\s+(\d+)", done.stdout)],
                         [target.discriminator(name) for name in names])
        # Two slots share a number, so that it only counts together with the position.
        numbers = [target.discriminator(name) for name, _ in SLOTS]
        self.assertEqual([i for i, number in enumerate(numbers) if numbers.count(number) > 1], [85, 174])


class LoadCommands(unittest.TestCase):
    """The bounds of image_at, one damaged header each. What passes all of them ends at the missing segments."""
    END = "invalid KernelCache image"

    def refuse(self, message, data, at=0, kind=12):
        with self.subTest(message=message, data=data), self.assertRaisesRegex(target.Refused, message):
            target.image_at(data, at, kind)

    @staticmethod
    def header(*commands, count=None, size=None, kind=12):
        body = b"".join(commands)
        return pack("<8I", 0xfeedfacf, 0x100000c, 0xc0000002, kind, len(commands) if count is None else count,
                    len(body) if size is None else size, 0, 0) + body

    def test_header(self):
        empty = self.header()
        self.refuse(self.END, empty)
        for data, at in ((empty[:-1], 0), (empty, 1), (empty, -32), (b"", 0)):
            self.refuse("missing Mach-O header", data, at)
        for at, value in ((0, 0xfeedface), (4, 0x1000007), (12, 11)):
            data = bytearray(empty)
            pack_into("<I", data, at, value)
            self.refuse("wrong ARM64", bytes(data))

    def test_size_of_all_commands(self):
        command = pack("<II", 2, 8)
        self.refuse(self.END, self.header(command))
        self.refuse("command count or size", self.header(command, count=2))
        self.refuse("command count or size", self.header(command, size=16))
        self.refuse("command count or size", self.header(command)[:-4])
        self.refuse("inconsistent", self.header(command, command, count=1))

    def test_size_of_one_command(self):
        self.refuse("truncated", self.header(pack("<IIQ", 2, 16, 0), count=2))
        for length in (0, 4, 12, 24):
            self.refuse("invalid load command size", self.header(pack("<IIQ", 2, length, 0)) + bytes(16))

    def test_fileset_entry(self):
        def command(name=b"name\0\0\0\0", name_at=32, length=None):
            return pack("<IIQQII", 0x80000035, length or 32 + len(name), BASE, 4096, name_at, 0) + name

        self.refuse(self.END, self.header(command()))
        self.refuse("invalid fileset entry", self.header(command(), kind=11), kind=11)
        self.refuse("invalid fileset entry", self.header(command(b"", length=24), size=24))
        for bad in (command(b""), command(bytes(8)), command(b"endless!"), command(name_at=24), command(name_at=40)):
            self.refuse("invalid fileset name", self.header(bad) + bytes(8))
        self.refuse("ambiguous fileset entry", self.header(command(), command()))

    def test_segment(self):
        self.refuse("invalid segment or section count", self.header(pack("<II", 0x19, 8)))
        for length, sections in ((72, 1), (152, 0), (152, 2)):
            command = bytearray(length)
            pack_into("<II", command, 0, 0x19, length)
            pack_into("<I", command, 64, sections)
            self.refuse("invalid segment or section count", self.header(command))


class Target(unittest.TestCase):
    def setUp(self):
        self.release = Release()

    def refuse(self, message, **options):
        with self.assertRaisesRegex(target.Refused, message):
            target.identify(self.release.build(**options))

    def damage(self, message, *changes):
        """Change fields of the built fileset."""
        data = bytearray(self.release.build())
        for layout, at, value in changes:
            pack_into(layout, data, at, value)
        with self.subTest(changes=changes), self.assertRaisesRegex(target.Refused, message):
            target.identify(data)

    def test_every_method(self):
        found = target.identify(self.release.build())
        self.assertEqual({name: address for name, (address, _) in found.items()},
                         {**METHODS, hid.METACLASS: META + MOVE})
        self.assertEqual(found[START][1], "slot 86")
        self.assertEqual(sum(evidence.startswith("slot ") for _, evidence in found.values()), 49)

    def test_table_moves_with_the_fileset(self):
        """The table holds the addresses after UniXNU moved the fileset to the base that it links XNU at."""
        script = (UNIXNU / "scripts/build-xnu-4k-baseline.sh").read_text("utf8")
        self.assertEqual(set(re.findall(r"ARM64_LINK_ADDR=(\w+)", script)), {f"{target.LINK:#x}"})
        with patch.object(sys, "path", [str(UNIXNU / "kits/XnuPrelink"), *sys.path]):
            from fileset_emit import rebase_collection
        data = self.release.build()
        moved, slide, _ = rebase_collection(target.Image(data), target.LINK)
        self.assertEqual((slide, moved.base), (MOVE, target.LINK))
        self.assertEqual(target.identify(moved.data), target.identify(data))

    def test_every_wrong_address_and_swap(self):
        found = target.identify(self.release.build())

        def wrong(expected):
            return {(state, name) for state, name, *_ in target.judge(expected, found) if state != "confirmed"}

        names = list(METHODS)
        self.assertEqual(wrong(METHODS), set())
        for index, name in enumerate(names):
            self.assertEqual(wrong({**METHODS, name: METHODS[name] + 4}), {("mismatch", name)})
            for other in names[index + 1:]:
                self.assertEqual(wrong({**METHODS, name: METHODS[other], other: METHODS[name]}),
                                 {("mismatch", name), ("mismatch", other)})
        for bad in ({name: METHODS[name] for name in names[1:]}, {**METHODS, "_more": 4}):
            with self.assertRaisesRegex(target.Refused, "disagree"):
                wrong(bad)
        other = {"_other" if name == START else name: address for name, address in METHODS.items()}
        with self.assertRaisesRegex(target.Refused, "disagree"):
            wrong(other)
        # Both files without the same method agree with each other, but not with the 51 thunks of the digitizer.
        fewer = tuple((name, None if method == START else method) for name, method in SLOTS)
        with patch.object(target, "slots", return_value=fewer):
            with self.assertRaisesRegex(target.Refused, "disagree"):
                wrong({name: address for name, address in METHODS.items() if name != START})

    def test_pointers_of_the_class_table(self):
        start, stop = self.release.slot(START), self.release.slot(STOP)
        start[0], stop[0] = stop[0], start[0]
        self.assertEqual(states(self.release.build()), {START: "mismatch", STOP: "mismatch"})
        start[1], stop[1] = stop[1], start[1]
        self.refuse("class table")      # the methods are right again, but not in their slots
        for index in (0, 85, 174, 206):
            self.release = Release()
            self.release.tables[OWN][index][1] ^= 1
            self.refuse("class table")
        for address in (BASE - 4, EXTRA + 4096, METHODS[START] - MOVE + 2):
            self.release = Release()
            self.release.slot(START)[0] = address
            self.refuse("outside the code|misaligned")
        self.release = Release()
        self.release.slot(START)[0] = BASE      # the first instruction is inside
        self.assertEqual(states(self.release.build()), {START: "mismatch"})

    def test_class_identity(self):
        for name in (b"IOHIDDevicf", b"IOHIDDevice2", b""):
            self.release.name = name
            self.refuse("registration")
        self.release = Release()
        self.release.code[CREATE] = registration(CREATE, size=0xd8)
        self.refuse("0xd8 bytes")
        self.release.code[CREATE] = registration(CREATE, DERIVED_META + 8)
        self.refuse("class table")
        self.release = Release()
        self.release.code[CREATE_COPY] = registration(CREATE_COPY)
        self.refuse("registration")
        self.release = Release()
        self.release.code[GET][-1] = target.BTI
        self.refuse("class table")
        self.release = Release()
        self.release.tables[DERIVED][GETTER][0] = GET
        self.refuse("class table")

    def test_constructor(self):
        name = target.CONSTRUCTOR
        for at, code, state in (
                (C2, [target.BTI, RET], "unconfirmed"), (C2, constructor(C2, ELSEWHERE, OWN + 8), "unconfirmed"),
                (ELSEWHERE, constructor(ELSEWHERE, C2, OWN), "unconfirmed"),       # two candidates
                (DERIVED_C2, constructor(DERIVED_C2, D2, DERIVED), "unconfirmed"),
                (DERIVED_C2, [target.BTI, RET], "unconfirmed")):
            self.release = Release()
            self.release.code[at] = code
            self.assertEqual(states(self.release.build()), {name: state})
        self.release = Release()
        self.release.code |= {ELSEWHERE: constructor(ELSEWHERE, GET, OWN),
                              CREATE_COPY: constructor(CREATE_COPY, ELSEWHERE, DERIVED)}
        self.assertEqual(states(self.release.build()), {name: "unconfirmed"})
        self.release = Release()
        self.release.code |= {C2: [target.BTI, RET], ELSEWHERE: constructor(ELSEWHERE, GET, OWN),
                              DERIVED_C2: constructor(DERIVED_C2, ELSEWHERE, DERIVED)}
        self.assertEqual(states(self.release.build()), {name: "mismatch"})

    def test_destructor(self):
        name = target.DESTRUCTOR
        other = [target.BTI, branch(DERIVED_D1 + 4, C2, False)]
        self.release.code[DERIVED_D1] = other
        self.assertEqual(states(self.release.build()), {name: "unconfirmed"})
        self.release.code[DERIVED_D0] = [target.BTI, branch(DERIVED_D0 + 4, C2)]
        self.assertEqual(states(self.release.build()), {name: "mismatch"})
        self.release.code |= {at: [target.BTI, RET] for at in (DERIVED_D1, DERIVED_D0)}
        self.assertEqual(states(self.release.build()), {name: "unconfirmed"})
        self.release = Release()
        del self.release.tables[DERIVED]
        self.assertEqual(states(self.release.build()), {name: "unconfirmed", target.CONSTRUCTOR: "unconfirmed"})

    def test_wrong_or_absent_family(self):
        for options, message in ((dict(names=("com.apple.kernel",)), "missing fileset"),
                                 (dict(names=(target.FAMILY,) * 2), "ambiguous fileset"),
                                 (dict(names=(target.FAMILY, "another")), "ambiguous IOHIDFamily"),
                                 (dict(execute=1), "executable"), (dict(flags=0), "executable"),
                                 (dict(sections=(b"__other", b"__const")), "sections"),
                                 (dict(sections=(b"__text", b"__other")), "sections")):
            with self.subTest(options=options):
                self.refuse(message, **options)

    def test_position_of_the_family(self):
        place = self.release.build().index(pack("<I", 0x80000035)) + 8      # address, then offset in the file
        self.damage("ambiguous IOHIDFamily file offset", ("<Q", place + 8, 0))
        self.damage("header address mismatch", ("<Q", place, BASE))
        text = 4096 + 32            # the first segment of the component
        self.damage("header address mismatch", ("<Q", text + 48, 31))
        data = bytearray(self.release.build())
        pack_into("<Q", data, text + 48, 32)    # the header fits, but not the name of the class
        with self.assertRaisesRegex(ValueError, "Unbacked address"):
            target.identify(data)
        code = text + 152 + 72      # the section in the second one
        self.damage("no executable code", ("<Q", code + 40, TEXT_SIZE - 2))
        self.damage("no executable code", ("<Q", code + 32, BASE + 2), ("<Q", code + 40, TEXT_SIZE - 4))

    def test_truncated_and_malformed_files(self):
        original = self.release.build()
        chains, _ = target.Image(original).command(0x80000034)
        for at in (12, 16, 20, 36, 4096 + 16, 4096 + 36, chains + 4, chains + 8):
            data = bytearray(original)
            pack_into("<I", data, at, 0xffffffff)
            with self.subTest(offset=at), self.assertRaises(target.Refused):
                target.identify(data)
        for size in (0, 30, 4097, 0x2000, len(original) - 24):
            with self.subTest(size=size), self.assertRaises(target.Refused):
                target.identify(original[:size])


class Offline(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.work, self.apple = root / "work", root / "apple"
        (self.work / "kernel").mkdir(parents=True)
        (self.apple / "private").mkdir(parents=True)
        self.stage(executable(METHODS))
        config, groups = target.inputs.inventory()
        self.config = config
        item, = [entry for entry in groups["apple"] if entry.name == "KernelCache"]
        self.member = self.apple / "private" / item.filename
        self.payload = b"synthetic"
        der = b"\x16\x04IM4P\x16\x04krnl\x16\x00\x04" + bytes([len(self.payload)]) + self.payload
        raw = b"\x30" + bytes([len(der)]) + der
        self.member.write_bytes(raw)
        self.items = [replace(item, expected_sha256=sha256(raw).hexdigest())]
        self.enterContext(patch.object(target.inputs, "inventory", return_value=(config, {"apple": self.items})))
        self.manifest = {"ProductVersion": config["version"], "ProductBuildVersion": config["build"],
                         "SupportedProductTypes": [config["product"]], "BuildIdentities": [{
                             "Info": {"DeviceClass": config["device_class"], "RestoreBehavior": "Erase"},
                             "ApChipID": hex(config["chip_id"]), "ApBoardID": hex(config["board_id"]),
                             "Manifest": {"KernelCache": {"Info": {"Path": "private/" + item.filename}}}}]}
        self.write_manifest()
        self.release = Release()
        self.caches, self.lines = [], []
        self.log = self.lines.append
        self.enterContext(patch.object(target.ipsw, "Ipsw", side_effect=AssertionError("archive reader")))
        self.enterContext(patch.object(target.ipsw, "RangeFile", side_effect=AssertionError("network")))
        self.enterContext(patch.object(target.ipsw.platform, "system", return_value="Linux"))
        self.enterContext(patch.object(target.ipsw, "lzfse", return_value="test-lzfse"))
        # The made-up collection takes the place of the one that board.toml pins.
        board = target.tomllib.loads((target.ROOT / "board.toml").read_text("utf8"))
        pin = board["kernel"]["prelink"]["kernelcache_sha256"]
        self.enterContext(patch.object(target.ipsw, "sha256_file", return_value=pin))
        self.decoder = self.enterContext(patch.object(target.ipsw.subprocess, "run", side_effect=self.decode))

    def stage(self, data, **changes):
        digest = sha256(data).hexdigest()
        stage = dict(mode="native-only", format="MH_EXECUTE", prelink_skipped=True, kernelcache_kexts_added=False,
                     candidate_bytes=len(data), candidate_sha256=digest, native_sha256=digest)
        stage.update(changes)
        (self.work / "kernel/kernel.macho").write_bytes(data)
        (self.work / "kernel/kernel.json").write_text(json.dumps(stage), "utf8")

    def write_manifest(self):
        (self.apple / "BuildManifest.plist").write_bytes(plistlib.dumps(self.manifest))

    def decode(self, command, **kwargs):
        tool, option, src, packed, dst, raw = command
        self.assertEqual((tool, option, src, dst), ("test-lzfse", "-decode", "-i", "-o"))
        self.assertEqual(packed.read_bytes(), self.payload)
        self.assertEqual(packed.parent, raw.parent)
        self.assertEqual(list(raw.parent.iterdir()), [packed])
        self.caches.append(raw.parent)
        raw.write_bytes(self.release.build())
        return SimpleNamespace(returncode=0)

    def test_cli_and_fresh_directories(self):
        stale = self.apple / "kernelcache.decompressed"
        stale.write_bytes(b"unrelated")
        args = ["tool", "--work", str(self.work), "--apple", str(self.apple)]
        with patch.object(sys, "argv", args), redirect_stdout(StringIO()) as log:
            target.main()
            target.main()
        self.assertEqual(log.getvalue().count("51 linked HID thunks match"), 2)
        kernel = (self.work / "kernel/kernel.macho").read_bytes()
        self.assertIn(f"Native kernel: {len(kernel)} bytes, SHA-256 {sha256(kernel).hexdigest()}\n", log.getvalue())
        self.assertNotIn("private", log.getvalue())
        self.assertEqual(len(set(self.caches)), 2)
        self.assertFalse(any(path.exists() for path in self.caches))
        self.assertEqual(stale.read_bytes(), b"unrelated")

    def test_target_side_alone(self):
        """Without a kernel the report lists every method and does not claim the whole of K3."""
        with patch.object(sys, "argv", ["tool", "--apple", str(self.apple)]), redirect_stdout(StringIO()) as log:
            target.main()
        self.assertEqual(len(re.findall("^confirmed: __ZN", log.getvalue(), re.M)), 51)
        self.assertIn("51 confirmed, 0 unconfirmed, 0 mismatch", log.getvalue())
        self.assertIn("no kernel was checked", log.getvalue())
        self.assertNotIn("match\n", log.getvalue().replace("mismatch\n", ""))
        self.release = Release()
        self.release.slot(START)[0] += 8
        del self.release.tables[DERIVED]
        with self.assertRaises(target.Refused) as failure:
            target.verify(self.apple, log=self.log)
        self.assertEqual(sorted(re.findall(r"(\w+) (__ZN\w+)", str(failure.exception))), [
            ("mismatch", START), ("unconfirmed", target.CONSTRUCTOR), ("unconfirmed", target.DESTRUCTOR)])
        self.assertIn("48 confirmed, 2 unconfirmed, 1 mismatch", self.lines[-1])

    def test_kernel_at_another_base(self):
        self.stage(executable(METHODS, APPLE))
        with self.assertRaisesRegex(target.Refused, "not linked at 0xfffffff007004000"):
            target.verify(self.apple, self.work, log=self.log)
        self.decoder.assert_not_called()

    def test_research_kernel_is_not_the_target(self):
        """The release also lists a research kernel for this board. The pinned one is used."""
        research = deepcopy(self.manifest["BuildIdentities"][0])
        research["Info"] |= {"Variant": "Research Customer Erase Install (IPSW)",
                             "VariantContents": {"InstalledKernelCache": "Research"}}
        research["Manifest"]["KernelCache"]["Info"]["Path"] = "private/kernelcache.research.v57"
        self.manifest["BuildIdentities"].insert(0, research)
        self.write_manifest()
        self.assertEqual(target.verify(self.apple, self.work, log=self.log), 51)
        research["Info"]["Variant"] = "Customer Erase Install (IPSW)"
        self.write_manifest()
        with self.assertRaisesRegex(target.Refused, "ambiguous-component"):
            target.verify(self.apple, self.work, log=self.log)

    def test_version_and_ambiguous_identity(self):
        with patch.dict(self.manifest, ProductBuildVersion="other"):
            self.write_manifest()
            with self.assertRaisesRegex(ValueError, "wrong-version"):
                target.verify(self.apple, self.work, log=self.log)
        other = deepcopy(self.manifest["BuildIdentities"][0])
        other["Manifest"]["KernelCache"]["Info"]["Path"] = "other/" + self.member.name
        self.manifest["BuildIdentities"].append(other)
        self.write_manifest()
        with self.assertRaisesRegex(ValueError, "ambiguous-component"):
            target.verify(self.apple, self.work, log=self.log)
        with patch.dict(self.config, build="another"):
            with self.assertRaisesRegex(ValueError, "24A446"):
                target.verify(self.apple, self.work, log=self.log)
        self.decoder.assert_not_called()

    def test_raw_pin_before_decode(self):
        self.member.write_bytes(b"other")
        with self.assertRaisesRegex(ValueError, "sha256-mismatch"):
            target.verify(self.apple, self.work, log=self.log)
        # Even a successful earlier F3 check cannot vouch for subsequently substituted bytes.
        with patch.object(target.inputs, "check_apple", return_value="verified"):
            with self.assertRaisesRegex(ValueError, "SHA-256 changed"):
                target.verify(self.apple, self.work, log=self.log)
        self.decoder.assert_not_called()

    def test_one_pinned_member(self):
        item, = self.items
        for items in ([], [item, item], [replace(item, expected_sha256=None)], [replace(item, name="DeviceTree")]):
            self.items[:] = items
            with self.subTest(items=len(items)), self.assertRaisesRegex(target.Refused, "missing or unpinned"):
                target.verify(self.apple, self.work, log=self.log)
        self.decoder.assert_not_called()

    def test_scratch_folder_outside_the_repository(self):
        for folder in (target.ROOT, target.ROOT / "build"):
            with patch.object(target.tempfile, "TemporaryDirectory", return_value=nullcontext(str(folder))):
                with self.assertRaisesRegex(target.Refused, "outside the repository"):
                    target.verify(self.apple, self.work, log=self.log)
        self.decoder.assert_not_called()

    def test_commands(self):
        """Both files start as programs and fail with a message and no traceback."""
        for name, args, message in (("hid_target", ["--apple", self.work], "K3: BuildManifest.plist: missing-manifest"),
                                    ("hid_fetch", [target.ROOT / "new"], "K3: select a folder outside the repository")):
            # setUp replaced run() of the module that both share.
            program = subprocess.Popen([sys.executable, target.ROOT / f"tools/{name}.py", *args], text=True,
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.assertEqual((*program.communicate(), program.returncode), ("", message + "\n", 1))

    def test_decoder_failure_is_private_and_cleans_up(self):
        def broken(command, **kwargs):
            self.caches.append(command[-1].parent)
            return SimpleNamespace(returncode=1, stderr="private decoder diagnostic")

        self.decoder.side_effect = broken
        with self.assertRaisesRegex(ValueError, "decompression failed") as failure:
            target.verify(self.apple, self.work, log=self.log)
        self.assertNotIn("private", str(failure.exception))
        self.assertFalse(self.caches[0].exists())

    def test_refuse_wrong_stage_before_decode(self):
        native = executable(METHODS)
        for bad in (dict(mode="prelinked"), dict(candidate_bytes=1), dict(candidate_sha256="0" * 64),
                    dict(native_sha256="1" * 64), dict(prelink_skipped=False)):
            self.stage(native, **bad)
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "native-only"):
                target.verify(self.apple, self.work, log=self.log)
        self.stage(native[:8] + bytes(4) + native[12:])
        with self.assertRaisesRegex(ValueError, "arm64e"):
            target.verify(self.apple, self.work, log=self.log)
        self.decoder.assert_not_called()

    def test_reject_linked_thunk_with_wrong_destination(self):
        self.stage(executable({**METHODS, made.START: METHODS[made.START] + 4}))
        with self.assertRaisesRegex(ValueError, made.START):
            target.verify(self.apple, self.work, log=self.log)
        self.assertFalse(self.caches[0].exists())


class Fetch(unittest.TestCase):
    """The two files out of an archive on a local server."""
    NAME = "kernelcache.release.v57"

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.config, groups = target.inputs.inventory()
        self.item, = (item for item in groups["apple"] if item.name == "KernelCache")
        self.raw = bytes(range(256)) * 64
        self.path, self.ranges, self.partial = self.NAME, [], True
        test = self

        class Archive(BaseHTTPRequestHandler):
            def do_HEAD(self):
                self.send_response(200)
                self.send_header("Content-Length", str(len(test.archive)))
                self.end_headers()

            def do_GET(self):
                first, last = map(int, re.fullmatch(r"bytes=(\d+)-(\d+)", self.headers["Range"]).groups())
                test.ranges.append((first, last))
                data = test.archive[first:last + 1]
                self.send_response(206 if test.partial else 403)
                self.send_header("Content-Range", f"bytes {first}-{last}/{len(test.archive)}")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        server = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), Archive))
        self.addCleanup(server.shutdown)
        Thread(target=server.serve_forever, kwargs=dict(poll_interval=0.01), daemon=True).start()
        self.url = f"http://127.0.0.1:{server.server_port}/made-up.ipsw"
        self.enterContext(patch.object(hid_fetch, "BLOCK", 4096))

    def fetch(self, folder="ipsw", members=None, **pin):
        """Run the command, and return its exit code and what it printed."""
        entry = {"Info": {"DeviceClass": self.config["device_class"]}, "ApChipID": hex(self.config["chip_id"]),
                 "ApBoardID": hex(self.config["board_id"]), "Manifest": {"KernelCache": {"Info": {"Path": self.path}}}}
        manifest = plistlib.dumps({
            "ProductVersion": self.config["version"], "ProductBuildVersion": self.config["build"],
            "SupportedProductTypes": [self.config["product"]], "BuildIdentities": [entry]})
        buffer = BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("root.dmg", bytes(1 << 20), zipfile.ZIP_STORED)
            for name, data in (members or {"BuildManifest.plist": manifest, self.path: self.raw}).items():
                archive.writestr(name, data)
            archive.writestr("other.dmg", bytes(1 << 20), zipfile.ZIP_STORED)
        self.archive = buffer.getvalue()
        item = replace(self.item, **{"expected_sha256": sha256(self.raw).hexdigest(), **pin})
        inventory = {**self.config, "url": self.url}, {"apple": [item]}
        with (patch.object(target.inputs, "inventory", return_value=inventory),
              patch.object(sys, "argv", ["tool", str(self.root / folder)]), redirect_stdout(StringIO()) as log):
            try:
                hid_fetch.main()
            except SystemExit as stop:
                return stop.code
        return log.getvalue()

    def test_only_two_files_are_read(self):
        text = self.fetch()
        digest = sha256(self.raw).hexdigest()
        self.assertEqual(text, f"{self.NAME}: {len(self.raw)} bytes, SHA-256 {digest} as pinned\n")
        self.assertEqual({path.name for path in (self.root / "ipsw").iterdir()}, {"BuildManifest.plist", self.NAME})
        self.assertEqual((self.root / "ipsw" / self.NAME).read_bytes(), self.raw)
        self.assertLess(sum(last - first + 1 for first, last in self.ranges), 1 << 17)
        self.assertEqual(self.fetch(), "K3: the folder exists already")

    def test_refuse_other_files(self):
        self.assertEqual(self.fetch("unpinned", expected_sha256=None), "K3: unpinned KernelCache")
        self.assertEqual(self.ranges, [])
        self.assertEqual(self.fetch(expected_sha256="0" * 64), "K3: KernelCache: sha256-mismatch")
        self.assertEqual([path.name for path in (self.root / "ipsw").iterdir()], ["BuildManifest.plist"])
        for n, (path, reason) in enumerate({"../" + self.NAME: "unsafe-path", "/" + self.NAME: "unsafe-path",
                                            "kernelcache.research.v57": "wrong-component"}.items()):
            self.path = path
            self.assertEqual(self.fetch(str(n)), "K3: KernelCache: " + reason)
        self.assertFalse((self.root / self.NAME).exists())

    def test_refuse_other_archives(self):
        self.assertEqual(self.fetch("1", {"another": b""}), "K3: BuildManifest.plist is not in the archive")
        self.assertEqual(self.fetch("2", {"BuildManifest.plist": b"text"}), "K3: BuildManifest.plist: invalid-manifest")
        self.partial = False
        self.assertRegex(self.fetch("3"), "^K3: IPSW bytes 0-0 failed: HTTP 403")
        self.partial = True
        with patch.object(hid_fetch, "LIMIT", len(self.raw) - 1):
            self.assertEqual(self.fetch("4"), f"K3: {self.NAME} is too large")
        with patch.object(hid_fetch, "LIMIT", len(self.raw)):
            self.assertIn("as pinned", self.fetch("5"))
        self.assertEqual(self.fetch(target.ROOT / "ipsw"), "K3: select a folder outside the repository")
        self.assertFalse((target.ROOT / "ipsw").exists())


if __name__ == "__main__":
    unittest.main()
