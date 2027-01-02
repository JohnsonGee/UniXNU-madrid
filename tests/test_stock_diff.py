# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""F2: synthetic merged trees and the public subset, without any stock input."""
from hashlib import sha256
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib
import unittest

import sequence   # finds the tools
import stock_diff as diff
from import_stock import Import
from tree import compile_dts

TOUCH, REAR, USB = "/soc/touch@1", "/soc/touch@2", "/soc/usb"
RULES = tomllib.loads(diff.SELECTION.read_text("utf8"))
SAMPLE = {**RULES, "given": ["soc"], "nodes": ["/soc/touch@*", USB]}
DTS = """\
/dts-v1/;
/ {
    __symbols__ { soc = "/soc"; };
    soc {
        #address-cells = <1>;
        #size-cells = <0>;
        clk: clock { phandle = <11>; #clock-cells = <1>; };
        rail: supply { phandle = <12>; regulator-min-microvolt = <1000000>; };
        other: backup { phandle = <0x12345678>; regulator-min-microvolt = <1000000>; };
        state: pins { active { drive-strength = <2>; }; };
        touch@1 {
            reg = <1>;
            goodix,max-x = <900>;
            goodix,max-y = <1300>;
            vdd-supply = <&rail>;
            clocks = <&clk 5>, <&clk 7>;
            pinctrl-0 = <&state>;
            firmware-name = "synthetic-only";
            status = "disabled";
        };
        touch@2 { reg = <2>; vdd-supply = <&rail>; };
        usb { compatible = "test,usb"; dma-coherent; };
    };
};
"""


def compile_sample(text):
    with tempfile.TemporaryDirectory() as folder:
        source = Path(folder) / "synthetic.dts"
        source.write_text(text, "ascii")
        return compile_dts(source)


