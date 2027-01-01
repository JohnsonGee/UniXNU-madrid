# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Exercise the public list and a miniature release made entirely in a temporary directory."""
import ast
from contextlib import redirect_stdout
from copy import deepcopy
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
import plistlib
import subprocess
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import firmware_inputs as inputs

KERNEL = "kernelcache.release.v57"
TREE = "DeviceTree.v57ap.im4p"
CRYPTEX = "Cryptex1,SystemTrustCache"
APPLE = {"KernelCache": KERNEL, "DeviceTree": TREE, "StaticTrustCache": "static.cache", CRYPTEX: "system.cache"}
PRIVATE = "private-test-value"


def command(*args):
    return subprocess.run([sys.executable, "-B", "-S", inputs.__file__, *args], text=True, capture_output=True)


class PublicList(unittest.TestCase):
    def test_public_configuration(self):
        done = command("--json")
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        rows = json.loads(done.stdout)
        self.assertEqual({row["status"] for row in rows}, {"not-checked"})
        self.assertTrue(all(row["source"] and row["use"] for row in rows))
        apple = [row for row in rows if row["group"] == "apple"]
        self.assertEqual([row["name"] for row in apple], list(APPLE))
        self.assertEqual([row["filename"] for row in apple], [KERNEL, TREE, None, None])
        self.assertEqual([bool(row["expected_sha256"]) for row in apple], [True, True, False, False])
        self.assertIn("24A446", apple[0]["source"])
        self.assertIn("IOHIDFamily", apple[0]["use"])
        tree, *modules = [row for row in rows if row["group"] == "stock"]
        stock = tomllib.loads((ROOT / "tools/stock.toml").read_text("utf8"))
        self.assertEqual(tree["expected_sha256"], stock["sha256"])
        # Check the installer's input set without importing its linker or a sibling checkout.
        script = ast.parse((ROOT / "tools/linux_modules.py").read_text("utf8"))
        names, = [ast.literal_eval(node.value) for node in script.body if isinstance(node, ast.Assign)
                  and getattr(node.targets[0], "id", None) == "MODULES"]
        self.assertEqual(len(modules), 40)
        self.assertEqual({row["name"] for row in modules}, {f"modules/{name}.ko" for name in names})
        self.assertTrue(all(stock["release"] in row["source"] and row["expected_sha256"] for row in modules))


