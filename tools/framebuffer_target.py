# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Compare IOMobileFramebufferLegacy.inc with a local V57AP IPSW, then what the kernel of K2 has of it with both.

The release has no symbols. The class is found by the name that it registers, and its methods by their slots. What
a method does is not checked here, docs/virtual-display.md says how that was found.
"""
import argparse
from pathlib import Path
import struct
import sys

import framebuffer_bindings as framebuffer
import hid_bindings as hid
import hid_target as target
from hid_target import LINK, Refused, address_in, discriminator, exactly, require

CLASS, CLASS_SIZE, PARENT_SLOTS = "IOMobileFramebufferLegacy", 0x1dd8, 275
PURE = 0xfffffe000b43aad8       # what the kernel of this release has for a method without one
# OSMetaClass(this, name, superclass, size), where the superclass is in the same component
REGISTRATION = address_in(0) + address_in(1) + address_in(2) + [(0xffe0001f, 0x52800003), target.CALL]


class Panel(target.Family):
    component = "com.apple.iokit.IOMobileGraphicsFamily"

    def registration(self):
        """What the initializer of the component registers: the metaclass of the class, and the one of its superclass"""
        rows = [self.scan(at, len(REGISTRATION))[1] + [self.words[(at - self.text["va"]) // 4 + 6] >> 5 & 0xffff]
                for at in self.find(REGISTRATION)]
        rows = [row for row in rows if self.image.cstring(row[1]) == CLASS]
        require(len(rows) == 1 and rows[0][3] == CLASS_SIZE, f"no unique registration of {CLASS}, or another size")
        return rows[0][0], rows[0][2]

    def table(self, metaclass, count):
        """The class table whose getMetaClass() returns this, which ends after so many slots"""
        tables = [table for table in self.class_tables() if self.metaclass(table) == metaclass]
        require(len(tables) == 1, "no unique class table")
        rows = [self.pointers.get(tables[0] + 8 * slot) for slot in range(count + 1)]
        require(all(row and (row[1], row[2], row[4]) == (1, 0, 1) for row in rows[:count])
                and not (rows[count] and rows[count][1]), "size of a class table")
        return [(row[0], row[3]) for row in rows[:count]]

    def class_tables(self):
        """Every table that starts with the slots of IOService"""
        signed = [(1, 0, discriminator(declaration), 1) for declaration, _ in self.slots[:framebuffer.INHERITED]]
        end = self.const["va"] + self.const["size"] - 8 * len(signed)
        none = (None,)
        return [site for site in self.pointers if self.const["va"] <= site <= end
                and all(self.pointers.get(site + 8 * n, none)[1:] == row for n, row in enumerate(signed))]


def verify_table(data):
    """Compare every row with the class in the fileset. Return the numbers that sign all slots."""
    family = Panel(data)
    slots, functions = framebuffer.read()
    metaclass, parent = family.registration()
    found, parent = family.table(metaclass, framebuffer.SLOTS), family.table(parent, PARENT_SLOTS)
    inside = range(family.text["va"], family.text["va"] + family.text["size"])
    numbers = []
    for slot, (address, number) in enumerate(found):
        if address == PURE and slot < len(parent):
            number = parent[slot][1]    # the callers know the method from there
        numbers.append(number)
        if slot not in slots:
            # Both destructors and getMetaClass() belong to every class itself.
            require(address not in inside or slot in (0, 1, 7), f"slot {slot} is not in the table")
            continue
        expected = None if address == PURE else address + LINK - family.base
        require(slots[slot] == (number, expected), f"slot {slot}: {number:#x}, {expected and hex(expected)}")
    imports = {row[0] + LINK - family.base for site, row in family.pointers.items()
               if any(site in range(s["va"], s["va"] + s["size"]) for s in family.image.sections
                      if s["segment"] == "__DATA_CONST" and s["name"] in ("__auth_got", "__got"))}
    for name, address in functions.items():
        require(address in imports, f"{name}: IOMobileGraphicsFamily does not call {address:#x}")
    return numbers


def verify_kernel(work, numbers):
    """Check the thunks in the kernel of K2 and the class table of MdrFramebuffer."""
    image, symbols = target.linked(work, framebuffer.PREFIX)
    thunks = {name.removeprefix(framebuffer.PREFIX): address for name, address in framebuffer.thunks().items()}
    try:
        count = hid.check_methods(image, symbols, thunks, framebuffer.PREFIX)
    except (ValueError, struct.error) as error:
        raise Refused(f"K2: {error}".replace("HID", "framebuffer")) from None
    tables = [address for address, names in image.symbols().items() if framebuffer.VTABLE in names]
    require(len(tables) == 1, "K2: no class table of MdrFramebuffer")
    pointers = image.fixups()
    for slot, number in enumerate(numbers):
        row = pointers.get(tables[0] + 16 + 8 * slot)
        require(row and row[1:] == (1, 0, number, 1), f"K2: slot {slot} of MdrFramebuffer")
    return count


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--work", type=Path, help="K2 work directory with kernel/kernel.macho and JSON. Without it "
                                                  "only the table is checked.")
    parser.add_argument("--apple", type=Path, required=True, help="extracted IPSW with BuildManifest.plist")
    args = parser.parse_args()
    try:
        numbers = verify_table(target.kernelcache(args.apple))
        print(f"{CLASS} of iOS 27.0.1 (24A446, V57AP): {len(numbers)} slots match {framebuffer.TABLE.name}")
        if args.work:
            count = verify_kernel(args.work, numbers)
            print(f"{count} linked thunks match, and {len(numbers)} slots of MdrFramebuffer have the same numbers")
    except Refused as error:
        sys.exit(f"Framebuffer: {error}")


if __name__ == "__main__":
    main()
