# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""The swaps of iOS on made-up memory, and the class table that ties MdrFramebuffer to the stock extension."""
import ctypes
from ctypes import POINTER, Structure, byref, c_bool, c_uint, c_uint32, c_uint64, c_void_p
from pathlib import Path
import random
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

from sequence import HOST_FLAGS, PACKAGE, compile_all, shared_library
import framebuffer_bindings as framebuffer
import framebuffer_target

GOOD, LAYERS, OPTIONS, SIZE = range(4)
WIDTH, HEIGHT = 40, 24
COLOR, BLACK = 1 << 31, 0xff000000
CURRENT, QUEUE, LEGACY = 0x1a40, 0x1a48, 0x1dd8
FROM, TO, UPDATED, HIDDEN, BACKGROUND, WORDS, SCREEN, SURFACES, NEXT, LINK = (
    17, 81, 984, 988, 992, 996, 1008, 2944, 3384, 3392)


class Picture(Structure):
    _fields_ = [("pixels", c_void_p), ("bytes", c_uint64), ("stride", c_uint64)]


class Swap:
    """A swap as the class of the release lays it out"""
    def __init__(self, surface=0x1000, **words):
        self.data = ctypes.create_string_buffer(3600)
        whole = struct.pack("<4I", 0, 0, WIDTH, HEIGHT)
        self.put(FROM, whole), self.put(TO, whole)
        self.put(SCREEN, struct.pack("<2I", WIDTH, HEIGHT))
        self.put(SURFACES, struct.pack("<Q", surface))
        shown = {UPDATED: COLOR | 15, HIDDEN: COLOR | (14 if surface else 15), BACKGROUND: BLACK}
        for at, value in {**shown, **{int(key[1:]): value for key, value in words.items()}}.items():
            self.put(at, struct.pack("<I", value))

    def put(self, at, value):
        self.data[at:at + len(value)] = value

    def word(self, at):
        return struct.unpack_from("<Q", self.data.raw, at)[0]

    address = property(lambda self: ctypes.addressof(self.data))


