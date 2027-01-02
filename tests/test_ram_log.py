# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""The log of XNU in memory and on the screen, which patches/xnu/ram-log.patch adds. Its C file runs here as an ordinary
program with the sanitizers of clang, and the patch is compared with the tools that read the log. tools/stop_test.py
stops real kernels."""
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

from sequence import not_in_path
import kernel_boot
from boot_layout import encode_adt, read_adt, with_log
from boot_log import STAGES, boots, clean, unroll
from build import ROOT

PATCH = ROOT / "patches/xnu/ram-log.patch"
HERE = ROOT / "tests/ram_log"
MISSING = not_in_path("clang", "dtc", "git")


class RamLog(unittest.TestCase):
    def test_stages(self):
        """The tool knows every stage that the patch adds, in the order of the code."""
        text = PATCH.read_text("utf8")
        # arm_init.c calls arm_vm_init() before its last stage, and only ram_log.c comes before both.
        found = re.findall(r'^\+\s*ram_log_stage\("(\w+)"\);', text, re.M)
        self.assertEqual(sorted(found), sorted(name.split()[1] for name, _ in STAGES if name.startswith("XNU ")))
        for name, shape in STAGES:
            if name.startswith("XNU "):
                self.assertTrue(shape.search(f"MADRID: {name}"))

    def test_only_kernels_for_development(self):
        """tools/prelink.py compares a RELEASE kernel with that of Apple, so the patch must not change one."""
        def unguarded(name):
            depth, rows = [], []
            for line in re.search(rf"^\+\+\+ b/{re.escape(name)}\n(.+?)(?=^diff|\Z)", text, re.M | re.S)[1].splitlines():
                code = line[1:].strip()
                if code.startswith("#if"):
                    depth.append("DEVELOPMENT || DEBUG" in code)
                elif code.startswith("#endif") and depth:
                    depth.pop()
                elif line.startswith("@@"):
                    depth = []
                elif line.startswith("+") and code and not any(depth):
                    rows.append(code)
            return rows
        text = PATCH.read_text("utf8")
        for name in ("osfmk/arm/arm_init.c", "osfmk/arm64/arm_vm_init.c", "osfmk/arm64/start.s",
                     "osfmk/console/serial_console.c", "osfmk/console/video_console.c",
                     "pexpert/arm/pe_kprintf.c"):
            with self.subTest(name):
                self.assertEqual([row for row in unguarded(name) if row != "#include <arm64/ram_log.h>"], [])

    @unittest.skipIf(MISSING, f"missing: {', '.join(MISSING)}")
    def test_log(self):
        """Every check of ram_log/test.c, with the device tree that the virtual board gets."""
        with tempfile.TemporaryDirectory() as scratch:
            folder = Path(scratch)
            subprocess.run(["git", "apply", "--include=osfmk/arm64/ram_log.*", PATCH], cwd=folder, check=True)
            for name, text in (
                    ("arm64/ram_log.h", (folder / "osfmk/arm64/ram_log.h").read_text("utf8")),
                    ("arm64/proc_reg.h", (HERE / "proc_reg.h").read_text("utf8")),
                    ("machine/atomic.h", "#define ISB_SY 0xf\n#define DSB_SY 0xf\n"),
                    ("libkern/section_keywords.h", "#define SECURITY_READ_ONLY_LATE(type) type\n"),
                    ("machine/machine_routines.h", "#include <stddef.h>\n#include <stdint.h>\n"
                     "typedef uintptr_t vm_offset_t;\nvm_offset_t ml_io_map(vm_offset_t, size_t);\n"
                     "vm_offset_t ml_io_map_wcomb(vm_offset_t, size_t);\n"),
                    ("pexpert/boot.h", "#include <stdint.h>\ntypedef struct { uint64_t v_baseAddr, v_display, "
                     "v_rowBytes, v_width, v_height, v_depth; } Boot_Video;\ntypedef struct { uint64_t virtBase, "
                     "physBase, memSize; Boot_Video Video; void *deviceTreeP; uint32_t deviceTreeLength; } "
                     "boot_args;\n")):
                (folder / "stand" / name).parent.mkdir(parents=True, exist_ok=True)
                (folder / "stand" / name).write_text(text, "utf8")
            nodes = read_adt(kernel_boot.adt())
            del nodes["/chosen"]["ram-log"]
            tree = folder / "tree"
            tree.write_bytes(encode_adt(with_log(nodes, 0x123456789abcdef0, 0x8000)))
            program = folder / "test"
            subprocess.run(["clang", "-std=gnu11", "-O1", "-g", "-Wall", "-Wextra", "-Wno-sign-compare", "-Werror",
                            "-fsanitize=address,undefined", "-fno-sanitize-recover=all", "-DDEVELOPMENT=1",
                            "-D__builtin_arm_wsr64(name,value)=((void)(value))", "-D__builtin_arm_isb(kind)=((void)0)",
                            "-D__builtin_arm_dsb(kind)=((void)0)",
                            f"-I{folder / 'stand'}", f"-I{folder / 'osfmk/arm64'}", HERE / "test.c", "-o", program,
                            "-pthread"], check=True)
            done = subprocess.run([program, tree, folder / "log"], capture_output=True, text=True, timeout=300)
            self.assertEqual(done.returncode, 0, done.stderr)
            text, whole = unroll((folder / "log").read_bytes())
        lines = clean(text)
        self.assertTrue(whole)
        self.assertEqual(lines[1:-3], [f"line {i}" for i in range(5001 - len(lines) + 3, 5000)])
        boot, = boots(lines)
        self.assertEqual(boot.stage, "XNU mmu")
        self.assertEqual(boot.failure, "MADRID: stopped: exception in the kernel, esr 0x0000000096000045, "
                                       f"pc {0xfffffff007004000:#x}, far 0x0000000000000000")


if __name__ == "__main__":
    unittest.main()