class LocalInputs(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.apple, self.stock = self.root / "apple", self.root / "stock"
        (self.stock / "modules").mkdir(parents=True)
        (self.apple / PRIVATE).mkdir(parents=True)
        self.plist = self.apple / "BuildManifest.plist"
        self.entries, pins = {}, {}
        for name, filename in APPLE.items():
            data = f"{PRIVATE} {name}".encode()
            (self.apple / PRIVATE / filename).write_bytes(data)
            self.entries[name] = {"Info": {"Path": f"{PRIVATE}/{filename}"}, "Digest": sha256(data).digest()}
            if filename in (KERNEL, TREE):
                pins[filename] = sha256(data).hexdigest()
        self.identity = {"Info": {"DeviceClass": "V57AP"}, "ApChipID": "0x8150", "ApBoardID": "0x08",
                         "Manifest": self.entries}
        self.manifest = {"ProductVersion": "27.0.1", "ProductBuildVersion": "24A446",
                         "SupportedProductTypes": ["iPhone18,3"], "BuildIdentities": [self.identity]}
        self.write_manifest()

        self.files = self.root / "proprietary-files.txt"
        self.files.write_text((ROOT / self.files.name).read_text("utf8"), "utf8")
        (self.root / "board.toml").write_text('[board]\nos_profile = "test"', "utf8")
        self.profile = self.root / "os-profiles/test/profile.toml"
        self.profile.parent.mkdir(parents=True)
        self.profile.write_text(f"""[os]
name = "test"
[ipsw]
url = "https://example.invalid/test.ipsw"
product = "iPhone18,3"
version = "27.0.1"
build = "24A446"
device_class = "v57ap"
chip_id = 0x8150
board_id = 8
fetch = {json.dumps(list(APPLE))}
[ipsw.sha256]
"{TREE}" = "{pins[TREE]}"
"{KERNEL}" = "{pins[KERNEL]}"
""", "utf8")
        (self.root / "tools").mkdir()
        (self.root / "data").mkdir()
        (self.stock / "merged-0.dtb").write_bytes(b"tree")
        (self.root / "tools/stock.toml").write_text(f'release = "sample"\nsha256 = "{sha256(b"tree").hexdigest()}"')
        modules = {}
        for name in ("mca_voter", "sc8581"):
            data = name.encode()
            (self.stock / "modules" / f"{name}.ko").write_bytes(data)
            modules[name] = sha256(data).hexdigest()
        self.charging = self.root / "data/charging.json"
        self.charging.write_text(json.dumps(dict(release="sample", kernel="1.0", modules=modules)))

    def write_manifest(self, fmt=plistlib.FMT_XML):
        self.plist.write_bytes(plistlib.dumps(self.manifest, fmt=fmt))

    def results(self):
        rows = inputs.report(*inputs.inventory(self.root), self.apple, self.stock)
        return {row["name"]: row["status"] for row in rows}

    def test_matches_and_unpinned(self):
        for fmt in (plistlib.FMT_XML, plistlib.FMT_BINARY):
            self.write_manifest(fmt)
            self.assertEqual(self.results(), {"KernelCache": "verified", "DeviceTree": "verified",
                                              "StaticTrustCache": "unpinned", CRYPTEX: "unpinned",
                                              "merged-0.dtb": "verified", "modules/mca_voter.ko": "verified",
                                              "modules/sc8581.ko": "verified"})
        # Even an exact local Digest cannot replace a pin lost from the profile.
        self.profile.write_text(self.profile.read_text("utf8").split(f'"{KERNEL}" =')[0], "utf8")
        self.assertEqual(self.results()["KernelCache"], "unpinned")

    def test_only_verified_groups_pass(self):
        with patch.object(inputs, "inventory", return_value=inputs.inventory(self.root)), redirect_stdout(StringIO()):
            for args, code in ((["--stock", self.stock], 0), (["--apple", self.apple], 1)):
                with patch.object(sys, "argv", ["tool", *map(str, args)]):
                    self.assertEqual(inputs.main(), code)

    def test_report_all_failures(self):
        (self.stock / "merged-0.dtb").write_bytes(b"other release")
        (self.stock / "modules/mca_voter.ko").unlink()
        (self.stock / "modules/sc8581.ko").write_bytes(b"sc8580")
        (self.apple / PRIVATE / KERNEL).write_bytes(b"cut")
        (self.apple / PRIVATE / TREE).unlink()
        (self.apple / PRIVATE / APPLE[CRYPTEX]).write_bytes(b"")
        del self.entries["StaticTrustCache"]
        self.write_manifest()
        self.assertEqual(self.results(), {"KernelCache": "sha256-mismatch", "DeviceTree": "missing",
                                          "StaticTrustCache": "missing-component", CRYPTEX: "empty",
                                          "merged-0.dtb": "sha256-mismatch", "modules/mca_voter.ko": "missing",
                                          "modules/sc8581.ko": "sha256-mismatch"})

    def test_wrong_version_or_device_blocks_every_apple_component(self):
        for obj, key, wrong, status in (
                (self.manifest, "ProductVersion", "27.0", "wrong-version"),
                (self.manifest, "ProductBuildVersion", "24A445", "wrong-version"),
                (self.manifest, "SupportedProductTypes", ["iPhone18,1"], "wrong-device"),
                (self.identity["Info"], "DeviceClass", "V57", "wrong-device"),
                (self.identity, "ApChipID", 0x8140, "wrong-device"),
                (self.identity, "ApBoardID", 9, "wrong-device")):
            with self.subTest(key=key), patch.dict(obj, {key: wrong}):
                self.write_manifest()
                rows = self.results()
                self.assertEqual({rows[name] for name in APPLE}, {status})
                self.assertEqual(rows["merged-0.dtb"], "verified")

    def test_no_guessing_between_identities(self):
        other = deepcopy(self.identity)
        self.manifest["BuildIdentities"].insert(0, other)
        other["Manifest"]["KernelCache"]["Info"]["Path"] = "other/" + KERNEL
        self.write_manifest()
        self.assertEqual(self.results()["KernelCache"], "ambiguous-component")
        other["ApBoardID"] = 1
        self.write_manifest()
        self.assertEqual(self.results()["KernelCache"], "verified")
        self.entries["KernelCache"] = self.entries["DeviceTree"]
        self.write_manifest()
        self.assertEqual(self.results()["KernelCache"], "wrong-component")

    def variants(self):
        """The five identities that the release has for one board."""
        found = {}
        for name, recovery, kernel, contents in (
                ("Customer Erase Install (IPSW)", True, KERNEL, "Production"),
                ("Customer Upgrade Install (IPSW)", True, KERNEL, "Production"),
                ("Research Customer Erase Install (IPSW)", True, "kernelcache.research.v57", "Research"),
                ("Research Customer Upgrade Install (IPSW)", True, "kernelcache.research.v57", "Research"),
                ("Recovery Customer Install", False, KERNEL, "Production")):
            entry = deepcopy(self.identity)
            entry["Info"] |= {"Variant": name, "VariantContents": {"InstalledKernelCache": contents}}
            entry["Manifest"]["KernelCache"]["Info"]["Path"] = f"{PRIVATE}/{kernel}"
            if recovery:
                entry["Info"]["RecoveryVariant"] = "Recovery Customer Install"
            else:
                entry["Manifest"]["StaticTrustCache"]["Info"]["Path"] = f"{PRIVATE}/recovery.cache"
                del entry["Manifest"][CRYPTEX]
            found[name] = entry
        self.manifest["BuildIdentities"] = list(found.values())
        return list(found.values())

    def test_variants_of_one_release(self):
        """Only the labels of the manifest can set a research or recovery install aside."""
        expected = {"KernelCache": "verified", "DeviceTree": "verified", "StaticTrustCache": "unpinned",
                    CRYPTEX: "unpinned"}

        def apple():
            self.write_manifest()
            rows = self.results()
            return {name: rows[name] for name in APPLE}

        entries = self.variants()
        for order in (entries, entries[::-1]):
            self.manifest["BuildIdentities"] = order
            self.assertEqual(apple(), expected)
        # One label without the other, or an unknown variant, leaves the conflict in place.
        for index, change in ((2, {"Variant": "Customer Erase Install (IPSW)"}),
                              (3, {"VariantContents": {"InstalledKernelCache": "Production"}}),
                              (2, {"VariantContents": {}}),
                              (2, {"Variant": "Development Erase Install (IPSW)"})):
            entries = self.variants()
            entries[index]["Info"] |= change
            self.assertEqual(apple(), {**expected, "KernelCache": "ambiguous-component"})
        # A recovery system that no customer install names is an unknown variant too.
        entries = self.variants()
        for entry in entries[:2]:
            entry["Info"]["RecoveryVariant"] = "Another Recovery"
        conflict = "ambiguous-component"
        self.assertEqual(apple(), {**expected, "StaticTrustCache": conflict, CRYPTEX: conflict})
        # Customer installs that disagree are refused, and a research kernel never takes their place.
        entries = self.variants()
        entries[1]["Manifest"]["KernelCache"]["Info"]["Path"] = "other/" + KERNEL
        self.assertEqual(apple(), {**expected, "KernelCache": "ambiguous-component"})
        self.manifest["BuildIdentities"] = self.variants()[2:4]
        self.assertEqual(set(apple().values()), {"missing-component"})
        for bad in ({"Variant": 1}, {"VariantContents": []}, {"RecoveryVariant": ["list"]}):
            entries = self.variants()
            entries[2]["Info"] |= bad
            entries[0]["Info"] |= bad
            self.assertEqual(set(apple().values()), {"invalid-manifest"}, bad)

    def test_missing_and_broken_manifest(self):
        self.plist.unlink()
        self.assertEqual(self.results()["KernelCache"], "missing-manifest")
        key = b"<key>ProductVersion</key>"
        duplicate = plistlib.dumps(self.manifest).replace(key, key + b"<string>old</string>" + key)
        for raw in (b"", b"<plist><dict>", b"bplist00", plistlib.dumps([]), duplicate,
                    b'<?xml version="1.0" encoding="unknown-test-encoding"?><plist></plist>'):
            self.plist.write_bytes(raw)
            self.assertEqual(self.results()["DeviceTree"], "invalid-manifest")

    def test_only_regular_files_under_the_selected_folder(self):
        for relative in ("../stock/merged-0.dtb", "/etc/file", r"..\other", "C:/file", "//host/share", PRIVATE):
            with self.subTest(relative=relative):
                self.entries[CRYPTEX]["Info"]["Path"] = relative
                self.write_manifest()
                self.assertEqual(self.results()[CRYPTEX], "unsafe-path")
        with patch.object(Path, "open", side_effect=PermissionError(PRIVATE)):
            item = inputs.Input(KERNEL, "", "", None, KERNEL)
            self.assertEqual(inputs.check_file(self.apple / PRIVATE, KERNEL, item), "unreadable")

    def test_public_configuration_must_agree(self):
        for path, before, after in (
                (self.profile, '"test"', '"other"'), (self.profile, '"KernelCache"', '"other"'),
                (self.charging, "sample", "other"), (self.charging, "sc8581", "mca_voter"),
                (self.charging, "sc8581", "../bad"), (self.files, KERNEL, "unused"),
                (self.files, "StaticTrustCache", "DeviceTree"), (self.files, "boot and dtbo images", "")):
            original = path.read_text("utf8")
            path.write_text(original.replace(before, after), "utf8")
            with self.subTest(before=before), self.assertRaises(ValueError):
                inputs.inventory(self.root)
            path.write_text(original, "utf8")

    def test_cli_read_only_and_private(self):
        def snapshot():
            return {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}

        before = snapshot()
        for options in ([], ["--json"]):
            # The synthetic bytes cannot match the public pins.
            done = command("--apple", self.apple, "--stock", self.stock, *options)
            self.assertEqual((done.returncode, done.stderr), (1, ""))
            self.assertIn("sha256-mismatch", done.stdout)
            self.assertIn("vendor charging policy", done.stdout)
            self.assertIn("IOHIDFamily", done.stdout)
            self.assertNotIn(str(self.root), done.stdout)
            self.assertNotIn(PRIVATE, done.stdout)
            self.assertNotIn(sha256((self.apple / PRIVATE / KERNEL).read_bytes()).hexdigest(), done.stdout)
        self.assertEqual(before, snapshot())


if __name__ == "__main__":
    unittest.main()
