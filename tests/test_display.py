# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Check the modes of both screens against the device tree, and run display/Frames.c against two made-up panels.

The panels read whole frames from one memory at times of their own. Whoever draws only asks mdr_display_holds, so a
frame that is given back too early shows up as a picture that changed.
"""
import ctypes
from ctypes import POINTER, c_bool, c_uint, c_uint8, c_uint16, c_uint32, c_uint64
import random
import tempfile
import unittest

from sequence import HOST_FLAGS, PACKAGE, compile_all, shared_library
from tree import board_tree

MAIN, REAR = 1, 2
BGRX, BGR10 = 1, 2
GOOD, PIXELS, SIZE, STRIDE, MEMORY, RANGE = range(6)
OK, INVALID, OFF, BUSY, STALE = range(5)
IS_OFF, IS_ON, HAS_FAILED = range(3)
FRAMES, MODES, PAGE = 3, 5, 4096
BASE = 0xe0000000
SIZES = {MAIN: (1208, 2624), REAR: (596, 976)}
PANELS = {MAIN: "/soc/qcom,mdss_mdp@0/qcom,mdss_dsi_madrid_42_02_0a_prim_dsc_cmd",
          REAR: "/soc/qcom,mdss_mdp@0/qcom,mdss_dsi_madrid_42_06_0a_sec_dsc_cmd"}


class Sync(ctypes.Structure):
    _fields_ = [(name, c_uint16) for name in ("front", "back", "pulse")]


class Panel(ctypes.Structure):
    _fields_ = [("link", c_uint8), ("lanes", c_uint8), ("lane_hz", c_uint32), ("transfer_us", c_uint32),
                ("dsc_version", c_uint8), ("slice_width", c_uint16), ("slice_height", c_uint16), ("slices", c_uint8),
                ("across", Sync), ("down", Sync), ("hz", c_uint8 * MODES)]


class Frame(ctypes.Structure):
    _fields_ = [("address", c_uint64), ("bytes", c_uint64), ("width", c_uint32), ("height", c_uint32),
                ("stride", c_uint32), ("pixels", c_uint)]


def frame(connector, address=BASE, stride=None, size=None, pixels=BGRX, **changes):
    width, height = SIZES[connector]
    stride = width * 4 if stride is None else stride
    good = {"address": address, "bytes": size or stride * height, "width": width, "height": height, "stride": stride,
            "pixels": pixels}
    return Frame(**{**good, **changes})


class Display(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(temp.cleanup)
        names = {"init": (c_bool, [c_uint64, c_uint64]), "on": (c_uint, [c_uint, c_uint]), "state": (c_uint, [c_uint]),
                 "hz": (c_uint, [c_uint]), "send": (c_uint, [c_uint, POINTER(Frame), POINTER(c_uint64)]),
                 "shown": (c_uint, [c_uint, c_uint64]), "dropped": (c_uint, [c_uint, c_uint64]),
                 "failed": (None, [c_uint]), "off": (None, [c_uint]), "holds": (c_bool, [c_uint64, c_uint64])}
        flags = ["-O2", "-fsanitize=undefined", "-fsanitize-trap=undefined", *HOST_FLAGS]
        objects = compile_all([PACKAGE / "board/Board.c", PACKAGE / "display/Frames.c"], flags, temp.name)
        exports = ["mdr_panel", "mdr_frame_check", *(f"mdr_display_{name}" for name in names)]
        cls.code = code = ctypes.CDLL(str(shared_library(temp.name, "display", objects, exports)))
        code.mdr_panel.argtypes, code.mdr_panel.restype = [c_uint], POINTER(Panel)
        code.mdr_frame_check.argtypes = [c_uint, POINTER(Frame)]
        for name, (result, arguments) in names.items():
            function = getattr(code, f"mdr_display_{name}")
            function.argtypes, function.restype = [ctypes.c_void_p, *arguments], result

    def setUp(self):
        self.memory = ctypes.create_string_buffer(1024)
        self.assertTrue(self.call("init", BASE, 1 << 32))

    def call(self, name, *arguments):
        return getattr(self.code, f"mdr_display_{name}")(self.memory, *arguments)

    def send(self, connector, *arguments, **changes):
        """Result and ticket of a frame"""
        ticket = c_uint64(99)
        result = self.call("send", connector, frame(connector, *arguments, **changes), ticket)
        self.assertEqual(result == OK, ticket.value != 0)
        return result, ticket.value

    def sent(self, connector, *arguments, **changes):
        result, ticket = self.send(connector, *arguments, **changes)
        self.assertEqual(result, OK)
        return ticket

    def test_panels(self):
        """Every mode is the one of the device tree."""
        tree = board_tree()
        for connector, path in PANELS.items():
            panel, node = self.code.mdr_panel(connector)[0], tree[path]
            timings = {child.scalar("cell-index"): child for group in node.children for child in group.children}
            self.assertEqual(sorted(timings), list(range(MODES)))
            self.assertEqual(panel.link, connector - 1)
            self.assertEqual(panel.lanes, sum(key.startswith("qcom,mdss-dsi-lane-") for key in node.properties))
            for mode, timing in timings.items():
                with self.subTest(connector=connector, mode=mode):
                    def value(key):
                        return timing.scalar(f"qcom,mdss-{key}")
                    self.assertEqual((value("dsi-panel-width"), value("dsi-panel-height")), SIZES[connector])
                    self.assertEqual(panel.hz[mode], value("dsi-panel-framerate"))
                    self.assertEqual((panel.lane_hz, panel.transfer_us, panel.dsc_version), tuple(map(value, (
                        "dsi-panel-clockrate", "mdp-transfer-time-us", "dsc-version"))))
                    self.assertEqual((panel.slice_width, panel.slice_height, panel.slices),
                                     tuple(value(f"dsc-slice-{key}") for key in ("width", "height", "per-pkt")))
                    for axis, sync in (("h", panel.across), ("v", panel.down)):
                        self.assertEqual((sync.front, sync.back, sync.pulse), tuple(
                            value(f"dsi-{axis}-{part}") for part in ("front-porch", "back-porch", "pulse-width")))
        self.assertEqual([bool(self.code.mdr_panel(i)) for i in (0, 3, 1 << 31)], [False] * 3)

    def test_frames(self):
        """A frame is refused for the first thing that is wrong with it."""
        for connector, (width, height) in SIZES.items():
            line = width * 4
            tight = (line + 64) * (height - 1) + line   # without the padding of the last line
            cases = [
                (GOOD, {}), (GOOD, {"pixels": BGR10}), (GOOD, {"stride": line + 64, "bytes": tight}),
                (GOOD, {"stride": 65532}), (GOOD, {"address": -line * height % (1 << 64) // PAGE * PAGE}),
                (PIXELS, {"pixels": 0}), (PIXELS, {"pixels": 3}), (SIZE, {"width": width - 1}), (SIZE, {"width": 0}),
                (SIZE, {"height": 0}), (SIZE, {"height": height + 1}), (SIZE, {"width": height, "height": width}),
                (STRIDE, {"stride": line - 4}), (STRIDE, {"stride": line + 2}), (STRIDE, {"stride": 65536}),
                (STRIDE, {"stride": 0, "bytes": 1 << 30}), (STRIDE, {"stride": 0xfffffffc}), (MEMORY, {"bytes": 0}),
                (MEMORY, {"stride": line + 64, "bytes": tight - 1}), (MEMORY, {"bytes": line * height - 1}),
                (RANGE, {"address": BASE + 64}), (RANGE, {"address": (1 << 64) - PAGE}),
                (RANGE, {"bytes": (1 << 64) - 1})]
            for wanted, changes in cases:
                if "stride" in changes and "bytes" not in changes:
                    changes["bytes"] = changes["stride"] * height
                with self.subTest(connector=connector, **changes):
                    self.assertEqual(self.code.mdr_frame_check(connector, frame(connector, **changes)), wanted)
        for connector in (0, 3, 1 << 31):
            self.assertEqual(self.code.mdr_frame_check(connector, frame(MAIN)), SIZE)
        # The picture of the boot loader, from docs/phone-image.md
        self.assertEqual(self.code.mdr_frame_check(MAIN, frame(MAIN, 0xf8c60000, 4832)), GOOD)

    def test_window(self):
        """Only the memory of the display is taken, up to its last byte."""
        size = 1208 * 2624 * 4
        end = BASE + (size + PAGE - 1) // PAGE * PAGE
        for start, stop, wanted in ((BASE, end, OK), (BASE, BASE + size, OK), (BASE, BASE + size - 1, INVALID),
                                    (BASE + PAGE, 1 << 32, INVALID), (0, BASE, INVALID)):
            self.assertTrue(self.call("init", start, stop))
            self.assertEqual(self.call("on", MAIN, 0), OK)
            self.assertEqual(self.send(MAIN)[0], wanted)
        self.assertFalse(self.call("init", BASE, BASE))

    def test_modes(self):
        """A mode that does not exist leaves the one that is set."""
        for connector in SIZES:
            self.assertEqual((self.call("state", connector), self.call("hz", connector)), (IS_OFF, 0))
            for mode, hz in enumerate((120, 90, 60, 30, 24)):
                self.assertEqual(self.call("on", connector, mode), OK)
                self.assertEqual(self.call("on", connector, MODES), INVALID)
                self.assertEqual((self.call("state", connector), self.call("hz", connector)), (IS_ON, hz))
        for connector in (0, 3):
            self.assertEqual((self.call("on", connector, 0), self.call("state", connector), self.call("hz", connector)),
                             (INVALID, IS_OFF, 0))

    def test_tickets(self):
        """A frame is free once a later one is on the panel, and a ticket works once and for its own screen."""
        where = [BASE + i * 0x1000000 for i in range(5)]
        self.assertEqual(self.send(MAIN, where[0])[0], OFF)
        self.call("on", MAIN, 0), self.call("on", REAR, 0)
        first, second, third = (self.sent(MAIN, at) for at in where[:3])
        self.assertEqual(self.send(MAIN, where[3])[0], BUSY)
        rear = self.sent(REAR, where[3])
        for name in ("shown", "dropped"):
            for connector, ticket in ((REAR, first), (MAIN, rear), (MAIN, 0), (MAIN, 1 << 40)):
                self.assertEqual(self.call(name, connector, ticket), STALE)
            self.assertEqual(self.call(name, 0, first), INVALID)
        self.assertEqual([self.call("holds", at, 1) for at in where], [True] * 4 + [False])
        self.assertEqual(self.call("dropped", MAIN, second), OK)
        self.assertEqual(self.call("shown", MAIN, third), OK)
        self.assertEqual([self.call("holds", at, 1) for at in where], [False, False, True, True, False])
        for ticket in (first, second):
            self.assertEqual((self.call("shown", MAIN, ticket), self.call("dropped", MAIN, ticket)), (STALE, STALE))
        self.assertEqual(self.call("shown", MAIN, third), OK)   # the hardware may say so again
        # Memory of one screen never goes to the other, not even one byte of it.
        end = where[2] + 1208 * 2624 * 4
        self.assertEqual(self.send(REAR, where[2])[0], BUSY)
        self.assertEqual(self.send(REAR, (end - 1) // PAGE * PAGE)[0], BUSY)
        self.assertEqual(self.send(REAR, (end + PAGE - 1) // PAGE * PAGE)[0], OK)
        again = self.sent(MAIN, where[2])
        self.assertEqual((self.call("shown", MAIN, again), self.call("holds", where[2], 1)), (OK, True))
        self.assertEqual([self.call("holds", *part) for part in (
            (where[2] - 1, 1), (where[2] - 1, 2), (end - 1, 1), (where[2], 0), (where[1], 1 << 63),
            (1, (1 << 64) - 1))], [False, True, True, False, True, True])

    def test_failure(self):
        """A screen that failed keeps its frames until the hardware has stopped. The other one goes on."""
        for broken, other in ((MAIN, REAR), (REAR, MAIN)):
            with self.subTest(broken=broken):
                self.setUp()
                self.call("failed", broken)
                self.assertEqual(self.call("state", broken), IS_OFF)
                self.call("on", broken, 1), self.call("on", other, 2)
                lost, kept = self.sent(broken, BASE), self.sent(other, BASE + 0x1000000)
                self.call("failed", broken)
                self.assertEqual((self.call("state", broken), self.call("hz", broken)), (HAS_FAILED, 0))
                self.assertEqual((self.send(broken, BASE)[0], self.call("on", broken, 0)), (OFF, OFF))
                self.assertTrue(self.call("holds", BASE, 1))
                self.assertEqual((self.call("state", other), self.call("hz", other)), (IS_ON, 60))
                newer = self.sent(other, BASE + 0x2000000)
                self.assertEqual(self.call("shown", other, newer), OK)
                self.assertEqual(self.call("shown", other, kept), STALE)
                self.call("off", broken)
                self.assertFalse(self.call("holds", BASE, 1))
                self.assertTrue(self.call("holds", BASE + 0x2000000, 1))
                self.assertEqual(self.call("shown", broken, lost), STALE)
                self.assertEqual(self.call("on", broken, 0), OK)
                self.assertNotIn(self.sent(broken, BASE), (lost, kept, newer))

    def play(self, seed, broken=None):
        """Draw on both screens and return what each panel showed. BROKEN stops answering, or answers nonsense."""
        self.setUp()
        space = 1 << 24
        memory, chance = bytearray(8 * space), {screen: random.Random(f"{seed} {screen}") for screen in SIZES}
        strides = {MAIN: 4832 + 64, REAR: 596 * 4 + 128}
        queue, glass = {screen: [] for screen in SIZES}, {screen: [] for screen in SIZES}
        drawn = dict.fromkeys(SIZES, 0)

        def picture(screen, at):
            """The pixels that the hardware reads, line by line"""
            (width, height), stride = SIZES[screen], strides[screen]
            lines = {bytes(memory[at + y * stride:at + y * stride + width * 4]) for y in range(0, height, 61)}
            self.assertEqual(len(lines), 1, "a picture of two frames")
            line, = lines
            self.assertEqual(line, line[:1] * (width * 4))
            return line[0]

        for screen in SIZES:
            self.call("on", screen, 0)
        for step in range(60):
            for screen, dice in chance.items():
                # Each screen has four buffers and draws into the first one that nobody reads.
                spots = [(4 * (screen - 1) + i) * space for i in range(4)]
                size = strides[screen] * SIZES[screen][1]
                free = [at for at in spots if not self.call("holds", BASE + at, size)]
                if free and dice.random() < 0.8:
                    drawn[screen] += 1
                    tag = drawn[screen] % 250 + 1
                    memory[free[0]:free[0] + size] = bytes([tag]) * size
                    result, ticket = self.send(screen, BASE + free[0], strides[screen])
                    if result == OK:
                        queue[screen].append((ticket, free[0], tag))
                    else:
                        self.assertEqual(result, OFF if self.call("state", screen) != IS_ON else BUSY)
                if screen == broken and step > 20:
                    # It reports tickets of the other screen and old ones, then it fails while it still reads.
                    for ticket, *_ in [*queue[3 - screen], (1, 0, 0), (1 << 50, 0, 0)]:
                        self.assertEqual(self.call("shown", screen, ticket), STALE)
                    if step == 30:
                        self.call("failed", screen)
                elif queue[screen] and dice.random() < 0.7:
                    index = dice.randrange(len(queue[screen]))   # a later frame may replace those before it
                    ticket, at, tag = queue[screen][index]
                    self.assertEqual(picture(screen, at), tag)
                    self.assertEqual(self.call("shown", screen, ticket), OK)
                    glass[screen].append(tag)
                    del queue[screen][:index]
                # Everything that the hardware has can be read again, also on the broken screen.
                for _, at, tag in queue[screen]:
                    self.assertEqual(picture(screen, at), tag)
        return glass

    def test_two_panels(self):
        """Frames arrive whole and in order, and a broken screen changes nothing on the other one."""
        for seed in range(2):
            whole = self.play(seed)
            self.assertTrue(all(len(shown) > 15 for shown in whole.values()))
            for broken, other in ((MAIN, REAR), (REAR, MAIN)):
                with self.subTest(seed=seed, broken=broken):
                    shown = self.play(seed, broken)
                    self.assertEqual(shown[other], whole[other])
                    self.assertLess(len(shown[broken]), len(whole[broken]))
                    self.assertEqual(shown[broken], whole[broken][:len(shown[broken])])


if __name__ == "__main__":
    unittest.main()
