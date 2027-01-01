# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Check the thunks that lead from the kernel into IOHIDFamily. Apple's fileset is not needed."""
from hashlib import sha256
import json
from pathlib import Path
import shutil
from struct import pack, pack_into
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

from build import KERNEL_FLAGS, UNIXNU, compile_all, symbols
import hid_bindings as hid

KERNEL, SLIDE = 0xfffffff007804000, 0xfffffff00a0012c8
START, FREE = "__ZN11IOHIDDevice5startEP9IOService", "__ZNK11IOHIDDevice4freeEv"
TABLE = {START: 0xfffffff009123450, FREE: 0xfffffff009fffffc}


def thunk(at, target):
    pages = (SLIDE >> 12) - (at + 4 >> 12)
    return pack("<9I", 0xd503245f, 0x90000010 | (pages & 3) << 29 | (pages >> 2 & 0x7ffff) << 5,
                0xf9400210 | (SLIDE & 4095) // 8 << 10,
                *(word | (target >> 16 * i & 0xffff) << 5
                  for i, word in enumerate((0xd2800011, 0xf2a00011, 0xf2c00011, 0xf2e00011))), 0x8b110210, 0xd61f0200)


class Image:
    def __init__(self, table):
        self.code, self.symbols = bytearray(), {"_vm_kernel_slide": SLIDE, "_other": KERNEL}
        for name, target in table.items():
            at = KERNEL + len(self.code)
            self.symbols[hid.PREFIX + name] = at
            self.code += thunk(at, target)

    def read(self, address, size):
        return bytes(self.code[address - KERNEL:address - KERNEL + size])


