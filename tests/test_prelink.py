# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Test tools/prelink.py with a made-up kernel, and what the prelinked kernel finds in the device tree."""
from contextlib import redirect_stdout
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from prelink_fixture import ALPHA, OLD_FUNCTION, P, SITE, TARGET, native_kernel, prelink
from build import ROOT, UNIXNU
import boot_layout
import prelink as tool
import test_virtual_board as virtual
from tree import BOARD_DTS
from unixnu import kernel

NATIVE = "build/xnu/native"


class Steps(unittest.TestCase):
    """Nothing is compiled here. The emitter of UniXNU runs on the files of prelink_fixture.py."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.keep, self.image = self.folder / "keep", self.folder / "work/kernel/kernel.macho"
        self.failed = self.image.with_name("kernel.failed.json")
        pin = sha256(b"cache").hexdigest()
        self.ctx = SimpleNamespace(work=self.folder / "work", tree=self.folder / "tree", board={
            "kernel": {"prelink": {"kernel": NATIVE, "roots": [ALPHA], "kernelcache_sha256": pin}}})
        self.built = self.ctx.tree / NATIVE
        self.built.parent.mkdir(parents=True)
        self.built.write_bytes(native_kernel())
        kernel.stage_native(self.built, self.image)
        self.symbols = {1: ["_other", tool.SHIFT]}

    def quietly(self, call, *args):
        out = StringIO()
        try:
            with redirect_stdout(out):
                return call(*args), out.getvalue()
        finally:
            self.out = out.getvalue()

    def save(self):
        image = SimpleNamespace(symbols=lambda: self.symbols, segments=[{"name": "__TEXT_EXEC", "size": 4096}])
        with patch.object(tool.hid, "load_image", return_value=image):
            return self.quietly(tool.save, self.ctx, self.keep)

    def test_save(self):
        self.keep.mkdir()
        (self.keep / "report.json").write_text("{}")   # of an earlier run
        digest, out = self.save()
        self.assertFalse((self.keep / "report.json").exists())
        self.assertEqual(digest, sha256(native_kernel()).hexdigest())
        self.assertIn(digest, out)
        self.assertRegex(out, r"(?m)^  __TEXT_EXEC +4096$")
        for name in ("kernel.macho", "kernel.json"):
            self.assertEqual((self.keep / name).read_bytes(), self.image.with_name(name).read_bytes())

    def test_save_refused(self):
        self.symbols = {1: ["_other"]}
        with self.assertRaisesRegex(ValueError, "no unique _unixnu_kernel_stack_shift"):
            self.save()
        self.symbols = {1: [tool.SHIFT], 2: [tool.SHIFT]}
        with self.assertRaisesRegex(ValueError, "no unique"):
            self.save()
        shutil.rmtree(self.keep)
        self.built.write_bytes(native_kernel() + b"\0")
        with self.assertRaisesRegex(ValueError, "another kernel"):
            self.save()
        self.assertFalse(self.keep.exists())

    def prelinked(self, **options):
        done = prelink(self.folder, **options)
        for name in ("kernel.macho", "kernel.json"):
            if (self.folder / name).is_file():
                shutil.copyfile(self.folder / name, self.image.with_name(name))
        return done.returncode

    def run_unixnu(self, status, record=None):
        """Stand-in for unixnu build prelink. It leaves a record only if the pairs are incomplete."""
        def run(command, **_):
            self.command = command
            self.assertFalse(self.failed.exists())
            if record:
                self.failed.write_text(json.dumps(record), "utf8")
            return subprocess.CompletedProcess(command, status)
        with patch.object(tool.subprocess, "run", run):
            return self.quietly(tool.emit, self.ctx)[1]

    def test_gaps(self):
        """The list names the address in the original file, which the reviewed pairs use, and who needs it."""
        self.assertTrue(self.prelinked(matched=False))
        record = json.loads(self.image.with_suffix(".json").read_text("utf8"))
        self.assertNotIn(hex(OLD_FUNCTION), record["missing"][ALPHA])
        self.failed.write_text("{}")   # of an earlier run
        with self.assertRaisesRegex(ValueError, "the prelink failed"):
            self.run_unixnu(1, record)
        count = record["missing"][ALPHA][hex(OLD_FUNCTION + int(record["collection_slide"], 16))]
        self.assertIn(f"\n  {OLD_FUNCTION:#x}  {ALPHA} {count}\n", self.out)
        self.assertRegex(self.out, r"^K4: \d+ addresses without a counterpart, \d+ references\n")
        # No path, digest or byte of the record
        self.assertNotRegex(self.out, r"/|[0-9a-f]{17}")
        self.assertEqual(self.command, tool.host.driver("build", "prelink", *tool.unixnu_options()))
        self.assertNotIn("--allow-missing", self.command)

    def test_gap_list(self):
        record = {"missing_address_space": "output collection", "collection_slide": "0x1f000000000",
                  "missing": {"b": {"0xffffff1007005000": 2, "0xffffff1007004010": 1}, "a": {"0xffffff1007005000": 5}}}
        self.assertEqual(tool.gaps(record), [
            "K4: 2 addresses without a counterpart, 8 references", "      5  a", "      3  b",
            "  0xfffffd2007004010  b 1", "  0xfffffd2007005000  a 5, b 2"])
        with self.assertRaisesRegex(ValueError, "address space"):
            tool.gaps({**record, "missing_address_space": "original"})

    def test_other_failure(self):
        """If UniXNU stops before it pairs anything, a list of an earlier run must not appear."""
        self.failed.write_text("{}")
        with self.assertRaisesRegex(ValueError, "the prelink failed"):
            self.run_unixnu(1)
        self.assertEqual(self.out, "")
        self.assertEqual(self.run_unixnu(0), "K4: the reviewed pairs correct 0 of the kit\n")
        record = self.failed.with_name("kernel.json")
        record.write_text(json.dumps({"reviewed_pairs_corrected": ["0x10 changes from _a to _b"]}), "utf8")
        self.assertEqual(self.run_unixnu(0).splitlines(),
                         ["K4: the reviewed pairs correct 1 of the kit", "  0x10 changes from _a to _b"])

    def test_verify(self):
        self.assertFalse(self.prelinked())
        pins = json.loads(self.image.with_suffix(".json").read_text("utf8"))["inputs"]
        self.ctx.board["kernel"]["prelink"]["kernelcache_sha256"] = pins["kernelcache_sha256"]
        self.keep.mkdir()
        # What scripts/prelink_pairs.py would add to the record, and the reviewed pointers of its table
        record = json.loads(self.image.with_suffix(".json").read_text("utf8"))
        row, record["left_out"] = {"site": hex(SITE), "target": hex(TARGET)}, {hex(SITE): hex(TARGET)}
        self.image.with_suffix(".json").write_text(json.dumps(record), "utf8")
        pairs = self.folder / "scripts/prelink_pairs.json"
        pairs.parent.mkdir()
        pairs.write_text(json.dumps({"left_out": []}), "utf8")
        root = patch.object(tool, "ROOT", self.folder)
        root.start()
        self.addCleanup(root.stop)
        with self.assertRaisesRegex(ValueError, "nobody reviewed that"):
            tool.verify(self.ctx, pins["native_sha256"], self.keep)
        pairs.write_text(json.dumps({"left_out": [row]}), "utf8")
        out, saved = self.quietly(tool.verify, self.ctx, pins["native_sha256"], self.keep)[1], self.keep / "report.json"
        report = json.loads(saved.read_text("utf8"))
        self.assertEqual(json.loads(out), report)
        # tools/kernel_boot.py reads these.
        self.assertEqual((report["sha256"], report["bytes"]),
                         (sha256(self.image.read_bytes()).hexdigest(), self.image.stat().st_size))
        self.assertEqual((type(report["span"]), int(report["virtual_base"], 16) % P), (int, 0))
        self.assertIn(ALPHA, [row["id"] for row in report["components"]])
        saved.unlink()
        self.assertEqual(report["result"], "passed")
        self.assertEqual(report["space"]["board_span"]["limit"], tool.SPAN[0])
        with self.assertRaises(ValueError):
            tool.verify(self.ctx, "0" * 64, self.keep)
        with patch.object(tool, "SPAN", (report["span"] - 1, "test")), self.assertRaises(ValueError):
            tool.verify(self.ctx, pins["native_sha256"], self.keep)
        self.assertFalse(saved.exists())

    def test_reference(self):
        """The reference kernel has the version and the page size of the kernel that it is compared with."""
        args = ["-D", str(ROOT), "--out", str(self.folder / "out")]
        tool.iokit.cli.cmd_defconfig(tool.iokit.cli.Context(tool.iokit.cli.parser().parse_args(
            ["defconfig", "madrid_defconfig", *args])))
        ctx = tool.iokit.cli.Context(tool.iokit.cli.parser().parse_args(["status", *args]))
        with patch.object(tool.host, "MACOS", True), patch.object(tool.subprocess, "run") as run:
            tool.reference(ctx)
        command, env = run.call_args.args[0], run.call_args.kwargs["env"]
        self.assertTrue((UNIXNU / "scripts" / Path(command[1]).name).is_file())
        self.assertEqual(command[2:], ["--tree", ctx.tree, "--lto"])
        self.assertEqual({name: env.get(name) for name in (
            "UNIXNU_IOS_VERSION", "UNIXNU_XNU_DARWIN", "UNIXNU_XNU_VERSION", "UNIXNU_XNU_TARGET",
            "XNU_ARM64_16K_PAGES")}, {
            "UNIXNU_IOS_VERSION": "27.0", "UNIXNU_XNU_DARWIN": "25.5.0", "UNIXNU_XNU_VERSION": "12377.121.6",
            "UNIXNU_XNU_TARGET": "ios", "XNU_ARM64_16K_PAGES": "1"})


class Target(unittest.TestCase):
    def test_span(self):
        """The limit is what DarwinBoot leaves in the window of the virtual board, with room for a larger tree."""
        # The branch of K5 has the window. Without it this is the size that was agreed on.
        window, room = getattr(virtual, "WINDOW", 512 << 20), 64 << 10
        self.assertLess(len(virtual.adt()), room // 2)
        top = lambda size: boot_layout.image(
            {"source": "test", "base": 0, "size": size}, room, {})[1]
        self.assertEqual(top(tool.SPAN[0]), window - boot_layout.BLOCK)
        self.assertGreater(top(tool.SPAN[0] + P), window - boot_layout.BLOCK)
        self.assertIn("QEMU", tool.SPAN[1])

    def test_policy(self):
        """The kernel and two components need these in every tree. Only the virtual board says it is one."""
        phone = boot_layout.read_adt(virtual.generate(BOARD_DTS, (1 << 32, 1 << 30)))
        for nodes in (phone, virtual.virtual()):
            self.assertEqual(nodes["/chosen"]["amfi-only-platform-code"], b"\1\0\0\0")
            self.assertEqual(nodes["/chosen"]["crypto-hash-method"], b"sha2-384\0")
            self.assertEqual(nodes["/chosen"]["kernel-ctrr-to-be-enabled"], bytes(4))
        self.assertNotIn("vmm-present", phone["/defaults"])
        for path in (ROOT / "board.toml", *(ROOT / "os-profiles").rglob("*.toml")):
            self.assertNotIn("vmm-present", path.read_text("utf8"))

    def test_workflow(self):
        """The prelink follows the check of the native kernel and comes before the start, and nothing leaves the machine."""
        text = (ROOT / ".github/workflows/iokit.yml").read_text("utf8")
        order = [text.index(part) for part in ("tools/link_kernel.py", "tools/hid_target.py", "tools/framebuffer_target.py",
                                               "tools/prelink.py", "tools/kernel_boot.py", "if: always()")]
        self.assertEqual(order, sorted(order))
        self.assertFalse(re.findall(r"upload-artifact|--allow-missing", text))


if __name__ == "__main__":
    unittest.main()
