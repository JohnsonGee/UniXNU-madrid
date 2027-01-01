# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Test scripts/prelink_pairs.py with the made-up kernels of prelink_fixture.py, and the form of the real table."""
from copy import deepcopy
from hashlib import sha256
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch

from prelink_fixture import (ALPHA, KIT, MATCHER_VERSION, NEW_FUNCTION, OLD_DATA, OLD_FUNCTION, P, SYMBOLS, collection,
                             matcher_signature, native_kernel)
from build import ROOT

SECOND = OLD_FUNCTION + 0x10
CACHE, NATIVE, REFERENCE = collection(), native_kernel(), b"reference"


def setUpModule():
    """The script finds the kit in the build tree, into which UniXNU copies scripts/ and links kits/."""
    global SCRIPT, tool
    folder = tempfile.TemporaryDirectory()
    unittest.addModuleCleanup(folder.cleanup)
    SCRIPT = Path(folder.name) / "scripts/prelink_pairs.py"
    shutil.copytree(ROOT / "scripts", SCRIPT.parent)
    (SCRIPT.parents[1] / "kits").symlink_to(KIT.parent)
    spec = importlib.util.spec_from_file_location("prelink_pairs", SCRIPT)
    tool = importlib.util.module_from_spec(spec)
    with patch.object(sys, "path", sys.path[:]):
        spec.loader.exec_module(tool)


def table(*pairs, unconfirmed=()):
    return {"kernelcache_sha256": sha256(CACHE).hexdigest(),
            "pairs": [{"original": hex(address), "symbol": symbol, "evidence": []} for address, symbol in pairs],
            "unconfirmed": [{"original": hex(address), "note": ""} for address in unconfirmed]}


def automatic(functions=(), data=()):
    """What the kit leaves in .map.json. Every row is an address and the symbol that the matcher took for it."""
    rows = [{hex(address): {"native": hex(SYMBOLS[symbol][1]), "name": symbol, "how": how}
             for address, symbol, how in group} for group in (functions, data)]
    return {"inputs": {"kernelcache_sha256": sha256(CACHE).hexdigest(), "native_sha256": sha256(NATIVE).hexdigest(),
                       "entry": "com.apple.kernel"}, "matcher_version": MATCHER_VERSION,
            "matcher_signature": matcher_signature(), "reference_sha256": sha256(REFERENCE).hexdigest(),
            "functions": rows[0], "data": rows[1]}


class Review(unittest.TestCase):
    def test_added(self):
        pairs = automatic()
        lines = tool.review(pairs, table((OLD_FUNCTION, "_function"), (OLD_DATA, "_data")), CACHE, NATIVE)
        self.assertEqual(lines, [])   # nothing of the kit changed
        self.assertEqual(pairs["functions"],
                         {hex(OLD_FUNCTION): {"native": hex(NEW_FUNCTION), "name": "_function", "how": "reviewed"}})
        self.assertEqual(pairs["data"][hex(OLD_DATA)]["native"], hex(SYMBOLS["_data"][1]))

    def test_corrected(self):
        """A wrong automatic pair is replaced, and the address that held the right counterpart loses it."""
        pairs = automatic([(OLD_FUNCTION, "_second", "vtable"), (SECOND, "_function", "vtable")])
        lines = tool.review(pairs, table((OLD_FUNCTION, "_function")), CACHE, NATIVE)
        self.assertEqual(lines, [f"{OLD_FUNCTION:#x} changes from _second to _function", f"{SECOND:#x} loses _function"])
        self.assertEqual(list(pairs["functions"]), [hex(OLD_FUNCTION)])

    def test_kept(self):
        rows = [(OLD_FUNCTION, "_function", "string"), (SECOND, "_function", "pure-leaf"), (SECOND + 4, "_second", "x")]
        pairs = automatic(rows)
        self.assertEqual(tool.review(pairs, table((OLD_FUNCTION, "_function")), CACHE, NATIVE), [])
        self.assertEqual(len(pairs["functions"]), 3)

    def test_refused(self):
        good = OLD_FUNCTION, "_function"
        for rows, unconfirmed, message in (
                ([good, good], [], "is listed 2 times"),
                ([good, (OLD_FUNCTION, "_second")], [], "is listed 2 times"),
                ([good], [OLD_FUNCTION], "is listed 2 times"),
                ([(OLD_FUNCTION, "_functio")], [], "has 0 symbols _functio"),
                ([(OLD_FUNCTION, "_data")], [], "is function, but _data is __DATA"),
                ([(OLD_FUNCTION, "_inside")], [], "is function, but _inside is nothing"),
                ([(OLD_FUNCTION + 4, "_function")], [], "is nothing, but _function is function"),
                ([(OLD_FUNCTION + 4, "_inside")], [], "is nothing, but _inside is nothing"),
                ([(OLD_DATA, "_function")], [], "is __DATA, but _function is function"),
                ([(OLD_DATA, "_constant")], [], "is __DATA, but _constant is __TEXT"),
                ([(0x1000, "_data")], [], "is nothing, but _data is __DATA"),
                ([good, (SECOND, "_function")], [], "_function is the counterpart of another address too")):
            with self.subTest(rows=rows, unconfirmed=unconfirmed):
                pairs = automatic([(OLD_FUNCTION, "_second", "vtable")])
                before = deepcopy(pairs)
                with self.assertRaises(ValueError) as caught:
                    tool.review(pairs, table(*rows, unconfirmed=unconfirmed), CACHE, NATIVE)
                self.assertIn(message, str(caught.exception))
                self.assertEqual(pairs, before)

    def test_all_faults(self):
        """One run names everything that is wrong, since a run on macOS takes half an hour."""
        with self.assertRaises(ValueError) as caught:
            tool.review(automatic(), table((OLD_FUNCTION, "_gone"), (OLD_DATA, "_function")), CACHE, NATIVE)
        self.assertRegex(str(caught.exception), "(?s)_gone.*_function")

    def test_twice_in_the_kernel(self):
        """A static function may have the name of another one."""
        native = NATIVE.replace(b"_second\0", b"_functi\0")
        with self.assertRaisesRegex(ValueError, "has 2 symbols _functi"), \
                patch.object(tool.Image, "symbols", lambda image: {NEW_FUNCTION: ["_functi"], SECOND: ["_functi"]}):
            tool.review(automatic(), table((OLD_FUNCTION, "_functi")), CACHE, native)

    def test_other_kernelcache(self):
        with self.assertRaisesRegex(ValueError, "another kernelcache"):
            tool.review(automatic(), table((OLD_FUNCTION, "_function")), CACHE + b"\0", NATIVE)


