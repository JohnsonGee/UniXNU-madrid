# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Run board code against the simulated hardware of tests/*.cpp and build it for the kernel."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

from build import ART, BOARD, GENERIC, INCLUDE, KERNEL_FLAGS, KITS, PACKAGE, PROVIDED, SOC, compile_all, symbols

WINDOWS = sys.platform == "win32"
# Windows programs are linked without a C library, which the kernel does not have either.
HOST_FLAGS = ["--target=x86_64-pc-windows-msvc", "-ffreestanding", "-fno-stack-protector"] if WINDOWS else ["-fPIC"]


def not_in_path(*names):
    """The programs that are not in PATH, for the reason of a skipped test."""
    return [name for name in names if not shutil.which(name)]


def shared_library(out, name, objects, exports=()):
    """Link objects for ctypes and return the path."""
    library = Path(out) / (name + (".dll" if WINDOWS else ".so"))
    if WINDOWS:
        command = ["ld.lld.exe", "-flavor", "link", "/dll", "/noentry", "/nodefaultlib",
                   *(f"/export:{name}" for name in exports), f"/out:{library}", *objects]
    else:
        command = ["clang", "-dynamiclib" if sys.platform == "darwin" else "-shared", *objects, "-o", library]
    subprocess.run(command, check=True)
    return library


class Sequence(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.out = Path(temp.name)

    def simulate(self, name, sources=None, include=()):
        """Run tests/NAME.cpp, which damages every access once, with all board code or with the given sources.

        Returns the number of damaged runs and how many of them reported a failure."""
        sources = [*([*BOARD, *ART, *GENERIC] if sources is None else sources), ROOT / f"tests/{name}.cpp"]
        include = [*INCLUDE, ROOT / "tests", *include]
        if WINDOWS:
            objects = compile_all(sources, ["-O2", *HOST_FLAGS], self.out, include)
            library = shared_library(self.out, "simulation", objects, ["mdr_power_test"])
            # Load it in a child, so the library is free again before the directory is removed.
            command = [sys.executable, "-c", "import ctypes, sys\ncounts = (ctypes.c_uint * 2)()\n"
                       "line = ctypes.CDLL(sys.argv[1]).mdr_power_test(counts)\nprint(line, 0, *counts)", library]
        else:
            flags = ["-O1", "-g", "-fsanitize=address,undefined", "-fno-sanitize-recover=all"]
            objects = compile_all(sources, flags, self.out, include)
            command = [self.out / "simulation"]
            subprocess.run(["clang++", *flags, *objects, "-o", *command], check=True)
        result = subprocess.run(command, capture_output=True, text=True, timeout=300)
        self.assertEqual(result.stderr, "")
        line, rule, runs, failures = map(int, result.stdout.split())
        self.assertEqual((line, rule), (0, 0), f"line in {name}.cpp, broken rule in the model")
        return runs, failures