class StockDiff(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.blob = compile_sample(DTS)
        cls.base = diff.Inventory(diff.StockTree(cls.blob), SAMPLE)
        cls.public = diff.public_tree(RULES)

    def setUp(self):
        self.tree = diff.StockTree(self.blob)

    def changes(self):
        candidate = diff.Inventory(self.tree, SAMPLE, allow_missing=True)
        return list(diff.differences(self.base, candidate))

    def test_same_and_renumbered(self):
        self.assertEqual(self.changes(), [])
        self.tree = diff.StockTree(compile_sample(DTS.replace("<11>", "<51>").replace("<12>", "<52>")))
        props = self.tree[TOUCH].properties
        props["reg"] = props.pop("reg")
        props["firmware-name"] = b"other\0"
        props["status"] = b"okay\0"
        props["proxy-supply"] = b"ignored"
        self.assertEqual(self.changes(), [])
        Import(diff.StockTree(self.blob), SAMPLE).compare(self.tree)

    def test_changed_added_missing(self):
        self.tree[TOUCH].properties["goodix,max-x"] = (990).to_bytes(4, "big")
        self.tree[REAR].properties["spi-max-frequency"] = (500000).to_bytes(4, "big")
        del self.tree[USB].properties["dma-coherent"]
        self.assertEqual(self.changes(), [f"{TOUCH}: changed goodix,max-x", f"{REAR}: added spi-max-frequency",
                                          f"{USB}: missing dma-coherent"])

    def test_missing_nodes_and_strict_import(self):
        del self.tree.nodes[REAR], self.tree.nodes[USB]
        self.assertEqual(self.changes(), [f"{REAR}: missing node", f"{USB}: missing node"])
        with self.assertRaisesRegex(ValueError, USB):
            Import(self.tree, SAMPLE)

    def test_added_node(self):
        self.tree = diff.StockTree(compile_sample(DTS.replace("usb {", "touch@3 { reg = <3>; }; usb {")))
        self.assertEqual(self.changes(), ["/soc/touch@3: added node"])

    def test_shared_rail_and_pin_child(self):
        self.tree["/soc/supply"].properties["regulator-min-microvolt"] = (1100000).to_bytes(4, "big")
        self.tree["/soc/pins/active"].properties["drive-strength"] = bytes(4)
        self.assertEqual(self.changes(), [
            f"/soc/pins/active: changed drive-strength (used by {TOUCH})",
            f"/soc/supply: changed regulator-min-microvolt (used by {TOUCH}, {REAR})"])

    def test_reference_target_and_order(self):
        props = self.tree[TOUCH].properties
        props["vdd-supply"] = self.tree["/soc/backup"].properties["phandle"]
        props["clocks"] = props["clocks"][8:] + props["clocks"][:8]
        self.assertEqual(self.changes(), [f"/soc/backup: added node (used by {TOUCH})",
                                          f"{TOUCH}: changed clocks", f"{TOUCH}: changed vdd-supply"])
        with self.assertRaisesRegex(ValueError, f"{TOUCH}: .*changed"):
            Import(diff.StockTree(self.blob), SAMPLE).compare(self.tree)

    def test_repeated_reference(self):
        self.tree[TOUCH].properties["clocks"] *= 2
        self.assertEqual(self.changes(), [f"{TOUCH}: duplicate reference in clocks"])
        self.base = diff.Inventory(self.tree, SAMPLE)
        self.assertEqual(self.changes(), [])  # Existing repetitions in the reference tree are legitimate.

    def test_broken_references(self):
        for key, raw in (("clocks", (1000).to_bytes(4, "big")), ("clocks", b"\0"), ("iommu-map", bytes(4))):
            with self.subTest(key=key, raw=raw), self.assertRaisesRegex(ValueError, f"{TOUCH}: .*{key}"):
                self.tree = diff.StockTree(self.blob)
                self.tree[TOUCH].properties[key] = raw
                self.changes()

    def test_duplicate_nodes_and_handles(self):
        with self.assertRaisesRegex(ValueError, f"two nodes {TOUCH}"):
            diff.StockTree(self.blob.replace(b"touch@2", b"touch@1"))
        with self.assertRaisesRegex(ValueError, "/soc/backup: phandle .* is taken"):
            diff.StockTree(self.blob.replace(bytes.fromhex("12345678"), (12).to_bytes(4, "big")))

    def test_version_source(self):
        pinned = {**SAMPLE, "sha256": sha256(self.blob).hexdigest(), "release": "synthetic-A"}
        self.assertEqual(diff.version(self.blob, pinned, None), "synthetic-A (SHA-256 verified)")
        with self.assertRaisesRegex(ValueError, "contradicts"):
            diff.version(self.blob, pinned, "synthetic-B")
        self.assertEqual(diff.version(self.public, pinned, None), "unknown (unverified)")
        self.assertEqual(diff.version(self.public, pinned, "synthetic-A"), "synthetic-A (unverified)")

    def command(self, blob, code, *, local_base=False):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "private name.dtb"
            path.write_bytes(blob)
            command = [sys.executable, diff.__file__, path, "--release", "synthetic"]
            if local_base:
                base = Path(folder) / "base.dtb"
                base.write_bytes(self.public)
                command += ["--base", base, "--base-release", "synthetic-base"]
            result = subprocess.run(command, cwd=folder, capture_output=True, text=True)
            self.assertEqual(path.read_bytes(), blob)
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, code, output)
        self.assertNotIn("private name", output)
        self.assertNotIn("Traceback", output)
        return output

    def test_public_baseline(self):
        output = self.command(self.public, 0)
        self.assertIn(f"{RULES['release']} (repository stock.dtsi)", output)
        self.assertIn("candidate: synthetic (unverified)", output)
        self.assertIn("2349 base properties, 0 differences", output)

    def test_local_baseline(self):
        blob = self.public.replace(b"goodix,max-x", b"goodix,max-z").replace(b"goodix,gt9926", b"private,value")
        output = self.command(blob, 1, local_base=True)
        self.assertIn("base: synthetic-base (unverified)", output)
        self.assertIn("/goodix_gt9926@0: changed compatible", output)
        self.assertIn("/goodix_gt9926@0: missing goodix,max-x", output)
        self.assertIn("/goodix_gt9615v@0: missing goodix,max-x", output)
        self.assertIn("3 differences", output)
        self.assertNotIn("private,value", output)

    def test_invalid_input(self):
        output = self.command(self.blob.replace(b"goodix,max-y", b"goodix,max-x"), 2)
        self.assertIn(f"candidate: {TOUCH}: duplicate property goodix,max-x", output)
        self.assertIn("candidate: FDT header is truncated", self.command(self.blob[:20], 2))
        no_symbols = self.blob.replace(b"__symbols__", b"__removed__")
        self.assertIn("candidate: no node /__symbols__", self.command(no_symbols, 2))


if __name__ == "__main__":
    unittest.main()