class Run(unittest.TestCase):
    """The whole script, with the unchanged emit_prelink.py behind it."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.image, self.saved = self.folder / "kernel.macho", self.folder / "kernel.map.json"
        for name, data in (("native", NATIVE), ("cache", CACHE), ("reference", REFERENCE)):
            (self.folder / name).write_bytes(data)
        self.saved.write_text(json.dumps(automatic()), "utf8")

    def run_with(self, rows):
        table_file = SCRIPT.with_suffix(".json")
        table_file.write_text(json.dumps(rows), "utf8")
        return subprocess.run([sys.executable, "-B", SCRIPT, "--kernel", self.folder / "native", "--prelinked",
                               self.folder / "cache", "--slide=0", "--root", ALPHA, "--page-size", str(P),
                               "--fileset-reference", self.folder / "reference", "--output", self.image],
                              capture_output=True, text=True)

    def test_complete(self):
        before = self.saved.read_bytes()
        rows = table((OLD_FUNCTION, "_function"))
        done = self.run_with(rows)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("reviewed pairs: 1, automatic pairs changed: 0", done.stdout)
        self.assertTrue(self.image.is_file())
        self.assertEqual(self.saved.read_bytes(), before)   # no reviewed pair gets into the next run by this way
        record = json.loads(self.image.with_suffix(".json").read_text("utf8"))
        # UniXNU moves the map only if the record names this path.
        self.assertEqual(record["map"], str(self.saved.resolve()))
        self.assertEqual(record["reviewed_pairs_sha256"], sha256(json.dumps(rows).encode()).hexdigest())

    def test_gap(self):
        """An address without a pair still stops the prelink, and the record with the gaps is kept."""
        done = self.run_with(table((OLD_DATA, "_data"), unconfirmed=[OLD_FUNCTION]))
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("Incomplete pairing: 1 unresolved", done.stderr)
        self.assertFalse(self.image.exists())
        record = json.loads(self.image.with_suffix(".json").read_text("utf8"))
        self.assertIn(ALPHA, record["missing"])
        self.assertEqual(record["map"], str(self.saved.resolve()))

    def test_refused(self):
        done = self.run_with(table((OLD_FUNCTION, "_gone")))
        self.assertEqual(done.returncode, 1)
        self.assertIn("has 0 symbols _gone", done.stderr)
        self.assertEqual(sorted(path.name for path in self.folder.iterdir()),
                         ["cache", "kernel.map.json", "native", "reference"])

    def test_saved(self):
        """An earlier result counts only for the same files and the same kit."""
        fresh = {"functions": {}, "data": {}}
        with patch.object(tool, "match_images", return_value=fresh) as match:
            self.assertEqual(tool.automatic(CACHE, NATIVE, REFERENCE, self.saved), automatic())
            match.assert_not_called()
            for original, native, reference in ((CACHE + b"\0", NATIVE, REFERENCE), (CACHE, NATIVE + b"\0", REFERENCE),
                                                (CACHE, NATIVE, b"another")):
                self.saved.write_text(json.dumps(automatic()), "utf8")
                self.assertIs(tool.automatic(original, native, reference, self.saved), fresh)
                match.assert_called_with(original, native, reference_data=reference)
                self.assertEqual(json.loads(self.saved.read_text("utf8")), fresh)
            self.saved.write_text(json.dumps({**automatic(), "matcher_signature": "old"}), "utf8")
            self.assertIs(tool.automatic(CACHE, NATIVE, REFERENCE, self.saved), fresh)


class Table(unittest.TestCase):
    """The real table. Whether a pair is right was checked by hand, see docs/prelink-check.md."""

    def test_form(self):
        rows = json.loads((ROOT / "scripts/prelink_pairs.json").read_text("utf8"))
        board = tomllib.loads((ROOT / "board.toml").read_text("utf8"))["kernel"]["prelink"]
        self.assertEqual(rows["kernelcache_sha256"], board["kernelcache_sha256"])
        addresses = [row["original"] for row in rows["pairs"]]
        self.assertEqual(addresses, sorted(set(addresses)))
        self.assertEqual(len({row["symbol"] for row in rows["pairs"]}), len(addresses))
        self.assertTrue(all(row["evidence"] and all(row["evidence"]) for row in rows["pairs"]))
        self.assertTrue(all(row["note"] for row in rows["unconfirmed"]))
        # The kit has reviewed pairs of its own. An address in both would hide a contradiction.
        kit = json.loads((KIT / "fixtures/fileset-24A446-v57ap-symbols.json").read_text("utf8"))
        self.assertIn(rows["kernelcache_sha256"], kit["inputs"].values())
        reviewed = {row["original"] for group in ("functions", "data") for row in kit[group]}
        self.assertEqual(reviewed & {*addresses, *(row["original"] for row in rows["unconfirmed"])}, set())


if __name__ == "__main__":
    unittest.main()
