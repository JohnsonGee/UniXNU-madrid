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

from prelink_fixture import (ALPHA, BETA, GAMMA, KIT, KPI, MATCHER_VERSION, NEW_FUNCTION, OLD_DATA, OLD_FUNCTION, P,
                             SITE, SYMBOLS, TARGET, Image, collection, matcher_signature, native_kernel)
from build import ROOT

SECOND = OLD_FUNCTION + 0x10
CACHE, NATIVE, REFERENCE = collection(), native_kernel(), b"reference"
SOURCE = Image(CACHE, Image(CACHE).entries["com.apple.kernel"][1])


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


INPUTS = {"kernelcache_sha256": sha256(CACHE).hexdigest(), "entry": "com.apple.kernel"}


def table(*pairs, unconfirmed=(), group=None):
    """Every pair is an address, a symbol and, if need be, more fields of its row."""
    rows = {"inputs": INPUTS, "functions": [], "data": [],
            "unconfirmed": [{"original": hex(address), "note": ""} for address in unconfirmed]}
    for address, symbol, *more in pairs:
        row = {"original": hex(address), "native_symbol": symbol, "evidence": "", **(more[0] if more else {})}
        if (group or ("data" if address == OLD_DATA else "functions")) == "data":
            rows["data"].append(row)
        else:
            code = SOURCE.read(address, 8) if address >= OLD_FUNCTION else b""
            rows["functions"].append({"original_size": 8, "original_sha256": sha256(code).hexdigest(), **row})
    return rows


