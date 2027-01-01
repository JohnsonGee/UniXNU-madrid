# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Check the macOS object builder without requiring an SDK or a kernelcache."""
from copy import deepcopy
from pathlib import Path
import subprocess
import tempfile
import unittest

from sequence import KERNEL_FLAGS, ROOT, compile_all, symbols
import iokit


class IOKit(unittest.TestCase):
    def test_profile(self):
        # Resolve the same layers on a clean checkout without fetching or changing submodules.
        with tempfile.TemporaryDirectory() as out:
            args = ["status", "-D", str(ROOT), "--out", out, "--local-module", f"soc:sm8975={iokit.SOC}"]
            ctx = iokit.cli.Context(iokit.cli.parser().parse_args(args))
            modules = iokit.cli.feeds.resolve(ctx)
            for name, commit in iokit.pins().items():
                self.assertEqual(modules["refer", name].source["commit"], commit)
            self.assertTrue(iokit.patches.plan(ctx, modules))
            self.assertEqual(ctx.board["arch"]["page_size"], 16384)

    def test_bootstrap(self):
        with tempfile.TemporaryDirectory() as out:
            files = Path(out) / "link.filelist"
            failed = "Undefined symbols for architecture arm64e:"
            self.assertFalse(iokit.stopped_at_link(failed, files))
            files.touch()
            self.assertFalse(iokit.stopped_at_link(failed, files))
            files.write_text("startup.o\n")
            self.assertFalse(iokit.stopped_at_link("compile failed", files))
            self.assertFalse(iokit.stopped_at_link("fatal error: missing header\n" + failed, files))
            self.assertTrue(iokit.stopped_at_link(failed, files))

    def test_recipe(self):
        with tempfile.TemporaryDirectory() as out:
            record = {"file": "IOPlatformExpert.cpp",
                      "arguments": ["clang", *KERNEL_FLAGS, "-DXNU_ARM64_16K_PAGES=1", "-c", "IOPlatformExpert.cpp",
                                    "-o", "original.cpo", "-MF", "original.d", "-MJ", "original.json"]}
            source = Path(out) / "Sample.cpp"
            source.write_text("int test() { return MDR_KERNEL; }\n")
            for suffix in (".o", ".s"):
                output = source.with_suffix(suffix)
                cmd = iokit.command(record, source, output, [])
                self.assertFalse(any("original." in arg for arg in cmd))
                self.assertNotIn(record["file"], cmd)
                # Upstream's recipe includes two Apple clang diagnostics.
                subprocess.run([*cmd, "-Wno-unknown-warning-option"], cwd=out, check=True)
                if suffix == ".s":
                    self.assertIn("__Z4testv:", output.read_text())
                else:
                    self.assertIn("__Z4testv", symbols([output])[0])
            record["arguments"].remove("-DXNU_ARM64_16K_PAGES=1")
            with self.assertRaises(ValueError):
                iokit.command(record, source, output, [])

    def test_symbols(self):
        # The thunks are actual arm64e objects. Only the IOKit imports and exports are synthetic.
        with tempfile.TemporaryDirectory() as out:
            table, = compile_all([iokit.hid.PATH], KERNEL_FLAGS, out)
            thunks, _ = symbols([table])
        calls = [f"__Z{len(name)}{name}v" for name in
                 ("mdr_digitizer_" + s for s in ("register", "open", "irq", "retry", "close"))]
        entries = {
            "MdrPeripherals": dict(defined=["__ZTV14MdrPeripherals"], undefined=calls),
            "MdrBattery": dict(defined=["__ZTV10MdrBattery"]),
            "MdrDigitizer": dict(defined=["__ZTV12MdrDigitizer", iokit.hid.CONSTRUCTOR, *calls], undefined=thunks),
            "IOHIDBindings": dict(defined=list(thunks))
        }
        iokit.audit(entries)
        for obj, fields in entries.items():
            for field, names in fields.items():
                for i in range(len(names)):
                    bad = deepcopy(entries)
                    del bad[obj][field][i]
                    with self.assertRaises(ValueError, msg=names[i]):
                        iokit.audit(bad)
        entries["MdrDigitizer"]["undefined"].append("__ZTV11IOHIDDevice")
        with self.assertRaises(ValueError):
            iokit.audit(entries)


if __name__ == "__main__":
    unittest.main()