class Bindings(unittest.TestCase):
    def test_table(self):
        """The committed table holds every method that the class of the digitizer inherits."""
        table = hid.read()
        self.assertEqual(len(table), 51)
        for name in ("__ZN11IOHIDDeviceC2EPK11OSMetaClass", "__ZN11IOHIDDeviceD2Ev", START):
            self.assertIn(name, table)
        self.assertEqual(hid.render({**table, hid.METACLASS: 8}), hid.PATH.read_text("utf8"))
        # The family has less than 2 MiB of code.
        self.assertLess(max(table.values()) - min(table.values()), 2 << 20)

    def test_rejected_tables(self):
        text = hid.render({**TABLE, hid.METACLASS: 8})
        self.assertEqual(hid.read(text), TABLE)
        row = text.splitlines()[-1] + "\n"
        for bad in (text.replace("bti c", "nop"), text + row, text.replace(row, ""), text + "nop\n",
                    text.replace("0xfffffff009123450", "0xfffffff009123452"), text.replace("0xfffffff0", "0x0"),
                    hid.HEADER,
                    text + row.replace("4free", "10gMetaClass").replace("__ZNK", "__ZN").replace("Ev", "E")):
            if bad == text.replace(row, ""):
                self.assertEqual(len(hid.read(bad)), 1)
                continue
            with self.assertRaises(ValueError):
                hid.read(bad)
        # Each of these passes all other conditions of the table.
        first, last = text[len(hid.HEADER):].splitlines(keepends=True)
        twice = first.replace("0xfffffff009123450", "0xfffffff009123460")
        metaclass = f"HID_THUNK {hid.PREFIX}{hid.METACLASS}, 0xfffffff009000000\n"
        for name, bad in (("macro", text.replace("bti c", "bti j")), ("order", hid.HEADER + last + first),
                          ("two addresses", hid.HEADER + first + twice + last),
                          ("data", hid.HEADER + metaclass + first + last)):
            with self.subTest(name), self.assertRaises(ValueError):
                hid.read(bad)
        for names in (TABLE, {**TABLE, "_other": 4, hid.METACLASS: 8}):
            with self.assertRaises(ValueError):
                hid.render(names)

    def test_redirect(self):
        text = (f"\tbl\t{START}\n\t.quad\t{FREE}@AUTH(ia,4660,addr)\n\t.quad\t__ZN15MdrDigitizer5startEP9IOService\n"
                "\t.asciz\t\"IOHIDDevice\"\n")
        result = hid.redirect(text, TABLE)
        self.assertEqual(result, text.replace("__ZN11", "_MdrLate__ZN11").replace("__ZNK11", "_MdrLate__ZNK11"))
        for bad in (text.replace(FREE, START), text + f"\tadrp x1, {hid.METACLASS}@PAGE\n"):
            with self.assertRaises(ValueError):
                hid.redirect(bad, TABLE)

    def test_linked_thunks(self):
        bindings = {**TABLE, hid.METACLASS: 0xfffffff00b000000}
        image = Image(TABLE)
        self.assertEqual(hid.check(image, image.symbols, bindings), 2)
        for index in range(0, len(image.code), 4):
            for flip in (1, 1 << 5, 1 << 29):
                broken = Image(TABLE)
                word = int.from_bytes(broken.code[index:index + 4], "little") ^ flip
                pack_into("<I", broken.code, index, word)
                with self.assertRaises(ValueError):
                    hid.check(broken, broken.symbols, bindings)
        for bad in (TABLE, {**bindings, START: TABLE[FREE]}, {**bindings, "_more": 4}):
            with self.assertRaises(ValueError):
                hid.check(image, image.symbols, bad)
        lost = {name: at for name, at in image.symbols.items() if name != hid.PREFIX + FREE}
        with self.assertRaises(ValueError):
            hid.check(image, lost, bindings)

    def test_extent_of_a_thunk(self):
        image = Image(TABLE)
        del image.code[-1]
        with self.assertRaisesRegex(ValueError, "extent"):
            hid.check_methods(image, image.symbols, TABLE)
        image = Image(TABLE)
        image.code[:0] = bytes(2)
        symbols = {name: at + 2 if name.startswith(hid.PREFIX) else at for name, at in image.symbols.items()}
        with self.assertRaisesRegex(ValueError, "extent"):
            hid.check_methods(image, symbols, TABLE)

    def test_names_of_the_thunks(self):
        image = Image({**TABLE, hid.METACLASS: 8})
        for methods in ({}, {**TABLE, hid.METACLASS: 8}):
            symbols = image.symbols if methods else {"_vm_kernel_slide": SLIDE}
            with self.assertRaisesRegex(ValueError, "HID thunks in the kernel"):
                hid.check_methods(image, symbols, methods)

    def test_native_kernel(self):
        with tempfile.TemporaryDirectory() as scratch:
            work = Path(scratch)
            (work / "kernel").mkdir()

            def stage(data, **changes):
                digest = sha256(data).hexdigest()
                record = dict(mode="native-only", format="MH_EXECUTE", prelink_skipped=True, candidate_bytes=len(data),
                              kernelcache_kexts_added=False, candidate_sha256=digest, native_sha256=digest)
                (work / "kernel/kernel.macho").write_bytes(data)
                (work / "kernel/kernel.json").write_text(json.dumps({**record, **changes}), "utf8")
                return hid.native_kernel(work)

            kernel = pack("<8I", 0xfeedfacf, 0x100000c, 0x80000002, 2, 0, 0, 0, 0)
            self.assertEqual(stage(kernel), kernel)
            with self.assertRaisesRegex(ValueError, "truncated"):
                stage(kernel[:-1])
            for at, value in ((0, 0xfeedface), (4, 0x1000007), (8, 0), (12, 12)):
                other = bytearray(kernel)
                pack_into("<I", other, at, value)
                with self.assertRaisesRegex(ValueError, "expected arm64e"):
                    stage(bytes(other))
            for bad in (dict(mode="prelinked"), dict(format="MH_FILESET"), dict(prelink_skipped=False),
                        dict(kernelcache_kexts_added=True), dict(candidate_bytes=33), dict(candidate_sha256="0" * 64),
                        dict(native_sha256="0" * 64)):
                with self.subTest(bad), self.assertRaisesRegex(ValueError, "unexpected native kernel"):
                    stage(kernel, **bad)
            (work / "kernel/kernel.json").write_text("[]", "utf8")
            with self.assertRaisesRegex(ValueError, "unexpected native kernel"):
                hid.native_kernel(work)

    def test_ambiguous_symbols(self):
        image = Image(TABLE)
        original = {addr: [name] for name, addr in image.symbols.items()}
        image.symbols = lambda: original
        self.assertEqual(set(hid.linked_symbols(image)), {"_vm_kernel_slide", hid.PREFIX + START, hid.PREFIX + FREE})
        for extra in ("_vm_kernel_slide", hid.PREFIX + START):
            original[SLIDE + 8] = [extra]
            with self.assertRaisesRegex(ValueError, "ambiguous"):
                hid.linked_symbols(image)
        del original[SLIDE + 8], original[SLIDE]
        with self.assertRaisesRegex(ValueError, "slide"):
            hid.linked_symbols(image)

    @unittest.skipUnless(shutil.which("ld64.lld"), "needs LLVM's Mach-O linker")
    def test_linked_table(self):
        # Exercise the real Mach-O reader on all 51 assembled methods without an SDK or a kernelcache.
        with tempfile.TemporaryDirectory() as scratch:
            stub = Path(scratch) / "stub.S"
            stub.write_text(".text\n.globl _start\n_start:\n  b _start\n.data\n.globl _vm_kernel_slide\n"
                            ".p2align 3\n_vm_kernel_slide:\n  .quad 0\n", "ascii")
            objects = compile_all([stub, hid.PATH], KERNEL_FLAGS, scratch)
            out = Path(scratch) / "linked"
            subprocess.run([shutil.which("ld64.lld"), "-arch", "arm64e", "-platform_version", "ios", "27.0", "27.0",
                            "-e", "_start", "-o", out, *objects], check=True)
            data = bytearray(out.read_bytes())
        image = hid.load_image(data)
        symbols = hid.linked_symbols(image)
        self.assertEqual(hid.check_methods(image, symbols, hid.read()), 51)
        # Damage one relocated slide load in the linked bytes.
        data[image.offset(symbols[hid.PREFIX + START] + 8)] ^= 1
        with self.assertRaisesRegex(ValueError, START):
            hid.check_methods(image, symbols, hid.read())

    def test_assembly(self):
        """Clang makes the code that the check expects, except for the address that the linker fills in."""
        with tempfile.TemporaryDirectory() as scratch:
            source = Path(scratch) / "table.S"
            source.write_text(hid.render({**TABLE, hid.METACLASS: 8}), encoding="utf8")
            obj, = compile_all([source], KERNEL_FLAGS, scratch)
            self.assertEqual(symbols([obj]), ([hid.PREFIX + name for name in sorted(TABLE)], {"_vm_kernel_slide"}))
            raw = obj.read_bytes()
        for target in TABLE.values():
            self.assertIn(thunk(0, target)[12:], raw)

    def test_late_class(self):
        """The initializer of the class moves out of the startup list."""
        methods = "".join(f"\tbl\t{name}\n" for name in hid.read())
        text = (f"{hid.CONSTRUCTOR}:\n\tret\n{methods}\t.section\t__DATA,__mod_init_func,mod_init_funcs\n"
                f"\t.p2align\t3\n\t.quad\t{hid.CONSTRUCTOR}\n\t.section\t__TEXT,__cstring\n")
        result = hid.late_object(text, UNIXNU)
        self.assertIn(f"\t.globl\t{hid.CONSTRUCTOR}\n{hid.CONSTRUCTOR}:\n", result)
        self.assertNotIn("__mod_init_func", result)
        with self.assertRaises(RuntimeError):
            hid.late_object(text.replace("mod_init", "other"), UNIXNU)


if __name__ == "__main__":
    unittest.main()
