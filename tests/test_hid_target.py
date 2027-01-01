# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Synthetic K2 executable and fileset. Only the local LZFSE decoder is replaced in the IPSW reader."""
from contextlib import redirect_stdout
from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
import plistlib
from struct import pack, pack_into
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import hid_bindings as hid
import hid_target as target
import test_hid_bindings as made

METHODS = hid.read()
BASE = min(METHODS.values()) & ~4095
SIZE = (max(METHODS.values()) - BASE + 4096) & ~4095
META = BASE + SIZE
ROWS = [(name, address, 15, 1) for name, address in METHODS.items()] + [(hid.METACLASS, META, 15, 2)]


def header(kind, commands):
    body = b"".join(commands)
    return pack("<8I", 0xfeedfacf, 0x100000c, 2, kind, len(commands), len(body), 0, 0) + body


def segment(label, va, offset, size, prot=1, section=None, flags=0):
    body = b""
    if section:
        body = pack("<16s16sQQ8I", section, label, va, size, offset, 2, 0, 0, flags, 0, 0, 0)
    return pack("<II16s4Q4I", 0x19, 72 + len(body), label, va, size, offset, size, prot, prot, bool(body), 0) + body


def symbols(offset, rows):
    strings, table = bytearray(b"\0"), bytearray()
    for name, address, kind, index in rows:
        table += pack("<IBBHQ", len(strings), kind, index, 0, address)
        strings += name.encode() + b"\0"
    return pack("<6I", 2, 24, offset, len(rows), offset + len(table), len(strings)), table + strings


def entry(name):
    text = name.encode() + b"\0"
    text += bytes(-len(text) % 8)
    return pack("<IIQQII", 0x80000035, 32 + len(text), BASE - 4096, 4096, 32, 0) + text


def fileset(rows=ROWS, names=(target.FAMILY,), tables=1, execute=5, flags=0x80000000):
    # File offsets of an embedded Mach-O are relative to the start of the fileset.
    link = 3 * 4096 + SIZE
    symtab, body = symbols(link, rows)
    commands = [
        segment(b"__TEXT", BASE - 4096, 4096, 4096),
        segment(b"__TEXT_EXEC", BASE, 8192, SIZE, execute, b"__text", flags),
        segment(b"__DATA", META, 8192 + SIZE, 4096, 3, b"__data"),
        segment(b"__LINKEDIT", META + 4096, link, len(body)),
    ]
    outer = header(12, [segment(b"__TEXT", BASE - 8192, 0, 4096), *map(entry, names)])
    child = header(11, commands + [symtab] * tables)
    return (outer.ljust(4096, b"\0") + child).ljust(link, b"\0") + body


def executable(methods):
    image = made.Image(methods)
    rows = [(name, va, 15, 2 if name == "_vm_kernel_slide" else 1) for name, va in image.symbols.items()]
    symtab, body = symbols(3 * 4096, rows)
    commands = [segment(b"__TEXT", made.KERNEL - 4096, 0, 4096),
                segment(b"__TEXT_EXEC", made.KERNEL, 4096, 4096, 5, b"__text"),
                segment(b"__DATA", made.SLIDE & ~4095, 8192, 4096, 3, b"__data"),
                segment(b"__LINKEDIT", made.SLIDE + 4096, 3 * 4096, len(body)), symtab]
    return (header(2, commands).ljust(4096, b"\0") + image.code).ljust(3 * 4096, b"\0") + body


