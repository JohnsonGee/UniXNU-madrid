# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Read synthetic boot images back, and change them until each contradiction was refused once."""
import gzip
from pathlib import Path
import random
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

import sequence   # finds the tools
import boot_fixture as made
import boot_image
from boot_image import check

BOARD = made.BOARD
TOOL = Path(boot_image.__file__)


def put(data, offset, form, *values):
    data = bytearray(data)
    struct.pack_into(form, data, offset, *values)
    return bytes(data)


class BootImage(unittest.TestCase):
    def refuse(self, data, reason, **options):
        with self.assertRaisesRegex(ValueError, reason):
            check(data, BOARD, **options)

    def test_reads_every_version_back(self):
        firmware = made.shim(made.volume())
        for version in range(5):
            with self.subTest(version):
                data = made.image(version)
                found = check(data, BOARD, limit=len(data))
                self.assertEqual((found["header_version"], found["bytes"], found["page"]), (version, len(data), 4096))
                self.assertEqual(found["android"], "16.0.0, 2026-12")
                self.assertEqual(found["cmdline"], "log=1 debug=0x14e")
                self.assertEqual(found["firmware"], {"load": made.LOAD, "bytes": len(firmware), "volume": 256,
                                                     "volume_bytes": 0x3000})
                self.assertEqual(found["device_tree"]["compatible"][0], BOARD)
                for name, content in (("ramdisk", made.RAMDISK), ("kernel", None)):
                    part = found["parts"][name]
                    self.assertEqual(part["offset"] % 4096, 0)
                    if content:
                        self.assertEqual(data[part["offset"]:part["offset"] + part["bytes"]], content)
        # The optional parts, other pages, no ramdisk, and a kernel that is not compressed
        check(made.image(1, second=b"s" * 5000, recovery=b"r" * 5000, page=2048), BOARD)
        check(made.image(4, signature=b"s" * 4096, ramdisk=b""), BOARD)
        check(made.image(3, made.kernel(compress=False)), BOARD)
        # The older headers split a long command line.
        line = " ".join(f"option{i}={i}" for i in range(90))
        self.assertEqual(check(made.image(2, cmdline=line), BOARD)["cmdline"], line)

    def test_refuses_a_cut_image_at_every_length(self):
        for version in (0, 2, 4):
            data = made.image(version)
            for size in {*range(0, 1700, 7), *range(1700, len(data), 501), len(data) - 1}:
                with self.subTest(version=version, size=size), self.assertRaises(ValueError):
                    check(data[:size], BOARD)

    def test_refuses_sizes_that_disagree(self):
        new, old = made.image(4), made.image(1, recovery=b"r" * 100)
        self.refuse(new + b"\0", f"need {len(new)} bytes, the image has {len(new) + 1}")
        self.refuse(new[:-1], f"need {len(new)} bytes, the image has {len(new) - 1}")
        self.refuse(new, "the partition has 4096", limit=4096)
        kernel, = struct.unpack_from("<I", new, 8)
        self.refuse(put(new, 8, "<I", kernel - 2), "kernel is longer than its size")
        self.refuse(put(new, 8, "<I", kernel + 1), "device tree says it has")
        self.refuse(put(new, 8, "<I", 0), "no kernel")
        self.refuse(put(new, 8, "<I", 0xffffffff), "ends inside kernel")
        self.refuse(put(new, 12, "<I", len(made.RAMDISK) - 1), "ramdisk is longer than its size")
        self.refuse(put(new, 20, "<I", 1580), "version 4 has 1584")
        self.refuse(put(new, 40, "<I", 5), "unknown header version 5")
        self.refuse(put(new, 30, "<B", 1), "reserved fields")
        self.refuse(put(new, 3000, "<B", 1), "between the header and the kernel")
        self.refuse(put(old, 36, "<I", 4095), "impossible page size")
        self.refuse(put(old, 1636, "<Q", 4096), "recovery_dtbo is not where")
        self.refuse(put(old, 576, "<B", old[576] ^ 1), "checksum")
        self.refuse(b"VNDRBOOT" + new[8:], "not an Android boot image")

    def test_refuses_parts_that_overlap_in_memory(self):
        data = made.image(0)
        kernel_at, = struct.unpack_from("<I", data, 12)
        kernel, = struct.unpack_from("<I", data, 8)
        check(put(data, 20, "<I", kernel_at + kernel), BOARD)
        self.refuse(put(data, 20, "<I", kernel_at + kernel - 1), "kernel and ramdisk overlap")
        self.refuse(put(data, 32, "<I", kernel_at), "overlap in memory")

    def test_refuses_repeated_fields(self):
        self.refuse(made.image(cmdline="log=1 debug=0 log=0"), "has log more than once")
        self.refuse(made.image(0, cmdline="a" * 600 + " log=1 log=1"), "has log more than once")
        again = made.tree(BOARD, extra=[("compatible", b"xiaomi,other\0")])
        self.refuse(made.image(code=made.kernel(device_tree=again)), "Duplicate FDT property")
        self.refuse(made.image(2, made.kernel()), "two device trees")
        self.refuse(made.image(code=made.kernel() + made.tree(BOARD)), "device tree says it has")

    def test_refuses_text_without_an_end(self):
        data = made.image(4)
        self.refuse(put(data, 44, "1536s", b"a" * 1536), "command line has no end")
        self.refuse(put(data, 1000, "<B", 65), "bytes after its end")
        self.refuse(put(data, 44, "<B", 7), "not plain text")

    def test_refuses_another_phone(self):
        for names in (["xiaomi,popsicle", "qcom,sm8850"], ["qcom,sm8975"], []):
            self.refuse(made.image(code=made.kernel(device_tree=made.tree(*names))), f"not for {BOARD}")
        self.refuse(made.image(code=made.kernel(device_tree=b"")), "its phone is unknown")

    def test_refuses_firmware_that_bootshim_cannot_start(self):
        volume = made.volume()

        def with_firmware(firmware, **options):
            return made.image(code=made.kernel(firmware, **options))

        real = len(made.shim(volume))
        for compress in (True, False):
            self.refuse(with_firmware(made.shim(volume, size=real + 4096), compress=compress), "shorter than|cut off")
        self.refuse(with_firmware(made.shim(volume, size=real - 4096)), "longer than")
        self.refuse(with_firmware(made.shim(volume, size=1 << 40)), "impossible size")
        self.refuse(with_firmware(made.shim(volume, load=made.LOAD + 1)), "impossible load address")
        self.refuse(with_firmware(made.shim(volume, load=0)), "impossible load address")
        for firmware in (b"", b"short", put(made.shim(volume), 56, "4s", b"ARM!")):
            for compress in (True, False):
                self.refuse(with_firmware(firmware, compress=compress), "does not start with an ARM64 header")
        self.refuse(with_firmware(made.shim(volume)[:63]), "does not start with an ARM64 header")
        self.refuse(with_firmware(made.shim(bytes(0x3000))), "no UEFI volume")
        self.refuse(with_firmware(made.shim(b"\xff" * 0x3000 + b"_FVH")), "no UEFI volume")
        self.refuse(with_firmware(made.shim(put(volume, 32, "<Q", 0x4000))), "wrong size")
        self.refuse(with_firmware(made.shim(put(volume, 44, "<I", 0))), "header of the UEFI volume is damaged")
        packed = gzip.compress(made.shim(volume), mtime=0)
        self.refuse(made.image(code=packed[:-9]), "cut off")
        self.refuse(made.image(code=put(packed, len(packed) - 8, "<I", 0) + made.tree(BOARD)), "kernel is damaged")

    def test_damage_never_ends_in_another_error(self):
        """Any damage has to be refused or to leave a complete image. It must not stop the tool."""
        chance = random.Random(8975)
        images = [made.image(version, made.kernel(compress=False, device_tree=b"" if version == 2 else None))
                  for version in range(5)]
        for _ in range(4000):
            data = bytearray(chance.choice(images))
            # Mostly the headers and the device tree, where the numbers are
            for _ in range(chance.randint(1, 4)):
                place = chance.choice((chance.randrange(1700), 4096 + chance.randrange(400), chance.randrange(len(data)),
                                       16384 + chance.randrange(4096)))
                data[place % len(data)] = chance.choice((0, 1, 127, 128, 255, chance.randrange(256)))
            try:
                check(bytes(data), BOARD)
            except ValueError:
                pass

    def test_command_line(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "boot.img"
            for data, code, said in ((made.image(), 0, '"header_version": 4'), (made.image()[:-1], 1, "the parts need")):
                path.write_bytes(data)
                done = subprocess.run([sys.executable, TOOL, path, "--limit", "0x6000000"], capture_output=True, text=True)
                self.assertEqual(done.returncode, code, done.stderr)
                self.assertIn(said, done.stdout + done.stderr)

    @unittest.skipUnless(shutil.which("mkbootimg"), "mkbootimg of the Android project is not installed")
    def test_the_fixture_is_what_mkbootimg_writes(self):
        """The reader and the fixture come from one reading of the format. This is the second opinion."""
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            for version in range(5):
                with self.subTest(version):
                    code = made.kernel(device_tree=b"") if version == 2 else made.kernel()
                    line = " ".join(f"option{i}={i}" for i in range(60))
                    recovery = b"r" * 5000 if version in (1, 2) else b""
                    files = {"kernel": code, "ramdisk": made.RAMDISK}
                    if recovery:
                        files["recovery_dtbo"] = recovery
                    if version == 2:
                        files["dtb"] = made.tree(BOARD)
                    command = ["mkbootimg", "--header_version", str(version), "--os_version", "16.0.0",
                               "--os_patch_level", "2026-12", "--cmdline", line, "-o", folder / "boot.img"]
                    for key, content in files.items():
                        (folder / key).write_bytes(content)
                        command += [f"--{key}", folder / key]
                    if version < 3:
                        command += ["--pagesize", "4096", "--base", "0x10000000", "--kernel_offset", "0x8000",
                                    "--ramdisk_offset", "0x1000000", "--second_offset", "0xf00000", "--tags_offset",
                                    "0x100", "--dtb_offset", "0x1f00000", "--board", "madrid"]
                    done = subprocess.run(command, capture_output=True, text=True)
                    self.assertEqual(done.returncode, 0, done.stderr)
                    written = (folder / "boot.img").read_bytes()
                    self.assertEqual(written, made.image(version, cmdline=line, recovery=recovery))
                    check(written, BOARD)


if __name__ == "__main__":
    unittest.main()
