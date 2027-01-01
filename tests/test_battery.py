# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Run iokit/Battery.cpp, its lock and its threads on stand-ins for XNU."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from sequence import INCLUDE, ROOT

HEADERS = ("IOKit/IOLib.h", "IOKit/IOLocks.h", "IOKit/IOService.h", "IOKit/pwr_mgt/IOPM.h",
           "IOKit/pwr_mgt/IOPMPowerSource.h", "kern/clock.h", "kern/thread.h")


class Battery(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(temp.cleanup)
        out = Path(temp.name)
        for name in HEADERS:
            header = out / "xnu" / name
            header.parent.mkdir(parents=True, exist_ok=True)
            header.write_text("#pragma once\n", encoding="ascii")
        cls.program = out / "battery.exe"
        flags = [] if sys.platform == "win32" else ["-pthread"]
        subprocess.run(["clang++", "-std=c++20", "-O1", "-g", "-Wall", "-Wextra", "-Werror", "-Wno-unused-parameter",
                        "-Wno-c99-designator", "-Wno-unused-function", *flags, f"-I{out / 'xnu'}",
                        *(f"-I{path}" for path in INCLUDE),
                        ROOT / "tests/battery.cpp", "-o", cls.program], check=True)

    def run_case(self, name):
        # Several times, because the order of the threads differs.
        for _ in range(3):
            done = subprocess.run([self.program, name], capture_output=True, text=True, timeout=60)
            self.assertEqual((done.returncode, done.stdout), (0, "done\n"), done.stderr)

    def test_gauge(self):
        """Without modules it reports what the gauge says."""
        self.run_case("gauge")

    def test_absent(self):
        """It gives up if the bus never opens."""
        self.run_case("absent")

    def test_modules(self):
        """Module threads, messages, interrupts and reports share one lock."""
        self.run_case("modules")

    def test_no_link(self):
        """The modules run without the firmware."""
        self.run_case("no_link")

    def test_stopped(self):
        """After a fault in a module only the battery goes on."""
        self.run_case("stopped")


if __name__ == "__main__":
    unittest.main()