def automatic(functions=(), data=()):
    """What the kit leaves in .map.json. Every row is an address and the symbol that the matcher took for it."""
    rows = [{hex(address): {"native": hex(SYMBOLS[symbol][1]), "name": symbol, "how": how}
             for address, symbol, how in group} for group in (functions, data)]
    return {"inputs": {**INPUTS, "native_sha256": sha256(NATIVE).hexdigest()}, "matcher_version": MATCHER_VERSION,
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

    def refuse(self, pairs, rows, message):
        before = deepcopy(pairs)
        with self.assertRaises(ValueError) as caught:
            tool.review(pairs, rows, CACHE, NATIVE)
        self.assertIn(message, str(caught.exception))
        self.assertEqual(pairs, before)

    def test_agreed(self):
        """The kit found the same, with one compiler or with both."""
        for more in ({}, {"automatic": "_second"}):
            pairs = automatic([(OLD_FUNCTION, "_function", "string"), (SECOND, "_function", "pure-leaf"),
                               (SECOND + 4, "_second", "call")])
            self.assertEqual(tool.review(pairs, table((OLD_FUNCTION, "_function", more)), CACHE, NATIVE), [])
            self.assertEqual(len(pairs["functions"]), 3)

    def test_corrected(self):
        """The kit took two functions for each other. The table has to name both mistakes."""
        pairs = automatic([(OLD_FUNCTION, "_second", "vtable"), (SECOND, "_function", "vtable")])
        first, second = (OLD_FUNCTION, "_function"), (SECOND, "_second")
        named = [(*first, {"automatic": "_second"}), (*second, {"automatic": "_function"})]
        self.refuse(pairs, table(first, named[1]), f"{OLD_FUNCTION:#x}: the kit took _second, the table has _function")
        self.refuse(pairs, table((*first, {"automatic": "_inside"}), named[1]), "the kit took _second, the table has")
        self.refuse(pairs, table((*first, {"automatic": "_gone"}), named[1]), "the kit took _second, the table has")
        self.refuse(pairs, table(named[0]),
                    f"{SECOND:#x}: the kit took _function, which the table has for {OLD_FUNCTION:#x}")
        self.assertEqual(tool.review(pairs, table(*named), CACHE, NATIVE),
                         [f"{OLD_FUNCTION:#x} changes from _second to _function",
                          f"{SECOND:#x} changes from _function to _second"])
        self.assertEqual([(key, pair["name"], pair["how"]) for key, pair in pairs["functions"].items()],
                         [(hex(OLD_FUNCTION), "_function", "reviewed"), (hex(SECOND), "_second", "reviewed")])

    def test_corrected_data(self):
        pairs = automatic(data=[(OLD_DATA, "_constant", "refs")])
        self.refuse(pairs, table((OLD_DATA, "_data")), f"{OLD_DATA:#x}: the kit took _constant, the table has _data")
        self.assertEqual(tool.review(pairs, table((OLD_DATA, "_data", {"automatic": "_constant"})), CACHE, NATIVE),
                         [f"{OLD_DATA:#x} changes from _constant to _data"])

    def test_copy(self):
        """Apple's linker kept a second copy of a function that the native kernel has once."""
        first, copy = (OLD_FUNCTION, "_function"), (SECOND, "_function", {"copy_of": hex(OLD_FUNCTION)})
        pairs = automatic([(SECOND, "_function", "call")])
        self.assertEqual(tool.review(pairs, table(first, copy), CACHE, NATIVE), [])
        self.assertEqual({pair["native"] for pair in pairs["functions"].values()}, {hex(NEW_FUNCTION)})
        self.assertEqual(len(pairs["functions"]), 2)
        for rows in ([copy], [(OLD_FUNCTION, "_second"), copy], [(*first, {"copy_of": hex(SECOND)}), copy],
                     [first, (*copy[:2], {"copy_of": hex(OLD_DATA)})]):
            with self.subTest(rows=rows):
                self.refuse(automatic(), table(*rows), "is no copy of")

    def test_refused(self):
        good = OLD_FUNCTION, "_function"
        for rows, unconfirmed, message in (
                ([good, good], [], "is listed 2 times"),
                ([good, (OLD_FUNCTION, "_second")], [], "is listed 2 times"),
                ([good], [OLD_FUNCTION], "is listed 2 times"),
                ([(OLD_FUNCTION, "_functio")], [], "has 0 symbols _functio"),
                ([(OLD_FUNCTION, "_data")], [], "is function, but _data is __DATA"),
                ([(OLD_FUNCTION, "_inside")], [], "is function, but _inside is nothing"),
                ([(OLD_FUNCTION + 4, "_function")], [], "is nothing, but is listed in functions"),
                ([(OLD_DATA, "_function")], [], "is __DATA, but _function is function"),
                ([(OLD_DATA, "_constant")], [], "is __DATA, but _constant is __TEXT"),
                ([(0x1000, "_data")], [], "is nothing, but is listed in functions"),
                ([(OLD_FUNCTION, "_function", {"original_sha256": "0" * 64})], [], "the function has other bytes"),
                ([(OLD_FUNCTION, "_function", {"original_size": 4})], [], "the function has other bytes"),
                ([good, (SECOND, "_function")], [],
                 f"{NEW_FUNCTION:#x} is the counterpart of {OLD_FUNCTION:#x} and {SECOND:#x}")):
            with self.subTest(rows=rows, unconfirmed=unconfirmed):
                self.refuse(automatic([(SECOND, "_second", "vtable")]), table(*rows, unconfirmed=unconfirmed), message)
        for address, symbol, place in ((OLD_FUNCTION, "_function", "function"), (OLD_FUNCTION + 4, "_inside", "nothing")):
            self.refuse(automatic(), table((address, symbol), group="data"), f"is {place}, but is listed in data")
        self.refuse(automatic(), {**table(), "functions": table((OLD_DATA, "_data"), group="data")["data"]},
                    "is __DATA, but is listed in functions")

    def test_reviewed_by_the_kit(self):
        """A second review of an address could contradict that of the kit without a word."""
        with patch.object(tool, "own_reviews", return_value={OLD_FUNCTION}) as reviews:
            self.refuse(automatic(), table((OLD_FUNCTION, "_function")), "has a review in the kit already")
            self.refuse(automatic(), table(unconfirmed=[OLD_FUNCTION]), "has a review in the kit already")
            self.assertEqual(tool.review(automatic(), table((SECOND, "_second")), CACHE, NATIVE), [])
            reviews.assert_called_with(INPUTS)
        self.assertEqual(tool.own_reviews(INPUTS), set())   # nobody reviewed the made-up kernel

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


class LeftOut(unittest.TestCase):
    def test_pointers(self):
        found = {hex(SITE): hex(TARGET)}
        self.assertEqual(tool.left_out(CACHE, [ALPHA, GAMMA, KPI]), found)
        self.assertEqual(tool.left_out(CACHE, [ALPHA, BETA, GAMMA, KPI]), {})
        self.assertEqual(tool.left_out(CACHE, [GAMMA, KPI]), {})   # alpha is not in the image

    def test_other_targets(self):
        """A pointer to the kernel has a pair or is a gap. One that leads to nothing is no better than one to beta."""
        nothing = OLD_FUNCTION - 14 * P + 0x3000   # after the headers of the components
        tables = SITE + 3 * P   # the components share __LINKEDIT
        for target, expected in ((OLD_FUNCTION, {}), (OLD_DATA, {}), (SITE, {}), (TARGET, {}),
                                 *((address, {hex(SITE): hex(address)}) for address in (nothing, tables, 0x1000))):
            with self.subTest(target=hex(target)), \
                    patch.object(tool.Image, "fixups", lambda image: {SITE: (target, 0, None, None, None)}):
                self.assertEqual(tool.left_out(CACHE, [ALPHA, BETA, GAMMA]), expected)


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
        self.assertIn("reviewed pairs: 1, automatic pairs corrected: 0", done.stdout)
        self.assertTrue(self.image.is_file())
        self.assertEqual(self.saved.read_bytes(), before)   # no reviewed pair gets into the next run by this way
        record = json.loads(self.image.with_suffix(".json").read_text("utf8"))
        # UniXNU moves the map only if the record names this path.
        self.assertEqual(record["map"], str(self.saved.resolve()))
        self.assertEqual(record["reviewed_pairs_sha256"], sha256(json.dumps(rows).encode()).hexdigest())
        self.assertEqual(record["left_out"], {hex(SITE): hex(TARGET)})
        self.assertEqual(record["reviewed_pairs_corrected"], [])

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
        self.assertEqual(rows["inputs"]["kernelcache_sha256"], board["kernelcache_sha256"])
        pairs = rows["functions"] + rows["data"]
        for group in ("functions", "data"):
            addresses = [row["original"] for row in rows[group]]
            self.assertEqual(addresses, sorted(set(addresses)))
        self.assertEqual(len({row["native_symbol"] for row in pairs if "copy_of" not in row}),
                         sum("copy_of" not in row for row in pairs))
        self.assertTrue(all(row["evidence"] and row.get("automatic") != row["native_symbol"] for row in pairs))
        self.assertTrue(all(len(row["original_sha256"]) == 64 for row in rows["functions"]))
        self.assertTrue(all(row["note"] for row in rows["unconfirmed"]))
        self.assertTrue(all(row["evidence"] and int(row["site"], 16) and int(row["target"], 16)
                            for row in rows["left_out"]))
        self.assertEqual(len({row["site"] for row in rows["left_out"]}), len(rows["left_out"]))

        # The same form as the reviews of the kit, and no address of them
        kit = json.loads((KIT / "fixtures/fileset-24A446-v57ap-symbols.json").read_text("utf8"))
        self.assertEqual(rows["inputs"], kit["inputs"])
        self.assertEqual(rows["kernel_uuid"], kit["kernel_uuid"])
        for group, more in (("functions", {"original_size", "original_sha256"}), ("data", set())):
            needed = {"original", "native_symbol", "evidence"} | more   # the clients are in the evidence here
            self.assertTrue(all(needed <= set(row) for row in rows[group] + kit[group]))
        reviews = tool.own_reviews(rows["inputs"])
        self.assertEqual(len(reviews), sum(len(kit[group]) for group in ("functions", "data", "sites")))
        self.assertIn(int(kit["sites"][0]["site"], 16), reviews)
        self.assertEqual(reviews & {int(row["original"], 16) for row in pairs + rows["unconfirmed"]}, set())


if __name__ == "__main__":
    unittest.main()
