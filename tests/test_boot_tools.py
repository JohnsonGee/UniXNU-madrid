# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""The script that prepares QEMU and LLVM on a Mac, without a download and without its builds."""
import ast
from contextlib import redirect_stdout
from hashlib import sha256
import importlib
from io import StringIO
import os
from pathlib import Path
import re
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from sequence import ROOT
import boot_tools as tool
import firmware
from test_firmware import NEEDED

NAMES = {"bin/qemu-system-aarch64": "QEMU emulator version 10.0.13", "bin/mtools": "mtools (GNU mtools) 4.0.51",
         "bin/dtc": "Version: DTC 1.7.2", "bin/fdtput": "Version: DTC 1.7.2"}
# What a Mac with Xcode has, and the command of EDK II, which comes with its sources.
SYSTEM = {"bash", "clang++", "git", "make", "tar", "xcrun"} | {"build"}
LOOK, START = {"which", "not_in_path"}, {"run", "Popen", "call", "check_call", "check_output"}


def called(node):
    return getattr(node, "attr", getattr(node, "id", None))


def source(name):
    """The file of a module of this repository, or None."""
    return next((path for folder in ("tools", "tests") if (path := ROOT / folder / f"{name}.py").is_file()), None)


def programs(name):
    """The programs that a module looks for in PATH or starts by name, and the modules that it imports.

    The values of a lookup in a loop are those of the running module. A lookup that cannot be followed is an error."""
    tree, space = ast.parse(source(name).read_text("utf8")), vars(importlib.import_module(name))
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    found, modules = set(), set()

    def value(node):
        return eval(compile(ast.Expression(node), name, "eval"), space)

    def loop(node, variable):
        while node := parents[node]:
            for row in [node] if isinstance(node, ast.For) else getattr(node, "generators", []):
                if called(row.target) == variable:
                    return row.iter

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules |= {row.name for row in node.names}
        elif isinstance(node, ast.ImportFrom):
            modules.add(node.module)
        elif isinstance(node, (ast.Name, ast.Attribute)) and called(node) in LOOK:
            call, function = parents[node], node
            while not isinstance(function, (ast.FunctionDef, ast.Module)):
                function = parents[function]
            if getattr(function, "name", None) in LOOK:
                continue   # the helper itself, its callers name the programs
            if not isinstance(call, ast.Call) or call.func is not node:
                raise AssertionError(f"{name}.py:{node.lineno}: cannot tell what this looks for")
            if called(node) == "which" and isinstance(call.args[0], ast.Name):
                found |= set(value(loop(call, call.args[0].id)))
            else:
                found |= set(value(ast.List(call.args, ast.Load(), lineno=1, col_offset=0)))
        elif isinstance(node, ast.Call) and called(node.func) in START and node.args:
            first = node.args[0].elts[0] if isinstance(node.args[0], ast.List) else node.args[0]
            if isinstance(first, ast.Constant):
                found.add(first.value)
    return found, {module for module in modules if module and source(module)}


def used(*names):
    """The same for these modules and everything of this repository that they import."""
    todo, seen, found = list(names), set(), {}
    while todo:
        if (name := todo.pop()) not in seen:
            seen.add(name)
            more, modules = programs(name)
            found |= {program: name for program in more}
            todo += modules
    return found


def program(path, line):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\necho '{line}'\n", "ascii")
    path.chmod(0o755)


def build(work, out):
    for name, line in NAMES.items():
        program(out / name, line)
    for name in ("mformat", "mcopy"):
        (out / "bin" / name).symlink_to("mtools")


