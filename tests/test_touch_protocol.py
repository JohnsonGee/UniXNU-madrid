# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Talk to touch/Goodix.c and touch/TouchStream.c as a controller and as a HID consumer."""
import ctypes
from pathlib import Path
import struct
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sequence import HOST_FLAGS, INCLUDE, PACKAGE, ROOT, shared_library, compile_all
from tools import hid_replay

HANDLED, BACKPRESSURE, REPROBE, STALE = range(4)
MAIN, REAR = 1, 2
MAILBOX, VERSION, INFO = 0x10308, 0x10014, 0x10070
GRID = {MAIN: (1208, 2624), REAR: (976, 596)}
FIRMWARE = {MAIN: b"9926N\0\0\0\x05\x80\xff\x46", REAR: b"9615V\0\0\0\x05\x80\x03\x27"}
# What the rear controller reports in Android while its screen is off
GESTURES = b"GEST\0\0\0\0\x00\x01\x01\x04"

Bytes = ctypes.POINTER(ctypes.c_uint8)
Exchange = ctypes.CFUNCTYPE(ctypes.c_int, Bytes, Bytes, ctypes.c_size_t)
Receive = ctypes.CFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint64, Bytes, ctypes.c_size_t)


class Capture(ctypes.Structure):
    _fields_ = [("mailbox", ctypes.c_uint32), ("rotation", ctypes.c_uint16), ("sensor", ctypes.c_uint8)]


class Profile(ctypes.Structure):
    _fields_ = [("generation", ctypes.c_uint64), ("connector", ctypes.c_uint), ("capture", Capture)]


def summed(data):
    return bytes(data) + struct.pack("<H", sum(data) & 0xffff)


def version(connector, sensor=7, firmware=None):
    return summed(b"rom_idabc\0" + (firmware or FIRMWARE[connector]) + bytes([0, sensor, 0, 0]))


def fields(mailbox=MAILBOX, header=8, point=8):
    return struct.pack("<IHH", mailbox, header, point)


def block(body):
    return summed(struct.pack("<H", len(body) + 4) + body)


def lists(counts=(2, 3, 1, 1, 0), touch=None, tail=90):
    """Information in the older layout, which both controllers may send"""
    body = bytes([0, 1]) + bytes(28)
    for count in counts:
        body += bytes([count]) + b"\x55\xaa" * count
    return block(body + bytes(44) + (fields() if touch is None else touch) + bytes(tail))


def records(*parts):
    body = bytes([0, 2]) + bytes(8)
    for kind, payload in parts:
        body += struct.pack("<I", kind << 20 | len(payload) + 4) + payload
    return block(body)


TOUCH = bytes(7) + fields() + bytes(5)


def frame(contacts=(), status=0x80, kind=2, count=None):
    """A reply with the contacts (id, x, y) in the order of the controller"""
    count = len(contacts) if count is None else count
    data = summed(bytes([status, 0, count, 0, 0, 0]))
    if contacts:
        data += summed(b"".join(struct.pack("<BBHHH", i << 4 | kind, 0, x, y, 11) for i, x, y in contacts))
    return data + bytes(90 - len(data))


