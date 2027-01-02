# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Play and record with remote/AudioService.c through the simulated ADSP of tests/test_adsp_service.py.

Its services for audio are those of the tests of the pinned UniXNU-sm8975-common. A known wave goes
through the samples in memory, the commands of the driver and the wires, and comes back. The program
in tests/adsp_service.c stops with an error if a function is called after the end of its sound."""
import struct
import sys
import unittest

from sequence import SOC

sys.path.insert(0, str(SOC / "tests"))
import audio
import test_glink as glink
import test_adsp_service
from audio import AudioService
from remote import FATAL
from test_adsp import CODE, DTB
from test_adsp_service import IDLE, POLL
from test_scm import SHUTDOWN

SPEAKER, EARPIECE, MICROPHONES = range(3)
SLOTS, FAST, BASE, STEP = 3, 2, 0x1_0400_0000, 0x10_0000
WIRE = "slots", 0, 3             # one interface that carries all channels


class Ram:
    """The ADSP reaches the samples of a route only while its sound is not over."""

    def __init__(self, test):
        self.test = test

    def read(self, address, size):
        (value,) = self.test.call("M", *divmod(address - BASE, STEP), size)
        return value.to_bytes(size + 1, "big")[1:]

    def write(self, address, data):
        self.test.call("N", *divmod(address - BASE, STEP), len(data), int.from_bytes(b"\1" + data, "big"))


class Sound(AudioService):
    """The second channel of the firmware. Both share the rings."""
    number = 41

    def __init__(self, talker, ram):
        self.talker = talker
        super().__init__(talker.device, talker.size, ram)

    def put(self, data):
        self.talker.put(data)

    def connect(self):
        self.name(self.number, "adsp_apps")
        self.say(glink.OPEN_SEEN, 2)
        self.lend(64, 64, 512, 1024)


def wave(count, first=0):
    return [tuple((-1 if c else 1)*((i*7 + c*1009) % 0x7ffe + 1) for c in range(2)) for i in range(first, first + count)]


class AudioServiceTest(test_adsp_service.AdspServiceTest):
    def attach(self, known=(SPEAKER, EARPIECE, MICROPHONES), **options):
        """All routes use one interface with four slots, as a speaker and a microphone on one bus do."""
        device = super().attach(**options)
        self.sound = self.talker.sound = Sound(self.talker, Ram(self))
        self.sound.restart()
        device.controller.sent[glink.SIGNAL] = self.talker.signal
        for route in range(3):
            address = BASE + route*STEP
            kind = SLOTS if route in known else 0
            self.assertEqual(self.call("e", route, kind, 3, 48000, 32, 4, address >> 32, address & 0xffffffff, 0x4000), [1])
        return device

    def play(self, route=SPEAKER, rate=48000, frames=480, periods=4, most=480, stop_at=0, again=0):
        return self.call("p", route, rate, frames, periods, most, stop_at, again)[0]

    def go_on(self, ms, poll=FAST):
        """Time passes for the service and for the ADSP."""
        for _ in range(0, ms, 2):
            self.sound.advance(2)
            self.owner.clock += 2
            self.assertEqual(self.run_once(), poll)

    def ends(self):
        return [s for s in self.told() if isinstance(s, tuple) and s[0] == "ended"]

    def heard(self):
        """The two channels that we play, without the silence in front"""
        frames = self.sound.heard.get(WIRE, [])
        self.assertTrue(all(frame[2:] == (0, 0) for frame in frames))
        frames = [(a >> 16, b >> 16) for a, b, *_ in frames]
        return frames[next((i for i, frame in enumerate(frames) if frame != (0, 0)), len(frames)):]

    def recorded(self):
        (value,) = self.call("k")
        data = value.to_bytes((value.bit_length() + 7) // 8, "big")[1:]
        frames = list(struct.iter_unpack("<2h", data))
        return frames[next((i for i, frame in enumerate(frames) if frame != (0, 0)), len(frames)):]

    def check_wave(self, frames, least):
        self.assertGreater(len(frames), least)
        self.assertEqual(frames, wave(len(frames)))

    def start_all(self):
        self.go()
        self.assertEqual((self.run_once(), self.call("r")), (POLL, [1]))

    def test_sound_arguments(self):
        self.start_all()
        self.assertEqual(self.call("B"), [1])

    def test_sound_loopback(self):
        """What is played comes back from the wire bit by bit, each channel in its place."""
        self.start_all()
        self.assertEqual((self.play(), self.play(MICROPHONES)), (1, 1))
        self.go_on(100)
        self.check_wave(self.heard(), 4000)
        self.check_wave(self.recorded(), 3000)
        # The other direction of the interface is in use already, and so is the route.
        self.assertEqual((self.play(EARPIECE), self.play(SPEAKER)), (0, 0))
        for route in (SPEAKER, MICROPHONES):
            self.assertEqual(self.call("q", route), [1])
        self.assertEqual((self.run_once(), sorted(self.ends())), (POLL, [("ended", 0, 0), ("ended", 2, 0)]))
        self.assertEqual((self.sound.maps, self.sound.graphs), ({}, {}))
        # The same way through the earpiece
        self.sound.heard.clear()
        self.assertEqual(self.play(EARPIECE), 1)
        self.go_on(50)
        self.check_wave(self.heard(), 1500)

    def test_sound_rate(self):
        """Samples with another rate keep their length."""
        self.start_all()
        self.assertEqual(self.play(rate=16000, frames=160, most=160), 1)
        self.go_on(100)
        frames = self.heard()
        self.assertGreater(len(frames), 4000)
        self.assertEqual(frames[::3], wave(len(frames[::3])))

    def test_sound_gaps(self):
        """A program that fills too little is heard with pauses and never with old samples."""
        self.start_all()
        self.assertEqual(self.play(most=100), 1)
        self.go_on(100)
        frames = self.heard()
        for i in range(8):
            self.assertEqual(frames[480*i:480*(i + 1)], wave(100, 100*i) + [(0, 0)]*380)

    def test_sound_stops_itself(self):
        """A stop from within is the last call, apart from the end. A new sound can start right there."""
        self.start_all()
        self.assertEqual(self.play(stop_at=3, again=1), 1)
        self.assertEqual(self.run_once(), FAST)
        self.assertEqual([s for s in self.told() if s[0] == "ended"], [("ended", 0, 0)])
        self.go_on(40)
        self.check_wave(self.heard(), 1000)
        self.assertEqual(self.ends(), [])

    def test_sound_not_known(self):
        """A route that nobody has read from the phone stays off, and so does everything before the ADSP is ready."""
        self.attach(known=(MICROPHONES,))
        self.assertEqual((self.play(MICROPHONES), self.open(), self.play(MICROPHONES)), (0, 1, 0))
        self.assertEqual((self.run_once(), self.call("r"), self.run_once(), self.call("r")), (0, [0], POLL, [1]))
        self.assertEqual([self.play(route) for route in range(3)], [0, 0, 1])

    def test_sound_of_the_phone(self):
        """The interfaces in docs/audio-hardware.md. The speaker stays off without its protection."""
        self.attach()
        self.assertEqual((self.call("E"), self.open(), self.run_once(), self.run_once()), ([1], 1, 0, POLL))
        self.assertEqual([self.play(route) for route in range(3)], [0, 1, 1])
        bus, codec = ("slots", 0, 4), ("codec", 10, 1)
        self.sound.sources[codec] = lambda channel, index: wave(1, index)[0][channel] << 8  # 24 bits
        self.go_on(60)
        found = {graph.interface: graph for graph in self.sound.graphs.values()}
        self.assertEqual(set(found), {bus, codec})
        earpiece, microphones = found[bus], found[codec]
        # TDM on a shared line, slot 0 of 4 with 32 bits each, line 1, clocks from here, one bit of delay
        self.assertEqual(earpiece.setting(3, "interface"), (0, 4, 0, 1, 1, 4, 32, 2, 48000, 1, 0, 0, 1, 0, 0, 0))
        self.assertEqual(earpiece.setting(3, "wire"), (48000, 32, 1))
        self.assertEqual(self.sound.clocks, {0x508: 6144000})
        self.assertEqual(microphones.setting(0, "interface"), (10, 1, 6))
        self.assertEqual(microphones.setting(0, "wire"), (48000, 24, 2))
        # Both channels of the sound in one
        frames = [frame[0] >> 16 for frame in self.sound.heard[bus]]
        first = next(i for i, frame in enumerate(frames) if frame)
        self.assertGreater(len(frames) - first, 2000)
        for frame, (left, right) in zip(frames[first:], wave(len(frames) - first)):
            self.assertAlmostEqual(frame, (left + right)/2, delta=1)
        self.assertGreater(len(self.recorded()), 1500)

    def test_sound_after_a_crash(self):
        """A crash ends every sound once. The next one starts as soon as the ADSP is back."""
        self.start_all()
        self.assertEqual((self.play(again=1), self.play(MICROPHONES)), (1, 1))
        self.go_on(30)
        self.told()
        self.firmware.raise_bits(FATAL)
        self.assertEqual(self.run_once(), POLL)
        story = self.told()
        ends = [s for s in story if s[0] == "ended"]
        self.assertEqual(ends, [("ended", 0, 1), ("ended", 2, 1)])
        # The memory is free only when the secure world has turned the ADSP off.
        self.assertLess(story.index((SHUTDOWN, DTB)), story.index(ends[0]))
        self.assertEqual((self.call("r"), self.play()), ([0], 0))
        self.assertEqual((self.run_once(), self.run_once(), self.call("r")), (0, POLL, [1]))
        self.assertEqual(self.play(), 1)
        self.go_on(40)
        self.check_wave(self.heard(), 1000)

    def test_sound_without_an_answer(self):
        """If the services for audio hang with our memory, the ADSP starts again."""
        for opcode, failed in ((audio.PREPARE, 1), (audio.CLOSE, 0)):
            self.start_all()
            self.sound.mute.add(opcode)
            self.assertEqual(self.play(), 1)
            self.assertEqual((self.run_once(), self.run_once()), (FAST, FAST))
            if not failed:
                self.assertEqual((self.call("q", SPEAKER), self.run_once()), ([1], FAST))
            self.owner.clock += 4000
            self.assertEqual((self.run_once(), self.ends(), self.state()[1:3]), (FAST, [], (1, 0)))
            self.owner.clock += 1100
            self.assertEqual((self.run_once(), self.ends(), self.state()[1:3]), (POLL, [("ended", 0, failed)], (1, 1)))
            self.assertEqual((self.run_once(), self.run_once(), self.play()), (0, POLL, 1))
            self.go_on(40)
            self.check_wave(self.heard(), 1000)

    def test_sound_at_the_end(self):
        """The memory is kept until the ADSP is off for sure."""
        self.start_all()
        self.assertEqual(self.play(), 1)
        self.go_on(30)
        self.told()
        self.world.failing[SHUTDOWN, CODE] = 1
        self.assertEqual((self.close(), self.ends()), (0, []))
        self.assertEqual((self.close(), self.ends()), (1, [("ended", 0, 1)]))
        self.assertEqual(self.run_once(), IDLE)
        self.check_off()


# Only the tests of this file
for name in dir(test_adsp_service.AdspServiceTest):
    if name.startswith("test_"):
        setattr(AudioServiceTest, name, None)

if __name__ == "__main__":
    unittest.main()
