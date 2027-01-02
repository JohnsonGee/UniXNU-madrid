# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Link the kernel's own MdrFramebuffer to IOMobileFramebufferLegacy of the stock IOMobileGraphicsFamily.

As for the digitizer, the kernel is linked before the fileset. IOMobileFramebufferLegacy.inc has the class table of
this release, FramebufferBindings.S jumps to the methods in it, and sign() gives the class table of MdrFramebuffer the
numbers that the callers in the release expect. They come from names of methods that are not public.
"""
import re

import hid_bindings as hid
from tree import require

PATH = hid.PATH.with_name("FramebufferBindings.S")
TABLE = hid.PATH.with_name("IOMobileFramebufferLegacy.inc")
CONSTRUCTOR = "__GLOBAL__sub_I_MdrFramebuffer.cpp"
VTABLE = "__ZTV14MdrFramebuffer"
BASE = "25IOMobileFramebufferLegacy"
PREFIX = "_MdrPanel"
INHERITED, SLOTS = 168, 379     # the slots of IOService, and of the class
ROW = re.compile(r"(METHOD|MISSING)\((\d+), (0x[0-9a-f]{4}), (?:(0xf{7}[0-9a-f]{9}), )?\S.*\)")
FUNCTION = re.compile(r"FUNCTION\((\w+), (0xf{7}[0-9a-f]{9}), \S.*\)")
POINTER = re.compile(r"\s*\.quad\s+(\w+)@AUTH\(ia,(\d+),addr\)\s*")


def read(text=None):
    """The slots, each with the number that signs it and the method or None, and the other functions."""
    text = TABLE.read_text("utf8") if text is None else text
    slots, functions = {}, {}
    for line in text.splitlines():
        if not line or line.startswith("//"):
            continue
        if row := ROW.fullmatch(line):
            kind, slot, number, address = row.groups()
            require((kind == "METHOD") == bool(address) and int(slot) not in slots, "framebuffer table: " + line)
            slots[int(slot)] = int(number, 16), int(address, 16) if address else None
        else:
            row = FUNCTION.fullmatch(line)
            require(row and row[1] not in functions, "framebuffer table: " + line)
            functions[row[1]] = int(row[2], 16)
    require(list(slots) == sorted(slots) and set(range(INHERITED, SLOTS)) <= slots.keys() and max(slots) < SLOTS
            and functions, "framebuffer table")
    return slots, functions


def thunks():
    """Symbol -> address of everything that FramebufferBindings.S defines"""
    slots, functions = read()
    return {**{f"{PREFIX}{slot}": address for slot, (_, address) in slots.items() if address},
            **{PREFIX + name: address for name, address in functions.items()}}


def sign(text, slots):
    """Give the pointers in the class table the numbers of this release."""
    lines = text.splitlines()
    starts = [n for n, line in enumerate(lines) if line.split(";")[0].strip() == VTABLE + ":"]
    require(len(starts) == 1, "class table of MdrFramebuffer")
    at = starts[0] + 3      # after the offset and the type
    for slot in range(SLOTS):
        found = POINTER.fullmatch(lines[at + slot].split(";")[0])
        require(found, f"slot {slot} of MdrFramebuffer")
        number, address = slots.get(slot, (None, None))
        if slot < INHERITED:
            # IOService is public, so the compiler must have the same number already.
            require(number is None or number == int(found[2]), f"slot {slot} of IOService")
        else:
            lines[at + slot] = f"\t.quad\t{found[1]}@AUTH(ia,{number},addr)"
        own = "14MdrFramebuffer" in found[1]
        require(own or address is None or found[1] == f"{PREFIX}{slot}", f"method in slot {slot} of MdrFramebuffer")
        require(own or slot not in slots or address, f"no method for slot {slot} of MdrFramebuffer")
    require(not POINTER.fullmatch(lines[at + SLOTS]), "more slots in MdrFramebuffer")
    return "\n".join(lines) + "\n"


def redirect(text):
    """Use IOService for what the constructor and the destructor of the superclass do: nothing but call those of it."""
    for name in ("C2EPK11OSMetaClass", "D2Ev"):
        require(f"__ZN{BASE}{name}" in text, f"MdrFramebuffer does not use {name} of its superclass")
        text = text.replace(f"__ZN{BASE}{name}", f"__ZN9IOService{name}")
    require(BASE not in text, "MdrFramebuffer uses its superclass without a thunk")
    return text


def late_object(text, tree):
    """Assembly of the class, which is registered once its extension is loaded."""
    return sign(redirect(hid.late_class(text, tree, CONSTRUCTOR)), read()[0])