class Swaps(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(temp.cleanup)
        # The fields of a swap are not aligned, so this also finds a read that needs them to be.
        flags = ["-O2", "-fsanitize=undefined", "-fsanitize-trap=undefined", *HOST_FLAGS]
        names = ["mdr_swap_check", "mdr_swap_first", "mdr_swap_take", "mdr_picture_draw"]
        objects = compile_all([PACKAGE / "display/Swap.c"], flags, temp.name)
        cls.code = code = ctypes.CDLL(str(shared_library(temp.name, "swap", objects, names)))
        code.mdr_swap_check.argtypes = [c_void_p, c_uint32, c_uint32, POINTER(c_void_p)]
        code.mdr_swap_check.restype = c_uint
        code.mdr_swap_first.argtypes, code.mdr_swap_first.restype = [c_void_p], c_void_p
        code.mdr_swap_take.argtypes, code.mdr_swap_take.restype = [c_void_p], c_bool
        code.mdr_picture_draw.argtypes = [POINTER(Picture), POINTER(Picture), c_uint32, c_uint32]
        code.mdr_picture_draw.restype = c_bool

    def check(self, swap):
        surface = c_void_p(1)
        fault = self.code.mdr_swap_check(swap.address, WIDTH, HEIGHT, byref(surface))
        return fault, surface.value

    def test_shown(self):
        """One surface over black, with or without the background in the same swap, or nothing at all"""
        self.assertEqual(self.check(Swap()), (GOOD, 0x1000))
        self.assertEqual(self.check(Swap(_984=1, _988=0, _992=0)), (GOOD, 0x1000))
        self.assertEqual(self.check(Swap(surface=0)), (GOOD, None))
        self.assertEqual(self.check(Swap(surface=0, _984=3, _988=3, _992=0)), (GOOD, None))

    def test_refused(self):
        cases = {
            "nothing changes": (LAYERS, {"_984": 0, "_988": 0, "_992": 0}), "two layers": (LAYERS, {"_988": COLOR | 12}),
            "the second layer": (LAYERS, {"_988": COLOR | 13}), "a hidden layer that stays": (LAYERS, {"_984": COLOR | 7}),
            "an unknown layer": (LAYERS, {"_984": COLOR | 31, "_988": COLOR | 30}),
            "a white background": (LAYERS, {"_992": 0xffffffff}), "a shown background": (LAYERS, {"_988": 14}),
            "a color without a background": (LAYERS, {"_984": 1, "_988": 0}),
            "no surface": (LAYERS, {"surface": 0, "_988": COLOR | 14}),
            "a hidden surface": (LAYERS, {"_988": COLOR | 15}), "another surface": (LAYERS, {f"_{SURFACES + 16}": 8}),
            **{f"option {n}": (OPTIONS, {f"_{WORDS + 4 * n}": 1}) for n in range(3)},
            "another width": (SIZE, {f"_{SCREEN}": WIDTH + 1}), "another height": (SIZE, {f"_{SCREEN + 4}": 1}),
            **{f"part {at}": (SIZE, {f"_{at}": 1}) for at in (*range(FROM, 33, 4), *range(TO, 97, 4))}}
        for name, (fault, words) in cases.items():
            with self.subTest(name):
                self.assertEqual(self.check(Swap(**words)), (fault, None))

    def display(self, swaps):
        """The queue of the class: where the first one is, and where the next one goes"""
        memory = ctypes.create_string_buffer(LEGACY)
        queue = ctypes.addressof(memory) + QUEUE
        tail = queue
        for swap in swaps:
            ctypes.c_uint64.from_address(tail).value = swap.address
            swap.put(LINK, struct.pack("<Q", tail))
            tail = swap.address + NEXT
        # Only the first one is linked to the queue itself, each other one to the field before it.
        struct.pack_into("<Q", memory, QUEUE + 8, tail)
        return memory

    def fields(self, memory):
        return struct.unpack_from("<3Q", memory.raw, CURRENT)

    def test_queue(self):
        swaps = [Swap() for _ in range(3)]
        memory = self.display(swaps)
        queue = ctypes.addressof(memory) + QUEUE
        for n, swap in enumerate(swaps):
            self.assertEqual(self.code.mdr_swap_first(memory), swap.address)
            self.assertTrue(self.code.mdr_swap_take(memory))
            current, first, tail = self.fields(memory)
            rest = swaps[n + 1:]
            self.assertEqual(current, swap.address)
            self.assertEqual((first, tail), (rest[0].address, rest[-1].address + NEXT) if rest else (0, queue))
            if rest:
                self.assertEqual(rest[0].word(LINK), queue)
            # Until the class has finished this one, no other may take its place.
            before = memory.raw
            self.assertFalse(self.code.mdr_swap_take(memory))
            self.assertEqual(memory.raw, before)
            struct.pack_into("<Q", memory, CURRENT, 0)
        self.assertFalse(self.code.mdr_swap_first(memory))
        self.assertFalse(self.code.mdr_swap_take(memory))

    def test_broken_queue(self):
        for name, change in {"link": lambda memory, swap: swap.put(LINK, struct.pack("<Q", 8)),
                             "end": lambda memory, swap: struct.pack_into("<Q", memory, QUEUE + 8, 8)}.items():
            swap = Swap()
            memory = self.display([swap])
            change(memory, swap)
            before = memory.raw, swap.data.raw
            with self.subTest(name):
                self.assertFalse(self.code.mdr_swap_take(memory))
                self.assertEqual((memory.raw, swap.data.raw), before)

    def picture(self, stride, content=None, short=0):
        size = stride * (HEIGHT - 1) + WIDTH * 4
        memory = ctypes.create_string_buffer(content[:size] if content else b"\xa5" * (size + 8), size + 8)
        return memory, Picture(ctypes.addressof(memory), size - short, stride)

    def test_draw(self):
        pixels = random.Random(1).randbytes(208 * HEIGHT)
        source, surface = self.picture(208, pixels)
        target, screen = self.picture(176)
        lines = [(y * 176, y * 176 + WIDTH * 4) for y in range(HEIGHT)]
        self.assertTrue(self.code.mdr_picture_draw(screen, surface, WIDTH, HEIGHT))
        self.assertEqual([target.raw[a:b] for a, b in lines],
                         [pixels[y * 208:y * 208 + WIDTH * 4] for y in range(HEIGHT)])
        # What is between the lines and behind the last one belongs to somebody else.
        ends = [b for _, b in lines]
        rest = [target.raw[b:a] for b, a in zip(ends, [a for a, _ in lines[1:]] + [len(target)])]
        self.assertEqual(set(b"".join(rest)), {0xa5})
        self.assertTrue(self.code.mdr_picture_draw(screen, None, WIDTH, HEIGHT))
        self.assertEqual({target.raw[a:b] for a, b in lines}, {bytes(WIDTH * 4)})

    def test_short_pictures(self):
        good, bad = self.picture(176), [self.picture(176, short=1), self.picture(WIDTH * 4 - 4)]
        bad.append((None, Picture(None, 1 << 20, 176)))
        bad.append((None, Picture(good[1].pixels, 1 << 40, 1 << 63)))
        for memory, picture in bad:
            for pair in ((picture, good[1]), (good[1], picture), (picture, None)):
                before = good[0].raw
                self.assertFalse(self.code.mdr_picture_draw(*pair, WIDTH, HEIGHT))
                self.assertEqual(good[0].raw, before)
        for size in ((0, HEIGHT), (WIDTH, 0)):
            self.assertFalse(self.code.mdr_picture_draw(good[1], None, *size))


class Bindings(unittest.TestCase):
    def assembly(self, **changes):
        """The class table as clang writes it: own methods, those of IOService, and the thunks"""
        slots, _ = framebuffer.read()
        lines = ["\t.section\t__DATA,__const", framebuffer.VTABLE + ":", "\t.quad\t0", "\t.quad\t0"]
        for slot in range(framebuffer.SLOTS):
            number, address = slots.get(slot, (7, 8))
            name = f"{framebuffer.PREFIX}{slot}" if slot in slots and address else f"__ZN14MdrFramebuffer{slot}Ev"
            name = "__ZN9IOService3addEv" if slot not in slots else changes.get(f"name{slot}", name)
            number = changes.get(f"number{slot}", number if slot < framebuffer.INHERITED else 0x1111)
            lines.append(f"\t.quad\t{name}@AUTH(ia,{number},addr)")
        return "\n".join([*lines, *changes.get("more", []), "\t.globl\t_other", ""])

    def test_sign(self):
        """Each slot of the class itself gets the number of the release, and nothing else changes."""
        slots, _ = framebuffer.read()
        text = self.assembly()
        before, after = (value.splitlines() for value in (text, framebuffer.sign(text, slots)))
        self.assertEqual(len(before), len(after))
        changed = [n - 4 for n, pair in enumerate(zip(before, after)) if pair[0] != pair[1]]
        self.assertEqual(changed, list(range(framebuffer.INHERITED, framebuffer.SLOTS)))
        for slot in changed:
            self.assertEqual(after[slot + 4], before[slot + 4].replace(f"{0x1111}", f"{slots[slot][0]}"))

    def test_refused_assembly(self):
        slots, _ = framebuffer.read()
        pure = next(slot for slot, (_, address) in slots.items() if not address)
        for name, changes, reason in (
                ("number of IOService", {"number86": 1}, "slot 86 of IOService"),
                ("method of another slot", {"name300": framebuffer.PREFIX + "301"}, "method in slot 300"),
                ("missing method", {f"name{pure}": "___cxa_pure_virtual"}, f"no method for slot {pure}"),
                ("one slot more", {"more": ["\t.quad\t_x@AUTH(ia,1,addr)"]}, "more slots")):
            with self.subTest(name), self.assertRaisesRegex(ValueError, reason):
                framebuffer.sign(self.assembly(**changes), slots)
        text = self.assembly()
        for bad in (text.replace(framebuffer.VTABLE, "_other"), text.replace("@AUTH(ia,", "@AUTH(da,", 1)):
            with self.assertRaises(ValueError):
                framebuffer.sign(bad, slots)

    def test_superclass(self):
        """A call through the class table of the superclass would get no thunk, so the build has to stop there."""
        text = "\tb\t__ZN25IOMobileFramebufferLegacyC2EPK11OSMetaClass\n\tb\t__ZN25IOMobileFramebufferLegacyD2Ev\n"
        self.assertEqual(framebuffer.redirect(text),
                         "\tb\t__ZN9IOServiceC2EPK11OSMetaClass\n\tb\t__ZN9IOServiceD2Ev\n")
        for bad in (text + f"\tadrp\tx8, __ZTV{framebuffer.BASE}@GOTPAGE\n", text.replace("D2Ev", "D1Ev"), ""):
            with self.assertRaises(ValueError):
                framebuffer.redirect(bad)

    def test_table(self):
        slots, functions = framebuffer.read()
        self.assertEqual(len([slot for slot in slots if slot >= framebuffer.INHERITED]), 211)
        # Both extensions are in the first 64 MiB of code behind the base of the collection.
        self.assertTrue(all(0xfffffff007004000 < address < 0xfffffff00b004000 and not address % 4
                            for address in framebuffer.thunks().values()))
        text = framebuffer.TABLE.read_text("utf8")
        rows = [line for line in text.splitlines() if line.startswith("METHOD(300")]
        self.assertEqual(len(rows), 1)
        for bad in (text.replace(rows[0] + "\n", ""), text + rows[0] + "\n", text + "METHOD(1, 2)\n",
                    text.replace(rows[0], rows[0].replace("METHOD", "MISSING")),
                    "\n".join(line for line in text.splitlines() if "FUNCTION(" not in line)):
            with self.assertRaises(ValueError):
                framebuffer.read(bad)

    @unittest.skipUnless(shutil.which("clang"), "needs clang")
    def test_thunks(self):
        """clang turns FramebufferBindings.S into one thunk for every row that has an address."""
        from build import NM, TRIPLE
        with tempfile.TemporaryDirectory() as out:
            path = Path(out) / "thunks.o"
            subprocess.run(["clang", "-target", TRIPLE, "-c", framebuffer.PATH, "-o", path], check=True)
            listing = subprocess.run([*NM, "-gU", path], capture_output=True, text=True, check=True).stdout
        self.assertEqual({line.split()[-1] for line in listing.splitlines()}, framebuffer.thunks().keys())
        self.assertEqual(framebuffer_target.CLASS_SIZE, LEGACY)


if __name__ == "__main__":
    unittest.main()
