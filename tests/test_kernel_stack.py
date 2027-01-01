# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Compare unixnu_kernel_stack_shift with the stacks that the pinned XNU really allocates.

Needs the source of XNU like class Xnu of test_virtual_board.py."""
from ctypes import CDLL, c_uint
import json
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

from sequence import HOST_FLAGS, ROOT, shared_library
from build import UNIXNU
import iokit
from test_virtual_board import XNU, apply, patches

STACK, PARAM, BOARD = "osfmk/kern/stack.c", "osfmk/mach/arm/vm_param.h", "pexpert/pexpert/arm64/BCM2837.h"
PAIRS = UNIXNU / "kits/XnuPrelink/fixtures/fileset-24A446-v57ap-symbols.json"


def function(text, name):
    found = re.findall(rf"^static (?:inline )?\w+\n{name}\([^;]*?\)\n{{.*?^}}\n", text, re.M | re.S)
    assert len(found) == 1, name
    return found[0]


class KernelStack(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        commit = iokit.pins()["xnu"]
        if subprocess.run(["git", "-C", XNU, "cat-file", "-e", f"{commit}^{{commit}}"], capture_output=True).returncode:
            raise unittest.SkipTest(f"no source of XNU {commit[:12]} in {XNU}, see MDR_XNU")
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(temp.cleanup)
        cls.out = Path(temp.name)
        source = subprocess.run(["git", "-C", XNU, "archive", commit, STACK, PARAM], check=True, capture_output=True)
        subprocess.run(["tar", "-x", "-C", cls.out], input=source.stdout, check=True)
        names = STACK, PARAM, BOARD
        rows = [path for path in patches() if any(f"b/{name}" in path.read_text("utf8") for name in names)]
        apply(cls.out, rows, *(f"--include={name}" for name in names))
        text = (cls.out / STACK).read_text("utf8")
        size = re.search(r"^#if KASAN\n.*?^#endif /\* KERNEL_STACK_MULTIPLIER \*/\n.*?^#endif.*?\n",
                         (cls.out / PARAM).read_text("utf8"), re.M | re.S)
        variables = [line for line in text.splitlines() if not line.startswith("\t")
                     and ("SECURITY_READ_ONLY_LATE(" in line or "unixnu_kernel_stack_shift" in line)]
        (cls.out / "stack_parts.h").write_text("\n".join([size[0], *variables, *(
            function(text, name) for name in ("roundup_pow2", "stack_init", "stack_alloc_internal"))]), "utf8")

    def build(self, name, *flags):
        """A function that returns the three results of tests/kernel_stack.c, or the message of the compiler."""
        object_file = self.out / f"{name}.o"
        done = subprocess.run(["clang", "-std=gnu11", "-O1", *HOST_FLAGS, *flags, f"-I{self.out}",
                               f"-I{self.out / 'pexpert'}", "-c", ROOT / "tests/kernel_stack.c", "-o", object_file],
                              capture_output=True, text=True)
        if done.returncode:
            return done.stderr
        library = CDLL(str(shared_library(self.out, name, [object_file])))

        def run(pages=0, shift=0):
            result = (c_uint * 3)()
            library.kernel_stack_check(pages, shift, result)
            return tuple(result)
        return run

    def test_shift(self):
        """The low bits of sp are the room that is left, for every stack and every depth."""
        run = self.build("pages16k", "-DXNU_ARM64_16K_PAGES=1")
        self.assertEqual(run(), (14, 16384, 0))
        self.assertEqual(run(pages=2), (15, 32768, 0))   # kernel_stack_pages=2
        # Neither the shift of other boards nor that of a page of 4 KiB describes these stacks.
        for shift in (15, 12):
            self.assertTrue(run(shift=shift)[2])

    def test_other_sizes(self):
        """A larger stack changes the shift with it. Where guard pages break the alignment, XNU does not compile."""
        run = self.build("twice", "-DXNU_ARM64_16K_PAGES=1", "-DKERNEL_STACK_MULTIPLIER=2")
        self.assertEqual(run(), (15, 32768, 0))
        for flags in ([], ["-DXNU_ARM64_16K_PAGES=1", "-DKASAN=1"]):
            self.assertIn("guard pages misalign the stacks", self.build("refused", *flags))

    def test_name(self):
        """The pinned pairs of V57AP bind this one name, and the kernel defines it once as an int like PAGE_SHIFT."""
        sites = json.loads(PAIRS.read_text("utf8"))["sites"]
        self.assertEqual([site["native_symbol"] for site in sites], ["_unixnu_kernel_stack_shift"])
        text = (self.out / STACK).read_text("utf8")
        found = re.findall(r"^SECURITY_READ_ONLY_LATE\((\w+)\)\s+unixnu_kernel_stack_shift;$", text, re.M)
        self.assertEqual(found, ["int"])
        self.assertIn("\nextern int PAGE_SHIFT_CONST;\n", (self.out / PARAM).read_text("utf8"))


if __name__ == "__main__":
    unittest.main()
