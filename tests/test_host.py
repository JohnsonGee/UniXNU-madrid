# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""The two machines that build the kernel: nothing changes on macOS, and Linux gets the target of this board."""
import io
import json
from pathlib import Path
import shutil
import struct
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

from build import TRIPLE, UNIXNU
import host
import iokit
import linux_toolchain

UPSTREAM = {"CLT_PREFIX": "/clt", "DARWIN_TRIPLE": "arm64-apple-ios17.0", "UNIXNU_SDK_VERSION": "17.0",
            "CROSS_EXTRA_FLAGS": "", "CROSS_CLANG": "/llvm/clang", "CCC_OVERRIDE_OPTIONS": "# +-w"}


class Host(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.ctx = SimpleNamespace(tree=self.folder / "tree")
        self.script = self.ctx.tree / "scripts/linux/prepare-xnu.py"
        self.script.parent.mkdir(parents=True)
        shutil.copy(UNIXNU / "scripts/linux/prepare-xnu.py", self.script)

    def on(self, macos, **options):
        """Run as on one of the machines."""
        for name, value in {"MACOS": macos, **options}.items():
            change = patch.object(host, name, value)
            change.start()
            self.addCleanup(change.stop)

    def test_macos(self):
        self.on(True)
        host.require_kernel()
        self.assertEqual(host.driver("build", "kernel"), [UNIXNU / "unixnu", "build", "kernel"])
        self.assertEqual((host.kernel_env(self.ctx), host.reference_env(self.ctx)), ({}, {}))
        self.assertEqual(self.script.read_bytes(), (UNIXNU / "scripts/linux/prepare-xnu.py").read_bytes())

    def test_hid_headers(self):
        """The SDK of macOS has them. On Linux a changed file is refused."""
        include = self.folder / "include"
        (include / "IOKit").mkdir(parents=True)
        self.on(True)
        host.hid_headers(self.ctx.tree, include)
        self.assertEqual(list(include.iterdir()), [include / "IOKit"])
        self.on(False, urlopen=lambda url, timeout: io.BytesIO(b"other"))
        with self.assertRaisesRegex(SystemExit, "another file"):
            host.hid_headers(self.ctx.tree, include)

    def test_target(self):
        self.on(False)
        env = host.kernel_env(self.ctx, lambda ctx: dict(UPSTREAM))
        self.assertEqual((env["DARWIN_TRIPLE"], env["UNIXNU_SDK_VERSION"]), (TRIPLE, "27.0"))
        self.assertEqual((env["CROSS_CLANG"], env["CLT_PREFIX"]), ("/llvm/clang", "/clt"))
        self.assertIn("-fptrauth-function-pointer-type-discrimination", env["CROSS_EXTRA_FLAGS"])
        self.assertEqual(self.script.read_text("utf8").count(f"'-target', '{TRIPLE}', '-arch', 'arm64e'"), 1)

    def test_upstream_names(self):
        """Fails when a new pin of UniXNU renames what this replaces."""
        source = (UNIXNU / "scripts/unixnu/kernel.py").read_text("utf8")
        self.assertIn("env.update(linux_env(ctx))", source)
        for name in UPSTREAM:
            self.assertIn(f"'{name}': ", source)
        script = (UNIXNU / "scripts/build-xnu-4k-baseline.sh").read_text("utf8")
        start = script.index('if [ "$(uname -s)" = Linux ]; then')
        given = script[start:script.index("\nfi\n", start)]
        with patch.object(iokit.kernel, "linux_env", lambda ctx: dict(UPSTREAM)):
            self.on(False)
            env = host.reference_env(self.ctx)
        for name in ("PLATFORM", "HOST_CC", "MIGCOM", *(v.partition("=")[0] for v in env["MAKEFLAGS"].split())):
            self.assertIn(name + "=", given)
        self.assertEqual(given.count("="), 2 + 3 + 6)   # two of the shell, and no variable that is missing here
        self.assertEqual(env["CCC_OVERRIDE_OPTIONS"].split()[:2], ["#", "+-w"])
        reference = (UNIXNU / "scripts/build-fileset-release-reference.py").read_text("utf8")
        self.assertEqual(reference.count(f" {host.LTO_FLAG}'"), 1)

    def test_driver(self):
        """On Linux the kernel step of UniXNU sees the environment of this board."""
        self.on(False, require_kernel=lambda: None)
        command = host.driver("status")
        self.assertEqual(command, [sys.executable, Path(host.__file__).resolve(), "status"])
        seen = []
        kernel = iokit.kernel
        with patch.object(kernel, "linux_env", lambda ctx: dict(UPSTREAM)), \
                patch.object(iokit.cli, "main", lambda: seen.append(kernel.linux_env(self.ctx))):
            host.main()
        self.assertEqual(seen[0]["DARWIN_TRIPLE"], TRIPLE)

    def test_toolchain(self):
        """A toolchain from other patches is refused."""
        self.on(False)
        with patch.object(sys, "platform", "win32"), self.assertRaisesRegex(SystemExit, "Xcode"):
            host.require_kernel()
        stamp = self.folder / host.STAMP
        with patch.object(sys, "platform", "linux"), patch.dict("os.environ", UNIXNU_TOOLCHAIN=str(self.folder)):
            with self.assertRaisesRegex(SystemExit, "missing or old"):
                host.require_kernel()
            stamp.write_text(json.dumps(host.recipe()))
            host.require_kernel()
            stamp.write_text(json.dumps({**host.recipe(), "unixnu": "0" * 40}))
            with self.assertRaisesRegex(SystemExit, "missing or old"):
                host.require_kernel()

    def test_kernel_abi(self):
        """The compiler and the linker for LTO get the flag, and an object without it is refused."""
        self.assertIn(f"-mllvm {host.KERNEL_ABI}", host.FLAGS)
        self.assertIn(f"-mllvm,{host.KERNEL_ABI}", host.LTO_EDIT)
        self.assertIn(f'KernelABI("{host.KERNEL_ABI[1:]}"', (host.PATCHES / "llvm-kernel-abi.patch").read_text("utf8"))
        path = self.folder / "a.o"
        path.write_bytes(struct.pack("<3I", 0xfeedfacf, 0x100000c, 0xc0000002) + bytes(20))
        linux_toolchain.check_abi(path)
        for subtype in (0x80000002, 2, 0):
            path.write_bytes(struct.pack("<3I", 0xfeedfacf, 0x100000c, subtype) + bytes(20))
            with self.subTest(subtype=subtype), self.assertRaisesRegex(ValueError, "a.o"):
                linux_toolchain.check_abi(path)

    def steps(self, *command):
        with patch.object(linux_toolchain, "plain_run", lambda command, **_: done.append([*map(str, command)])):
            done = []
            linux_toolchain.run(command)
        return done

    def test_toolchain_steps(self):
        """Each change finds its place in the steps of UniXNU."""
        setup = (UNIXNU / "scripts/linux/setup-toolchain.py").read_text("utf8")
        for name in ("HERE / 'llvm-xnu-builtin-type.patch'])", "HERE / 'iig-port-darwin-target.patch'])",
                     "'install-clang-resource-headers'])", "'--disable-lto-support'"):
            self.assertEqual(setup.count(name), 1, name)
        own = sorted(host.PATCHES.glob("*.patch"))
        applied = []
        for upstream in ("llvm-xnu-builtin-type", "iig-port-darwin-target"):
            first, second = self.steps("git", "-C", "/src", "apply", f"/unixnu/{upstream}.patch")
            self.assertEqual(first[:4], second[:4])
            applied += second[4:]
        self.assertEqual(sorted(applied), [str(path) for path in own])
        self.assertIn("install-LTO", self.steps("ninja", "install-clang", "install-clang-resource-headers")[0])
        configure, = self.steps("./configure", "--prefix=/t/CommandLineTools/usr", "--disable-lto-support", "--x")
        self.assertEqual(configure[2:], ["--enable-lto-support", "--with-llvm-config=/t/llvm/bin/llvm-config",
                                         "--disable-xar-support", "--x"])


if __name__ == "__main__":
    unittest.main()
