# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Exercise the IOKit adapter with the actual board, protocol and stream code."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from sequence import INCLUDE, PACKAGE, ROOT, compile_all


class Digitizer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(temp.cleanup)
        out = Path(temp.name)
        for name in ("IOKit/IOLib.h", "IOKit/IOWorkLoop.h", "IOKit/hid/IOHIDDevice.h", "libkern/OSKextLib.h",
                     "libkern/c++/OSNumber.h", "libkern/c++/OSString.h", "libkern/c++/OSSymbol.h"):
            header = out / name
            header.parent.mkdir(parents=True, exist_ok=True)
            header.touch()
        flags = ["-O1", "-g"]
        if sys.platform != "win32":
            flags.extend(["-fsanitize=address,undefined", "-fno-sanitize-recover=all"])
        sources = [PACKAGE / f"{name}.c" for name in ("board/Board", "touch/Goodix", "touch/TouchStream")]
        objects = compile_all([*sources, ROOT / "tests/digitizer.cpp"], flags, out, [out, *INCLUDE])
        cls.program = out / "digitizer.exe"
        subprocess.run(["clang++", *flags, *objects, "-o", cls.program], check=True)

    def test_two_screens(self):
        subprocess.run([self.program], check=True, timeout=30)

    def test_registration_failure_after_construction(self):
        subprocess.run([self.program, "post"], check=True, timeout=30)


if __name__ == "__main__":
    unittest.main()