class TouchProtocol(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(temp.cleanup)
        sources = [PACKAGE / f"{name}.c" for name in ("board/Board", "touch/Goodix", "touch/TouchStream")]
        objects = compile_all([*sources, ROOT / "tests/touch_protocol.c"], ["-O2", *HOST_FLAGS], temp.name, INCLUDE)
        names = ["test_exchange", "test_stream_bytes", "mdr_goodix_identify", "mdr_stream_open", "mdr_stream_report",
                 "mdr_stream_retry", "mdr_stream_close", "mdr_screen", "mdr_stream_descriptor"]
        cls.code = code = ctypes.CDLL(str(shared_library(temp.name, "touch", objects, names)))
        code.test_exchange.argtypes = [Exchange]
        code.test_stream_bytes.restype = ctypes.c_size_t
        code.mdr_screen.argtypes = [ctypes.c_uint]
        code.mdr_screen.restype = ctypes.c_void_p
        code.mdr_stream_descriptor.argtypes = [ctypes.c_void_p, Bytes, ctypes.c_size_t]
        code.mdr_stream_descriptor.restype = ctypes.c_size_t
        code.mdr_goodix_identify.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.POINTER(ctypes.c_uint32), Bytes]
        code.mdr_stream_open.argtypes = [ctypes.c_void_p, ctypes.POINTER(Profile), ctypes.c_void_p, Receive,
                                         ctypes.c_void_p]
        code.mdr_stream_report.argtypes = [ctypes.c_void_p, ctypes.c_uint64, ctypes.c_uint64]
        code.mdr_stream_close.argtypes = code.mdr_stream_report.argtypes
        code.mdr_stream_retry.argtypes = [ctypes.c_void_p, ctypes.c_uint64]
        for function in (code.mdr_goodix_identify, code.mdr_stream_open, code.mdr_stream_close):
            function.restype = ctypes.c_bool

    def test_report_descriptor(self):
        """Decode the HID short items independently of the C encoder."""
        describe = self.code.mdr_stream_descriptor
        self.assertEqual(describe(None, None, 0), 0)
        for side, width, height, mm_x, mm_y in ((MAIN, 1208, 2624, 732, 1590), (REAR, 596, 976, 378, 619)):
            screen = self.code.mdr_screen(side)
            size = describe(screen, None, 0)
            self.assertGreater(size, 0)
            data = (ctypes.c_uint8 * size)()
            self.assertEqual(describe(screen, data, size - 1), 0)
            self.assertEqual(bytes(data), bytes(size))
            self.assertEqual(describe(screen, data, size), size)
            state, saved, collections, fields = {}, [], [], []
            at, usage = 0, None
            while at < size:
                tag, length = data[at] & 0xfc, (0, 1, 2, 4)[data[at] & 3]
                value = int.from_bytes(data[at + 1:at + 1 + length], "little")
                at += 1 + length
                if tag == 0xa4:
                    saved.append(state.copy())
                elif tag == 0xb4:
                    state = saved.pop()
                elif tag & 12 == 4:
                    state[tag] = value
                elif tag == 8:
                    usage = (state[4], value)
                elif tag == 0xa0:
                    collections.append((usage, value))
                    usage = None
                elif tag == 0xc0:
                    collections.pop()
                else:
                    self.assertEqual(collections, [((13, 4), 1)] + ([((13, 34), 2)] if len(fields) < 50 else []))
                    self.assertEqual((state[0x14], state[0x94]), (0, 1))
                    fields.append((tag, state[0x84], usage, state[0x74], value, state[0x24],
                                   state.get(0x44), state.get(0x54), state.get(0x64)))
                    usage = None
            self.assertEqual((at, saved, collections), (size, [], []))
            finger = [(0x80, 1, (13, 66), 1, 2, 1, None, None, None),
                      (0x80, 1, None, 7, 3, 1, None, None, None),
                      (0x80, 1, (13, 81), 8, 2, 9, None, None, None),
                      (0x80, 1, (1, 48), 16, 2, width - 1, mm_x, 14, 17),
                      (0x80, 1, (1, 49), 16, 2, height - 1, mm_y, 14, 17)]
            self.assertEqual(fields, finger * 10 + [(0x80, 1, (13, 84), 8, 2, 10, None, None, None),
                                                     (0xb0, 2, (13, 85), 8, 2, 10, None, None, None)])

    def setUp(self):
        self.memory = {}       # what the controller holds at an address, or a list of its next answers
        self.commands = []     # the bytes of each transfer up to the reply
        self.fails = False     # the serial engine reports an error, or only for a "release"
        self.reports, self.refuses = [], False
        self.exchange, self.receive = Exchange(self.transfer), Receive(self.take)
        self.code.test_exchange(self.exchange)
        self.streams = {}

    def transfer(self, out, answer, size):
        command = bytes(out[:min(size, 8)])
        self.commands.append(command)
        if self.fails and (not answer or self.fails != "release"):
            return -5
        address = int.from_bytes(command[1:5], "big")
        if answer:
            data = self.memory[address]
            data = (data.pop(0) if isinstance(data, list) else data)[:size - 8]
            ctypes.memmove(answer, bytes(8) + data + b"\xee" * (size - 8 - len(data)), size)
        else:
            self.memory[address] = bytes(90)
        return 0

    def take(self, _, connector, ticks, report, size):
        if not self.refuses:
            self.reports.append((connector, ticks, bytes(report[:size])))
        return not self.refuses

    def open(self, connector=MAIN, rotation=None, generation=1, mailbox=MAILBOX, spi=1, deaf=False):
        rotation = (0 if connector == MAIN else 90) if rotation is None else rotation
        self.streams[connector] = ctypes.create_string_buffer(self.code.test_stream_bytes() + 8)
        profile = Profile(generation, connector, Capture(mailbox, rotation, 7))
        return self.code.mdr_stream_open(self.at(connector), profile, spi, Receive() if deaf else self.receive,
                                         None)

    def at(self, connector):
        return ctypes.addressof(self.streams[connector]) + 7 & ~7

    def report(self, reply, connector=MAIN, generation=1, ticks=5):
        self.memory[MAILBOX] = reply
        return self.code.mdr_stream_report(self.at(connector), generation, ticks)

    def retry(self, connector=MAIN, generation=1):
        return self.code.mdr_stream_retry(self.at(connector), generation)

    def close(self, connector=MAIN, generation=1, ticks=9):
        return self.code.mdr_stream_close(self.at(connector), generation, ticks)

    def released(self):
        """Whether the last command was the release of the frame"""
        return self.commands[-1] == b"\xf0" + MAILBOX.to_bytes(4, "big") + b"\0"

    def identify(self, connector, info, about=None):
        self.memory = {VERSION: about or version(connector), INFO: info}
        mailbox, sensor = ctypes.c_uint32(), ctypes.c_uint8()
        if self.code.mdr_goodix_identify(1, connector, mailbox, sensor):
            return mailbox.value, sensor.value
        self.assertEqual((mailbox.value, sensor.value), (0, 0))
        return None

    def test_identity(self):
        for connector in (MAIN, REAR):
            for info in (lists(), lists((5, 10, 10, 10, 8)), lists((0,) * 5, tail=0), lists(tail=407),
                         records((0, bytes(16)), (120, bytes(24)), (160, TOUCH), (230, bytes(28))),
                         records((160, TOUCH[:15])), records((20, bytes(251)), (160, TOUCH))):
                with self.subTest(connector=connector, bytes=len(info)):
                    self.commands.clear()
                    self.assertEqual(self.identify(connector, info), (MAILBOX, 7))
                    self.assertEqual(self.commands, [b"\xf1" + address.to_bytes(4, "big") + b"\xff\xff\xff"
                                                     for address in (VERSION, INFO, INFO)])
            self.assertIsNone(self.identify(connector, lists(), version(MAIN + REAR - connector)))
            self.assertIsNone(self.identify(connector, lists(), version(connector, firmware=GESTURES)))
        for connector in (0, 3):
            self.assertIsNone(self.identify(connector, lists(), version(MAIN)))
        self.fails = True
        self.assertIsNone(self.identify(MAIN, lists()))

    def test_damaged_identity(self):
        """No damaged byte and no impossible length leads to an address."""
        whole = records((120, bytes(24)), (160, TOUCH), (230, bytes(28)))
        for info in (lists(), whole):
            for at in range(len(info)):
                for change in (1, 0x80, 0xff):
                    bad = bytearray(info)
                    bad[at] ^= change
                    self.assertIsNone(self.identify(MAIN, bytes(bad)), (at, change))
        good = version(MAIN)
        for at in range(len(good)):
            self.assertIsNone(self.identify(MAIN, lists(), good[:at] + bytes([good[at] ^ 1]) + good[at + 1:]))
        # Another firmware with a correct sum
        other = bytearray(good[:-2])
        other[21] += 1
        self.assertIsNone(self.identify(MAIN, lists(), summed(other)))
        shared = lists()
        for bad in (b"\xff" * 512, bytes(512), struct.pack("<H", 13) + shared[2:], struct.pack("<H", 1) + shared[2:],
                    lists(tail=408), block(bytes([0, 1]) + bytes(28) + b"\xff" + bytes(300)),
                    lists(touch=fields(0)), lists(touch=fields(header=10)), lists(touch=fields(point=16)),
                    lists(touch=b"", tail=7), records(), records((120, bytes(24))), records((160, TOUCH[:14])),
                    records((160, TOUCH[:13]), (20, bytes(4))), records((160, bytes(20))),
                    summed(whole[:12] + bytes(len(whole) - 14)),
                    summed(whole[:12] + b"\xff" + whole[13:-2])):
            self.assertIsNone(self.identify(MAIN, bad))
        # The length changes between the two reads.
        self.assertEqual(self.identify(MAIN, [shared, shared]), (MAILBOX, 7))
        longer = summed(struct.pack("<H", len(shared) + 1) + shared[2:-2])
        self.assertIsNone(self.identify(MAIN, [shared, longer]))

    def test_fields_end_in_the_sum(self):
        """The sum has the value of the last field, but it is not a part of the information."""
        header = lambda kind, size: struct.pack("<I", kind << 20 | size)
        for head, room, tail in (
                (bytes([0, 1]) + bytes(28) + b"\x96", 300, bytes(4 + 44)),
                (bytes([0, 2]) + bytes(8) + header(20, 255) + b"\xff" * 251 + header(20, 64), 60,
                 header(160, 19) + bytes(7))):
            tail += fields()[:6]
            full, rest = divmod(65536 + 8 - sum(block(head + bytes(room) + tail)[:-2]), 255)
            info = block(head + (b"\xff" * full + bytes([rest])).ljust(room, b"\0") + tail)
            self.assertEqual(info[-8:], fields())
            self.assertIsNone(self.identify(MAIN, info))

    def test_screens(self):
        """Known pixels of both screens, with both turns of the rear one"""
        for rotation in (90, 270):
            before = {MAIN: {}, REAR: {}}
            self.assertTrue(self.open(MAIN) and self.open(REAR, rotation))
            for ticks, (connector, active) in enumerate(hid_replay.sequence()):
                raw = [(i, *hid_replay.grid(connector, rotation, *active[i])) for i in active]
                expected = hid_replay.packet(before[connector], active)
                before[connector] = active
                self.reports.clear()
                self.assertEqual(self.report(frame(raw), connector, ticks=ticks), HANDLED)
                self.assertTrue(self.released())
                self.assertEqual(self.reports, [(connector, ticks, expected)] if expected else [])
            self.assertTrue(self.close(MAIN) and self.close(REAR))

    def test_ten_contacts(self):
        contacts = [(i, 100 * i, 200 * i) for i in (3, 0, 9, 1, 8, 2, 7, 5, 4, 6)]
        self.assertTrue(self.open())
        self.assertEqual(self.report(frame(contacts)), HANDLED)
        positions = {i: (x, y) for i, x, y in contacts}
        self.assertEqual(self.reports.pop()[2], hid_replay.packet({}, positions))
        self.assertTrue(self.close())
        self.assertEqual(self.reports.pop(), (MAIN, 9, hid_replay.packet(positions, {})))

    def test_reused_id(self):
        """A contact that ends and comes back elsewhere is never a movement."""
        self.assertTrue(self.open())
        steps = [{4: (10, 20)}, {}, {4: (900, 2000)}, {5: (900, 2000)}, {4: (1, 2), 5: (3, 4)}]
        before = {}
        for active in steps:
            self.assertEqual(self.report(frame([(i, *at) for i, at in active.items()])), HANDLED)
            self.assertEqual(self.reports.pop()[2], hid_replay.packet(before, active))
            before = active

    def test_broken_frames(self):
        two = frame([(1, 10, 20), (2, 30, 40)])
        broken = [two[:at] + bytes([two[at] ^ change]) + two[at + 1:]
                  for at in range(8 + 16 + 2) for change in (1, 0x80)]
        broken += [b"\xff" * 90, two[:16] + b"\xee" * 74, two[:8] + b"\xee" * 82, two[:1] + b"\xee" * 89,
                   frame([(1, 10, 20), (1, 30, 40)]), frame([(10, 10, 20)]), frame([(15, 10, 20)]),
                   frame([(i % 10, 1, 1) for i in range(10)], count=11), frame([(1, 10, 20)], count=2)]
        for connector, (columns, rows) in GRID.items():
            for turn in ((0,) if connector == MAIN else (90, 270)):
                self.assertTrue(self.open(connector, turn))
                self.assertEqual(self.report(frame([(3, columns - 1, rows - 1)]), connector), HANDLED)
                known = self.reports.pop()[2]
                self.assertEqual(self.report(frame([(3, columns, rows)]), connector), HANDLED)
                self.assertEqual(self.reports.pop()[2], known)
                outside = [frame([(3, 5, 6), (4, *at)]) for at in ((columns + 1, 0), (0, rows + 1), (0xffff, 0xffff))]
                for bad in broken + outside:
                    self.commands.clear()
                    self.assertEqual(self.report(bad, connector), REPROBE)
                    # The controller is started again, so the frame is not worth a release.
                    self.assertEqual((len(self.commands), self.reports), (1, []))
                # What the consumer knew before is released.
                self.assertTrue(self.close(connector))
                self.assertEqual(self.reports.pop()[2], b"\1\0" + known[2:])

    def test_lost_transfers(self):
        self.assertTrue(self.open())
        self.fails = True
        self.assertEqual(self.report(frame([(1, 2, 3)])), REPROBE)
        self.assertEqual((len(self.commands), self.reports), (1, []))
        # The controller may still hold a frame that was not released, and would never send another.
        self.fails = "release"
        self.assertEqual(self.report(frame([(1, 2, 3)])), REPROBE)
        self.assertTrue(self.released())
        self.assertEqual(self.reports, [])

    def test_other_events(self):
        """A frame without contacts of fingers neither adds nor ends one."""
        self.assertTrue(self.open())
        self.assertEqual(self.report(frame([(1, 2, 3)])), HANDLED)
        self.reports.clear()
        pen = summed(bytes([0x80, 0, 1, 0, 0, 0])) + summed(bytes([3]) + bytes(15)) + bytes(64)
        for reply in (frame(status=0x40, count=3), frame(status=0x20), pen):
            self.assertEqual(self.report(reply), HANDLED)
            self.assertTrue(self.released())
        # The release of a frame that is not there could hit the next one.
        self.assertEqual(self.report(bytes(90)), HANDLED)
        self.assertFalse(self.released())
        self.assertEqual(self.reports, [])
        self.assertTrue(self.close())
        self.assertEqual(self.reports.pop()[2], hid_replay.packet({1: (2, 3)}, {}))

    def test_back_pressure(self):
        down, moved, other = {1: (10, 20)}, {1: (11, 21)}, {2: (30, 40)}
        reply = {id(s): frame([(i, *at) for i, at in s.items()]) for s in (down, moved, other)}
        self.assertTrue(self.open())
        self.assertEqual(self.retry(), HANDLED)
        self.refuses = True
        self.assertEqual(self.report(reply[id(down)], ticks=1), BACKPRESSURE)
        self.assertTrue(self.released())
        self.assertEqual(self.retry(), BACKPRESSURE)
        # The next frame stays in the controller.
        self.commands.clear()
        self.assertEqual(self.report(reply[id(other)], ticks=2), BACKPRESSURE)
        self.assertEqual((self.commands, self.reports), ([], []))
        self.refuses = False
        self.assertEqual(self.report(reply[id(other)], ticks=3), HANDLED)
        self.assertEqual(self.retry(), HANDLED)
        self.assertEqual(self.reports, [(MAIN, 1, hid_replay.packet({}, down)),
                                        (MAIN, 3, hid_replay.packet(down, other))])
        # A refused movement, then the end of the session: the consumer knows the old position only.
        self.assertEqual(self.report(reply[id(down)], ticks=4), HANDLED)
        self.reports.clear()
        self.refuses = True
        self.assertEqual(self.report(reply[id(moved)], ticks=5), BACKPRESSURE)
        self.assertFalse(self.close(ticks=6))
        self.assertEqual(self.retry(), BACKPRESSURE)
        self.refuses = False
        self.assertTrue(self.close(ticks=7))
        self.assertEqual(self.reports, [(MAIN, 7, hid_replay.packet(down, {}))])

    def test_unknown_contact_ends_silently(self):
        """The consumer never took the contact, so it gets no release either."""
        self.assertTrue(self.open())
        self.refuses = True
        self.assertEqual(self.report(frame([(1, 2, 3)])), BACKPRESSURE)
        self.assertTrue(self.close())
        self.assertEqual(self.reports, [])

    def test_stale_callers(self):
        self.assertTrue(self.open(generation=8))
        for generation in (0, 7, 9, 1 << 32 | 8):
            self.assertEqual(self.report(frame([(1, 2, 3)]), generation=generation), STALE)
            self.assertEqual(self.retry(generation=generation), STALE)
            self.assertFalse(self.close(generation=generation))
        self.assertEqual((self.commands, self.reports), ([], []))
        # An open stream cannot be taken over, a closed one has no callers.
        profile = Profile(9, MAIN, Capture(MAILBOX, 0, 7))
        again = lambda: self.code.mdr_stream_open(self.at(MAIN), profile, 1, self.receive, None)
        self.assertFalse(again())
        self.assertTrue(self.close(generation=8))
        self.assertFalse(self.close(generation=8))
        self.assertEqual(self.report(frame(), generation=8), STALE)
        self.assertEqual(self.report(frame(), generation=0), STALE)
        self.assertTrue(again())
        self.assertEqual(self.report(frame([(1, 2, 3)]), generation=9), HANDLED)
        self.assertEqual(self.report(frame(), generation=8), STALE)

    def test_refused_profiles(self):
        for changes in (dict(connector=0), dict(connector=3), dict(rotation=90), dict(rotation=180), dict(rotation=270),
                        dict(connector=REAR, rotation=0), dict(connector=REAR, rotation=180), dict(generation=0),
                        dict(mailbox=0), dict(spi=None), dict(deaf=True)):
            with self.subTest(changes=changes):
                self.assertFalse(self.open(**changes))
        good = Profile(1, MAIN, Capture(MAILBOX, 0, 7))
        self.assertFalse(self.code.mdr_stream_open(self.at(MAIN), None, 1, self.receive, None))
        self.assertFalse(self.code.mdr_stream_open(None, good, 1, self.receive, None))
        self.assertEqual(self.code.mdr_stream_report(None, 1, 1), STALE)
        self.assertEqual(self.commands, [])


if __name__ == "__main__":
    unittest.main()
