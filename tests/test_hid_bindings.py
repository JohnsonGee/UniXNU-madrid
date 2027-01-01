# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Check the thunks that lead from the kernel into IOHIDFamily. Apple's fileset is not needed."""
from pathlib import Path
from struct import pack, pack_into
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