@unittest.skipIf(os.name == "nt", "the stand-ins are shell scripts")
@patch.object(tool, "MAC", False)
@patch.object(tool, "NEEDED", [])
class Tools(unittest.TestCase):
    def setUp(self):
        self.parent = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.folder = self.parent / "tools"

    def prepare(self, step=build):
        calls = []
        with patch.object(tool, "build", lambda *args: (calls.append(args), step(*args))), redirect_stdout(StringIO()):
            tool.prepare(self.folder)
        return len(calls)

    def test_pins(self):
        """Every download is of the version that the checks expect, over HTTPS and with a digest."""
        for name, (url, digest) in tool.SOURCES.items():
            self.assertRegex(url, rf"^https://\S+/{re.escape(name)}\.tar\.(xz|bz2)$")
            self.assertRegex(digest, "^[0-9a-f]{64}$")
        for url, digest in tool.LLVM.values():
            self.assertRegex(url, r"^https://github\.com/llvm/llvm-project/\S+/LLVM-19\.1\.7-macOS-\w+\.tar\.xz$")
            self.assertRegex(digest, "^[0-9a-f]{64}$")
        self.assertRegex(tool.INTL[1], "^[0-9a-f]{40}$")
        for name in ("qemu", "mtools", "dtc"):
            version = next(key for key in tool.SOURCES if key.startswith(name)).rpartition("-")[2]
            self.assertTrue(next(value for key, value in tool.VERSIONS.items() if name in key).endswith(version), name)
        versions = {name.rpartition("-")[2] for name in tool.SOURCES}
        self.assertLessEqual({value.split()[-1] for value in tool.VERSIONS.values()}, versions)

    def test_fetch(self):
        source = self.parent / "source.tar.xz"
        source.write_bytes(b"made up")
        target = self.parent / "target"
        target.mkdir()
        path = tool.fetch(source.as_uri(), sha256(b"made up").hexdigest(), target)
        self.assertEqual(path.read_bytes(), b"made up")
        with self.assertRaisesRegex(tool.Failed, "has SHA-256 .*, the pin is 0000"):
            tool.fetch(source.as_uri(), "0" * 64, target)
        with patch.object(tool, "RETRIES", 0), self.assertRaisesRegex(tool.Failed, "failed: curl"):
            tool.fetch((self.parent / "gone").as_uri(), "0" * 64, target)

    def test_second_run(self):
        """A complete folder is only checked. Any change, also of the script, builds it again."""
        self.assertEqual(self.prepare(), 1)
        self.assertEqual(self.prepare(), 0)
        changes = {"changed": lambda: (self.folder / "bin/dtc").write_text("#!/bin/sh\necho DTC 1.7.2\n"),
                   "missing": (self.folder / "bin/mtools").unlink, "new": (self.folder / "new").touch,
                   "link": lambda: ((self.folder / "bin/mcopy").unlink(), program(self.folder / "bin/mcopy", NAMES["bin/mtools"])),
                   "record": lambda: (self.folder / tool.RECORD).write_text("{")}
        for name, change in changes.items():
            with self.subTest(name):
                change()
                self.assertEqual(self.prepare(), 1)
                self.assertEqual(self.prepare(), 0)
        other = self.parent / "other.py"
        other.touch()
        with patch.object(tool, "__file__", str(other)):
            self.assertEqual(self.prepare(), 1)
        self.assertEqual([self.prepare(), self.prepare()], [1, 0])
        with patch.object(tool.platform, "machine", lambda: "another"):
            self.assertEqual(self.prepare(), 1)

    def test_failure(self):
        """A failure is an error, and it leaves no folder that a later step or the cache could take."""
        def broken(work, out):
            build(work, out)
            raise tool.Failed("made up")

        def older(work, out):
            build(work, out)
            program(out / "bin/qemu-system-aarch64", "QEMU emulator version 10.0.12")

        def silent(work, out):
            build(work, out)
            (out / "bin/dtc").write_text("#!/bin/sh\nexit 1\n")

        def incomplete(work, out):
            build(work, out)
            (out / "bin/fdtput").unlink()

        for step, reason in ((broken, "made up"), (older, "is not version 10.0.13: QEMU"), (silent, "failed: .*dtc"),
                             (incomplete, "fdtput")):
            with self.subTest(reason), self.assertRaisesRegex((tool.Failed, OSError), reason):
                self.prepare(step)
            self.assertEqual(list(self.parent.iterdir()), [])
        with patch.object(tool, "NEEDED", ["no-such-program"]), \
                self.assertRaisesRegex(tool.Failed, "no-such-program is not in PATH"):
            self.prepare()
        # A folder of somebody else stays as it is.
        self.folder.mkdir()
        (self.folder / "file").touch()
        with self.assertRaisesRegex(tool.Failed, "has other files"):
            self.prepare()
        self.assertEqual([path.name for path in self.folder.iterdir()], ["file"])

    def test_exit_status(self):
        with patch("sys.argv", ["boot_tools.py", str(self.folder)]), patch.object(tool, "NEEDED", ["no-such-program"]), \
                self.assertRaises(SystemExit) as stopped:
            tool.main()
        self.assertIn("no-such-program", stopped.exception.code)   # a text means exit status 1

    def test_llvm(self):
        """Only the listed parts are taken, and tools/firmware.py finds one LLVM in them."""
        name = "LLVM-19.1.7-macOS-made-up"
        source = self.parent / name
        for path, line in (("bin/clang-19", "clang version 19.1.7"), ("bin/lld", "LLD 19.1.7"), ("bin/llvm-ar", "ar"),
                           ("bin/llvm-rc", "rc"), ("bin/lldb", "not used"), ("lib/clang/19/include/stdint.h", "text"),
                           ("lib/clang/19/lib/unused", "not used")):
            program(source / path, line)
        for link, target in (("clang", "clang-19"), ("lld-link", "lld"), ("ld.lld", "lld"), ("llvm-lib", "llvm-ar")):
            (source / "bin" / link).symlink_to(target)
        archive = self.parent / f"{name}.tar.xz"
        with tarfile.open(archive, "w:xz") as file:
            file.add(source, name)
        tool.take_llvm(archive, self.folder)
        found = {path.relative_to(self.folder).as_posix() for path in self.folder.rglob("*") if not path.is_dir()}
        self.assertEqual(found, {*(f"llvm/{part}" for part in tool.PARTS[:-1]), "llvm/lib/clang/19/include/stdint.h",
                                 *(f"bin/{link}" for link in tool.LINKS)})
        # The compiler of Xcode stays the first one in PATH.
        self.assertNotIn("bin/clang", found)
        with patch.dict(os.environ, PATH=f"{self.folder / 'bin'}{os.pathsep}{os.environ['PATH']}"):
            made = firmware.compiler(self.parent / "uefi")
        self.assertEqual((made / "clang").resolve(), self.folder / "llvm/bin/clang-19")
        for program_name, version in tool.LLVM_VERSIONS.items():
            self.assertIn(version, tool.run(self.folder / program_name))

    def test_foreign(self):
        """A library of Homebrew would be missing on the next machine."""
        listing = ("/tools/bin/qemu-system-aarch64:\n"
                   "\t/usr/lib/libz.1.dylib (compatibility version 1.0.0, current version 1.2.12)\n"
                   "\t/System/Library/Frameworks/Foundation.framework/Versions/C/Foundation (compatibility version 1.0.0)\n")
        self.assertEqual(tool.foreign(listing), [])
        brew = "/usr/local/opt/gettext/lib/libintl.8.dylib"
        self.assertEqual(tool.foreign(f"{listing}\t{brew} (compatibility version 13.0.0)\n"), [brew])
        self.assertEqual(tool.foreign("x:\n\t@rpath/libx.dylib (compatibility version 1.0.0)\n"), ["@rpath/libx.dylib"])


