# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Publish the partitions of a made-up device to a small IOKit and read them back, one of them with its tree."""
from pathlib import Path
import random
import struct
import subprocess
import sys
import tempfile
import unittest

from sequence import INCLUDE, PACKAGE, ROOT, compile_all
from storage_fixture import contents, entry, table
import system_disk


class BlockDevice(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(temp.cleanup)
        out = Path(temp.name)
        for name in ("IOKit/IOBSD.h", "IOKit/IOLib.h", "IOKit/IOMemoryDescriptor.h", "IOKit/IOWorkLoop.h",
                     "IOKit/storage/IOBlockStorageDevice.h", "libkern/OSKextLib.h",
                     "libkern/c++/OSIterator.h", "libkern/c++/OSNumber.h", "libkern/c++/OSString.h",
                     "libkern/c++/OSSymbol.h", "libkern/crypto/sha2.h"):
            header = out / name
            header.parent.mkdir(parents=True, exist_ok=True)
            header.touch()
        # The superclass, of which the stand-in in block_device.cpp has the rest
        (out / "IOKit/storage/IOBlockStorageDevice.cpp").write_text(
            "#define super IOService\nOSDefineMetaClassAndAbstractStructors(IOBlockStorageDevice,IOService)\n")
        flags = ["-O1", "-g"]
        if sys.platform != "win32":
            flags.extend(["-fsanitize=address,undefined", "-fno-sanitize-recover=all"])
        sources = [PACKAGE / f"links/{name}.c" for name in ("StorageQueue", "PartitionTable", "StorageDisk",
                                                               "HashTree", "Sha256")]
        # The program has a C library, unlike the other users of the fixture.
        cls.program = out / "block_device.exe"
        objects = compile_all([*sources, ROOT / "tests/storage_fixture.c", ROOT / "tests/block_device.cpp"],
                              [*flags, "-DTEST_PROGRAM"], out, [out, *INCLUDE])
        threads = [] if sys.platform == "win32" else ["-pthread"]
        subprocess.run(["clang++", *flags, *threads, *objects, "-o", cls.program], check=True)
        units = {0: (table([entry("super", 6, 30), entry("userdata", 31, 58)], 64), 4096),
                 1: (table([entry("xbl_a", 34, 99), entry("xbl_b", 100, 166)], 200, 512), 512),
                 2: (table([entry("ios", 6, 305), entry("ios.tree", 306, 309)], 320), 4096),
                 4: (bytearray(4 * 4096), 4096)}
        # 300 blocks, 3 blocks with their digests and one above these
        system = random.Random(3).randbytes(300 * 4096)
        digests, last = system_disk.tree(system_disk.digests(system))
        units[2][0][6 * 4096:310 * 4096] = system + digests
        cls.arguments = [(struct.pack("<Q", 300) + last).hex()]
        for number, (data, block) in units.items():
            image = out / f"unit{number}"
            image.write_bytes(contents(data, block, number) if number < 2 else data)
            cls.arguments += [str(number), str(block), image]

    def test_partitions(self):
        done = subprocess.run([self.program, "run", *self.arguments], check=True, timeout=60, stdout=subprocess.PIPE,
                              text=True)
        self.assertEqual(done.stdout.split(), ["6", "super", "userdata", "xbl_a", "xbl_b", "ios", "ios.tree"])

    def test_registration_failure_after_construction(self):
        subprocess.run([self.program, "post", *self.arguments], check=True, timeout=60, stdout=subprocess.PIPE)


if __name__ == "__main__":
    unittest.main()