class Symbols(unittest.TestCase):
    def test_named_definitions(self):
        extra = [("_other", BASE, 15, 1), (made.START, BASE, 14, 1)]
        self.assertEqual(target.definitions(fileset(extra + ROWS[::-1])), {**METHODS, hid.METACLASS: META})

    def test_every_address_checked_against_its_name(self):
        for index, (name, address, kind, section) in enumerate(ROWS[:-1]):
            rows = ROWS.copy()
            rows[index] = name, address ^ 4, kind, section
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "address mismatch: " + name):
                target.definitions(fileset(rows))

    def test_only_unique_public_definitions(self):
        for index in (0, -1):
            name, address, kind, section = ROWS[index]
            for other in (1, 3, 14, 0x1f, 0xef):  # undefined, absolute, local, private external, debug
                rows = ROWS.copy()
                rows[index] = name, address, other, section
                with self.subTest(flags=other), self.assertRaisesRegex(ValueError, "missing public.*" + name):
                    target.definitions(fileset(rows))
            for value in (address, address + 4):
                with self.assertRaisesRegex(ValueError, "ambiguous.*" + name):
                    target.definitions(fileset(ROWS + [(name, value, kind, section)]))

    def test_wrong_or_absent_family(self):
        for options, message in ((dict(names=("com.apple.kernel",)), "missing fileset"),
                                 (dict(names=(target.FAMILY,) * 2), "ambiguous fileset"),
                                 (dict(names=(target.FAMILY, "another")), "ambiguous IOHIDFamily"),
                                 (dict(tables=0), "symbol table missing"), (dict(tables=2), "ambiguous")):
            with self.subTest(options=options), self.assertRaisesRegex(ValueError, message):
                target.definitions(fileset(**options))

    def test_executable_and_section_bounds(self):
        for data in (fileset(execute=1), fileset(flags=0), fileset(flags=0x80000001)):
            with self.assertRaisesRegex(ValueError, "executable"):
                target.definitions(data)
        for index in (0, 2, 3):
            with self.assertRaisesRegex(ValueError, "section"):
                target.definitions(fileset([(*ROWS[0][:3], index), *ROWS[1:]]))
        with self.assertRaisesRegex(ValueError, "metaclass"):
            target.definitions(fileset([*ROWS[:-1], (hid.METACLASS, BASE, 15, 1)]))
        data = bytearray(fileset())
        child = target.Image(data, 4096)
        pack_into("<Q", data, child.segments[1]["command_offset"] + 48, 0)
        with self.assertRaisesRegex(ValueError, "executable"):
            target.definitions(data)

    def test_truncated_and_malformed_tables(self):
        original = fileset()
        symtab, _ = target.Image(original, 4096).command(2)
        for at in (12, 16, 20, 36, 4096 + 36, symtab + 8, symtab + 12, symtab + 16, symtab + 20):
            data = bytearray(original)
            pack_into("<I", data, at, 0xffffffff)
            with self.subTest(offset=at), self.assertRaises(ValueError):
                target.definitions(data)
        for data in (original[:30], original[:4097], original[:-1], original[:-1] + b"x"):
            with self.assertRaises(ValueError):
                target.definitions(data)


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
        self.caches = []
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
        raw.write_bytes(fileset())
        return SimpleNamespace(returncode=0)

    def test_cli_and_fresh_directories(self):
        stale = self.apple / "kernelcache.decompressed"
        stale.write_bytes(b"unrelated")
        args = ["tool", "--work", str(self.work), "--apple", str(self.apple)]
        with patch.object(sys, "argv", args), redirect_stdout(StringIO()) as log:
            target.main()
            target.main()
        self.assertEqual(log.getvalue().count("51 linked HID thunks match"), 2)
        self.assertNotIn("private", log.getvalue())
        self.assertEqual(len(set(self.caches)), 2)
        self.assertFalse(any(path.exists() for path in self.caches))
        self.assertEqual(stale.read_bytes(), b"unrelated")

    def test_version_and_ambiguous_identity(self):
        with patch.dict(self.manifest, ProductBuildVersion="other"):
            self.write_manifest()
            with self.assertRaisesRegex(ValueError, "wrong-version"):
                target.verify(self.work, self.apple)
        other = deepcopy(self.manifest["BuildIdentities"][0])
        other["Manifest"]["KernelCache"]["Info"]["Path"] = "other/" + self.member.name
        self.manifest["BuildIdentities"].append(other)
        self.write_manifest()
        with self.assertRaisesRegex(ValueError, "ambiguous-component"):
            target.verify(self.work, self.apple)
        with patch.dict(self.config, build="another"):
            with self.assertRaisesRegex(ValueError, "24A446"):
                target.verify(self.work, self.apple)
        self.decoder.assert_not_called()

    def test_raw_pin_before_decode(self):
        self.member.write_bytes(b"other")
        with self.assertRaisesRegex(ValueError, "sha256-mismatch"):
            target.verify(self.work, self.apple)
        # Even a successful earlier F3 check cannot vouch for subsequently substituted bytes.
        with patch.object(target.inputs, "check_apple", return_value="verified"):
            with self.assertRaisesRegex(ValueError, "SHA-256 changed"):
                target.verify(self.work, self.apple)
        self.items[0] = replace(self.items[0], expected_sha256=None)
        with self.assertRaisesRegex(ValueError, "unpinned"):
            target.verify(self.work, self.apple)
        self.decoder.assert_not_called()

    def test_decoder_failure_is_private_and_cleans_up(self):
        def broken(command, **kwargs):
            self.caches.append(command[-1].parent)
            return SimpleNamespace(returncode=1, stderr="private decoder diagnostic")

        self.decoder.side_effect = broken
        with self.assertRaisesRegex(ValueError, "decompression failed") as failure:
            target.verify(self.work, self.apple)
        self.assertNotIn("private", str(failure.exception))
        self.assertFalse(self.caches[0].exists())

    def test_refuse_wrong_stage_before_decode(self):
        native = executable(METHODS)
        for bad in (dict(mode="prelinked"), dict(candidate_bytes=1), dict(candidate_sha256="0" * 64),
                    dict(native_sha256="1" * 64), dict(prelink_skipped=False)):
            self.stage(native, **bad)
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "native-only"):
                target.verify(self.work, self.apple)
        self.stage(native[:8] + bytes(4) + native[12:])
        with self.assertRaisesRegex(ValueError, "arm64e"):
            target.verify(self.work, self.apple)
        self.decoder.assert_not_called()

    def test_reject_linked_thunk_with_wrong_destination(self):
        self.stage(executable({**METHODS, made.START: METHODS[made.START] + 4}))
        with self.assertRaisesRegex(ValueError, made.START):
            target.verify(self.work, self.apple)
        self.assertFalse(self.caches[0].exists())


if __name__ == "__main__":
    unittest.main()