class Workflow(unittest.TestCase):
    """What .github/workflows/iokit.yml may keep, and where K5 runs."""
    @classmethod
    def setUpClass(cls):
        text = (ROOT / ".github/workflows/iokit.yml").read_text("utf8")
        cls.steps = re.split(r"(?m)^ {6}- ", text[text.index("    steps:\n"):])[1:]

    def find(self, text):
        found, = (index for index, step in enumerate(self.steps) if text in step)
        return found

    def test_cache(self):
        """Only the folder of the tools is kept, and nothing but this script was there before."""
        rows = [index for index, step in enumerate(self.steps) if "actions/cache" in step]
        restore, save = rows
        make = self.find("tools/boot_tools.py \"$RUNNER_TEMP/boot-tools\"")
        self.assertEqual([restore, make, save], [make - 1, make, make + 1])
        self.assertIn("actions/cache/restore@", self.steps[restore])
        self.assertIn("actions/cache/save@", self.steps[save])
        for index in rows:
            self.assertEqual(re.findall(r"(?m)^ +path: *(.*)$", self.steps[index]), ["${{ runner.temp }}/boot-tools"])
            # One key for one script and one kind of machine, and no older folder in its place
            self.assertIn("key: boot-tools-${{ matrix.runner }}-${{ hashFiles('tools/boot_tools.py') }}\n",
                          self.steps[index])
            self.assertNotIn("restore-keys", self.steps[index])
        for later in ("tools/link_kernel.py", "tools/hid_fetch.py", "tools/prelink.py"):
            self.assertLess(save, self.find(later), later)
        self.assertNotIn("upload-artifact", "".join(self.steps))

    def test_programs(self):
        """Every step of K5 finds all programs in the folders that it puts into PATH. This computer may have them
        anyway, so they are read from the code and compared with what the script provides."""
        have = {"bin": {Path(name).name for name in tool.VERSIONS} | set(tool.LINKS),
                "llvm/bin": {Path(name).name for name in tool.PARTS if name.startswith("bin/")}}
        self.assertLessEqual({*NEEDED, "ld.lld"}, have["bin"])
        scripts = []
        for step in self.steps:
            if "boot-tools/bin:" not in step:
                continue
            path, = re.findall(r'(?m)^ +export PATH="(.*):\$PATH"$', step)
            folders = [folder.removeprefix("$RUNNER_TEMP/boot-tools/") for folder in path.split(":")]
            names = re.findall(r"python3 (?:tools|tests)/(\w+)\.py", step)
            scripts += names
            need = used(*names)
            # These two compile for this computer, and for that the clang of Xcode is the right one.
            system = SYSTEM | {"clang"} if names in (["data_test"], ["switch_test"]) else SYSTEM
            absent = need.keys() - system - set().union(*(have[folder] for folder in folders))
            self.assertFalse({name: f"{need[name]}.py" for name in absent}, names)
        self.assertEqual(scripts, ["firmware", "test_kernel_boot", "test_virtual_board", "kernel_boot", "system_disk",
                                   "kernel_boot", "data_test", "switch_test", "system_disk", "kernel_boot", "stop_test"])
        # The reader of the code finds each way in which they are named.
        self.assertLessEqual({"lld-link", "llvm-lib", "llvm-rc", "make"}, used("firmware").keys())
        self.assertLessEqual({"qemu-system-aarch64", "mformat", "mcopy", "dtc"}, used("kernel_boot").keys())
        self.assertLessEqual({*NEEDED, "ld.lld", "clang"}, used("test_kernel_boot").keys())
        self.assertIn("mformat", used("qemu"))

    def test_every_machine(self):
        """Nothing of K5 is skipped on a kind of machine or ignored when it fails."""
        for text in ("tools/boot_tools.py", "tools/firmware.py", "tests/test_kernel_boot.py", "tools/kernel_boot.py"):
            index = next(i for i, step in enumerate(self.steps) if f"python3 {text}" in step)
            self.assertNotRegex(self.steps[index], r"(?m)^ +(if|continue-on-error):|\|\| *true")
            if text != "tools/boot_tools.py":
                self.assertIn("$RUNNER_TEMP/boot-tools/bin:$PATH", self.steps[index])
        self.assertNotIn("runner.arch", "".join(self.steps))


if __name__ == "__main__":
    unittest.main()
