# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Check the macOS object builder without requiring an SDK or a kernelcache."""
from contextlib import redirect_stdout
from copy import deepcopy
from hashlib import sha256
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
from struct import pack
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from sequence import KERNEL_FLAGS, compile_all, symbols
import armcpu
from build import unixnu_options
import iokit
import link_kernel as link


class IOKit(unittest.TestCase):
    def test_profile(self):
        # Resolve the same layers on a clean checkout without fetching or changing submodules.
        with tempfile.TemporaryDirectory() as out:
            ctx = iokit.cli.Context(iokit.cli.parser().parse_args(["status", *unixnu_options(out)]))
            modules = iokit.cli.feeds.resolve(ctx)
            for name, commit in iokit.pins().items():
                self.assertEqual(modules["refer", name].source["commit"], commit)
            self.assertTrue(iokit.patches.plan(ctx, modules))
            self.assertEqual(ctx.board["arch"]["page_size"], 16384)
        loads = iokit.tomllib.loads
        for old, new, reason in (('ios_version = "27.0"', 'ios_version = "26.0"', "kernel target"),
                                 (iokit.pins()["xnu"], "0" * 40, "xnu: profile and lock disagree")):
            # Only the profile changes. The lock has the revision of XNU in a table of its own.
            def changed(text):
                return loads(text.replace(old, new) if "[os]" in text else text)
            with patch.object(iokit.tomllib, "loads", side_effect=changed):
                with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                    iokit.pins()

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

    def test_native_plan(self):
        with tempfile.TemporaryDirectory() as out:
            args = unixnu_options(out)
            cli = iokit.cli
            cli.cmd_defconfig(cli.Context(cli.parser().parse_args(["defconfig", "madrid_defconfig", *args])))
            ctx = cli.Context(cli.parser().parse_args(["build", "kernel", "--skip-prelink", *args]))
            cli.feeds.resolve(ctx)
            full = iokit.kernel.archive_plan(ctx)
            self.assertNotIn("ArmCpu", [entry["id"] for kind, entry in full if kind == "component"])
            plan = [entry for kind, entry in full if kind == "script"]
            self.assertEqual(plan.count("device:tools/armcpu.py"), 1)
            self.assertIn("device:tools/build.py build/madrid", plan)
            self.assertIn("device:tools/iokit.py --tree .", plan)
            self.assertIn("build-libpthread-kernel.py", plan)
            self.assertLess(plan.index("build-corecrypto-14.py"), plan.index("build-corecrypto-14.py --namespace"))
            self.assertTrue(ctx.args.skip_prelink)
            self.assertEqual(Path(ctx.board["kernel"]["prelink"]["kernel"]),
                             iokit.OBJ / "mach.development.bcm2837.unstripped")
            flags = iokit.kernel.xnu_env(ctx)["XNU_EXTRA_LD_ARCHIVES"].replace(str(ctx.tree), "tree")
            expected = [*("-Wl,-force_load,tree/build/madrid/" + n for n in link.LIBRARIES),
                        *("tree/build/madrid/" + n for n in link.OBJECTS), "-Wl,-map,tree/build/madrid/kernel.map"]
            self.assertEqual(flags.split(), expected)

    def test_armcpu(self):
        driver = iokit.UNIXNU / "drivers/ArmCpu"
        self.assertEqual(iokit.git(driver, "rev-parse", "HEAD"), armcpu.REVISION)
        original = (driver / "ArmCpu.cpp").read_text("utf8")
        selected = armcpu.without_optional_hooks(original)
        self.assertEqual(selected.count("false &&") - original.count("false &&"), 7)
        for name in armcpu.STATE + armcpu.HOOKS:
            with self.assertRaisesRegex(ValueError, name):
                armcpu.without_optional_hooks(original.replace("&" + name, "&other"))
        with self.assertRaises(ValueError):
            armcpu.without_optional_hooks(original * 2)

    def test_armcpu_archive(self):
        # A real arm64e compile and archive with a small stand-in for the optional ArmCpu imports.
        hooks = "".join(f'extern "C" void (*{name})() __attribute__((weak_import));\n' for name in armcpu.HOOKS)
        states = "".join(f'extern "C" volatile int {name} __attribute__((weak_import));\n' for name in armcpu.STATE)
        body = "".join(f"if (flag && &{name} && flag) {name}();\n" for name in armcpu.HOOKS)
        body += "".join(f"if (&{name} != nullptr && {name}) return 1;\n" for name in armcpu.STATE)
        with tempfile.TemporaryDirectory() as out, patch.dict(os.environ, UNIXNU_XNU_ARCH="arm64e",
                                                             UNIXNU_IOS_VERSION="27.0"):
            tree = Path(out)
            src = tree / "drivers/ArmCpu/ArmCpu.cpp"
            src.parent.mkdir(parents=True)
            text = hooks + states + 'extern "C" int test(int flag) {\n' + body + 'return flag;\n}\n'
            src.write_text(text)
            recipe = tree / iokit.RECIPE
            recipe.parent.mkdir(parents=True)
            # Keep the host clang flag through the recipe's filtering of -W arguments.
            (tree / "host.rsp").write_text("-Wno-unknown-warning-option\n")
            recipe.write_text(json.dumps(dict(directory=out, file="test.cpp",
                                              arguments=["clang", "@host.rsp", *KERNEL_FLAGS, "-c", "test.cpp",
                                                         "-o", "test.o"])))
            archive = tree / "build/armcpu/libArmCpu.a"
            with patch.object(iokit, "PINNED"):
                armcpu.build(tree)
                self.assertEqual(src.read_text(), text)
                self.assertEqual(symbols([archive]), (["_test"], set()))
                with patch.object(armcpu, "without_optional_hooks", side_effect=lambda code: code):
                    with self.assertRaisesRegex(ValueError, "unresolved optional"):
                        armcpu.build(tree)
                self.assertFalse(archive.exists())

    def test_link_map(self):
        inputs = ["libmdr.a(board-Board.o)", "libmdr-charging.a[4](linux-LinuxRuntime.o)", *link.OBJECTS]
        text = "# Object files:\n" + "".join(f"[{i:3}] /work/madrid/{n}\n" for i, n in enumerate(inputs, 1))
        stream = BytesIO(text.encode() + b"# Sections:\n# Symbols:\n\x86\n")
        link.check_map(stream)
        self.assertEqual(stream.read(), b"# Symbols:\n\x86\n")
        link.check_map(BytesIO(text.encode().replace(b"/work/", b"/\x86/")))
        for missing in inputs:
            with self.assertRaises(ValueError, msg=missing):
                broken = text.replace(missing, "unrelated.o") + f"# Dead Stripped Symbols:\n[  9] {missing}\n"
                link.check_map(BytesIO(broken.encode()))
        # Names before the list, such as the path of the output, are no inputs.
        with self.assertRaisesRegex(ValueError, "missing Madrid link inputs"):
            link.check_map(BytesIO(text.replace("# Object files:", "# Path: kernel").encode() + b"# Object files:\n"))
        with self.assertRaisesRegex(ValueError, "MdrBattery"):
            link.check_map(BytesIO(text.encode().replace(b"MdrBattery", b"Mdr\x86Battery")))

    def test_objects_of_another_build(self):
        """The report beside the objects has to name this target and these sources."""
        with tempfile.TemporaryDirectory() as out:
            work = Path(out)
            objects = work / "tree/build/madrid"
            objects.mkdir(parents=True)
            (work / "native").write_bytes(pack("<8I", 0xfeedfacf, 0x100000c, 0xc0000002, 2, 0, 0, 0, 0))
            iokit.kernel.stage_native(work / "native", work / "kernel/kernel.macho")
            (objects / "kernel.map").write_text("# Object files:\n" + "".join(
                f"[  1] {name}\n" for name in ("libmdr.a(a.o)", "libmdr-charging.a(b.o)", *link.OBJECTS)))
            report = dict(target=iokit.TRIPLE, sources=iokit.pins(), symbols={})
            reached = RuntimeError("the symbols come next")
            with patch.object(link, "kernel_names", side_effect=reached), redirect_stdout(StringIO()):
                for changed in ({"target": "arm64-apple-ios27.0"}, {"sources": {**report["sources"], "xnu": "0" * 40}}):
                    (objects / "iokit.json").write_text(json.dumps({**report, **changed}))
                    with self.subTest(changed=changed), self.assertRaisesRegex(ValueError, "IOKit build inputs"):
                        link.verify(work)
                (objects / "iokit.json").write_text(json.dumps(report))
                with self.assertRaises(RuntimeError):
                    link.verify(work)

    def test_kernel_names(self):
        with patch.object(subprocess, "check_output", return_value=b"_mdr_\x86board_matches\n_linux_installed\n"):
            names = link.kernel_names("kernel", "-U")
        self.assertIn("_linux_installed", names)
        self.assertNotIn("_mdr_board_matches", names)
        self.assertEqual(len(names), 2)

    def test_native_stage(self):
        with tempfile.TemporaryDirectory() as out:
            work = Path(out)
            original, dest = work / "native", work / "kernel/kernel.macho"
            # Use the real staging routine so the checks track UniXNU's metadata.
            header = pack("<8I", 0xfeedfacf, 0x100000c, 0xc0000002, 2, 0, 0, 0, 0)
            original.write_bytes(header)
            iokit.kernel.stage_native(original, dest)
            self.assertEqual(iokit.hid.native_kernel(work), header)
            metadata = dest.with_suffix(".json")
            stage = json.loads(metadata.read_text())
            for key, value in (("mode", "prelinked"), ("format", "MH_FILESET"), ("prelink_skipped", False),
                               ("kernelcache_kexts_added", True), ("candidate_bytes", 0),
                               ("candidate_sha256", ""), ("native_sha256", "")):
                metadata.write_text(json.dumps({**stage, key: value}))
                with self.assertRaises(ValueError, msg=key):
                    iokit.hid.native_kernel(work)
            metadata.write_text(json.dumps(stage))
            for bad in (header[:12], header[:-1] + b"\1", header[:8] + bytes(4) + header[12:]):
                dest.write_bytes(bad)
                with self.assertRaises(ValueError):
                    iokit.hid.native_kernel(work)
            # Another kind of Mach-O is refused also if its digest is the staged one.
            # So is arm64e code for programs, 0x80000002, which DarwinBoot does not take in the fileset.
            for word, value in ((0, 0xfeedface), (1, 0x1000007), (2, 0), (2, 0x80000002), (3, 12)):
                bad = header[:4 * word] + pack("<I", value) + header[4 * word + 4:]
                digest = sha256(bad).hexdigest()
                dest.write_bytes(bad)
                metadata.write_text(json.dumps({**stage, "candidate_sha256": digest, "native_sha256": digest}))
                with self.subTest(word=word, value=value), self.assertRaisesRegex(ValueError, "arm64e MH_EXECUTE"):
                    iokit.hid.native_kernel(work)

    def test_recipe(self):
        with tempfile.TemporaryDirectory() as out:
            original = Path(out) / "IOPlatformExpert.cpp"
            original.write_text("int original() { return 0; }\n")
            subprocess.run(["clang", *KERNEL_FLAGS, "-DXNU_ARM64_16K_PAGES=1", "-c", original, "-o", "original.cpo",
                            "-MD", "-MF", "original.d", "-MJ", "original.json"], cwd=out, check=True)
            record = json.loads((Path(out) / "original.json").read_text().strip().rstrip(","))
            source = Path(out) / "Sample.cpp"
            source.write_text("int test() { return MDR_KERNEL + XNU_ARM64_16K_PAGES; }\n")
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
            with self.assertRaises(ValueError):
                iokit.command({**record, "file": "/other/IOService.cpp"}, source, output, [])
            record["arguments"] = [arg.replace("XNU_ARM64_16K_PAGES=1", "XNU_ARM64_16K_PAGES=0")
                                   for arg in record["arguments"]]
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
            "IOHIDBindings": dict(defined=list(thunks)),
            "MdrBlockDevice": dict(defined=["__ZTV14MdrBlockDevice", iokit.BLOCK_CONSTRUCTOR,
                                            "__ZTV20IOBlockStorageDevice"], undefined=[]),
            "MdrVirtualStorage": dict(defined=["__ZTV17MdrVirtualStorage"]),
            "MdrRestart": dict(defined=["__ZTV10MdrRestart"])
        }
        iokit.audit(entries)
        defined = {s for entry in entries.values() for s in entry["defined"]} | {"_mdr_board_matches", "_linux_installed"}
        self.assertEqual(set(link.check_symbols(entries, defined, set())), defined)
        for name in defined:
            with self.assertRaises(ValueError, msg=name):
                link.check_symbols(entries, defined - {name}, set())
        with self.assertRaises(ValueError):
            link.check_symbols(entries, defined, {"_mdr_stream_open"})
        for obj, fields in entries.items():
            for field, names in fields.items():
                for i in range(len(names)):
                    bad = deepcopy(entries)
                    del bad[obj][field][i]
                    with self.assertRaises(ValueError, msg=names[i]):
                        iokit.audit(bad)
        for name, symbol in (("MdrDigitizer", "__ZTV11IOHIDDevice"),
                             ("MdrBlockDevice", "__ZN20IOBlockStorageDevice4initEP12OSDictionary")):
            bad = deepcopy(entries)
            bad[name]["undefined"].append(symbol)
            with self.subTest(name), self.assertRaises(ValueError):
                iokit.audit(bad)


if __name__ == "__main__":
    unittest.main()
