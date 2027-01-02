# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Run remote/AdspService.c with the kits below it against a simulated ADSP with services.

The shared memory, the secure world, the mailbox and the firmware are those of the tests of the
pinned UniXNU-sm8975-common. What is added here is the owner with its supplies and its memory,
and firmware that opens its channel, announces services and answers."""
import subprocess
import sys
import tempfile
from pathlib import Path
import unittest

from sequence import INCLUDE, KITS, PACKAGE, ROOT, SOC

sys.path.insert(0, str(SOC / "tests"))
import test_glink as glink
from bridge import HOST_FLAGS, Bridge, Violation
from remote import ADSP, ANY, FATAL, HANDOVER, READY, SIGNAL, Device
from test_adsp import CODE, DTB, PLACES, SAY, Firmware, World
from test_image import hashes, header, mbn, mdt, parts
from test_qrtr import (BEHIND, BYE, DATA, FAR, HELLO, NEW_SERVICE, NO_CLIENT, NO_SERVICE, RESUME, US, Router, control, old)
from test_scm import AUTH, INIT, SETUP, SHUTDOWN

IDLE, POLL, RETRY, STABLE = 0xffffffff, 10, 1000, 60000
NEVER, LATER, SENT = range(3)
PAGE, ROOM = 0x4000, {DTB: 0x10000, CODE: 0x40000}
KIT = [f"ArtCore/{name}.c" for name in ("Scm", "Image")] + [f"ArtRemote/{name}.c" for name in (
    "Smem", "Ipcc", "Aoss", "Smp2p", "Pipe", "Glink", "Message", "Qrtr", "Adsp", "Rpc", "Files",
    "Folder")] + [
    f"ArtAudio/{name}.c" for name in ("Audio", "Gpr", "Graph")] + [
    "ArtRemote/Qmi.c", "ArtSensor/Fields.c", "ArtSensor/Sensor.c"]
# Service, instance and port of ours for each user, then the services of the firmware
SENSORS, AUDIO = (400, 0, 0x4001), (1234, 2, 0x4002)
SERVICES = ((66, 1, 20), (400, 1, 21), (1234, 1, 22), (1234, 2, 23))


class Phone(Device):
    """A partition for the ADSP and the one that all processors share."""
    size, extent = 0x20000, 0xc000

    def __init__(self):
        super().__init__(hosts=((0, ADSP), (ANY, ANY)), items=512)


class Talker(Router):
    """The channel and the services of the firmware. It is silent while the ADSP does not run."""

    def __init__(self, device, firmware):
        super().__init__(device, 0x1000)
        self.firmware = firmware
        self.services = SERVICES
        self.echoes = False
        self.sound = None        # the services for audio on the second channel
        self.files = None        # the program that reads files, on a channel of its own
        self.hubs = {}           # port: a service that answers with a list of messages

    @property
    def alive(self):
        return self.firmware.since is not None and not self.firmware.levels & FATAL

    def boot(self):
        if self.at is None:
            self.at = self.device.allocate(ADSP, glink.IN, self.size)
        if any(self.cursor(i) for i in range(4)):
            raise Violation("the rings have records of the last run")
        self.clear()
        self.records.clear()
        for other in self.others().values():
            other.records.clear()
            other.restart()

    def others(self):
        """What is behind the other channels, by the number that the kernel has for each"""
        return dict(enumerate((other for other in (self.sound, self.files) if other), 2))

    def signal(self):
        self.signals += 1
        if self.alive:
            self.read()
            for other in self.others().values():
                other.read()

    def take(self):
        records, others = super().take(), self.others()
        for record in records:
            if record[1] in others:
                others[record[1]].records.append(record)
        records = [r for r in records if r[1] not in others]
        for command, number, _, data in records:
            if command == glink.VERSION:
                self.say(glink.VERSION_SEEN, 1, 1)
                self.say(glink.VERSION, 1, 1)
            elif command == glink.VERSION_SEEN:
                self.name(self.number, "IPCRTR")
                for other in self.others().values():
                    other.connect()
            elif command == glink.OPEN:
                if (number, data) != (1, b"IPCRTR\0"):
                    raise Violation(f"channel {data}")
                self.say(glink.OPEN_SEEN, 1)
                self.lend(64, 0x2000, 0x2000)
        return records

    def arrive(self, *arguments):
        super().arrive(*arguments)
        kind, source, _, port, confirm, body = self.packets[-1]
        if kind == HELLO:
            self.send(old(HELLO, control(HELLO)))
            for service in self.services:
                self.announce(*service)
        elif kind == DATA and self.echoes:
            self.say_to(source, port, b"re: " + body)
        elif kind == DATA and port in self.hubs:
            if confirm:
                self.send(old(RESUME, control(RESUME, FAR, port), (FAR, port), (US, source)))
            for answer in self.hubs[port].handle(body):
                self.say_to(source, port, answer)

    def announce(self, service, instance, port, node=FAR, kind=NEW_SERVICE):
        self.send(old(kind, control(kind, service, instance, node, port)))

    def say_to(self, target, port, data, node=FAR):
        self.send(old(DATA, data, (node, port), (US, target)))

    def heard(self):
        """Messages with the port that sent them and the one that they are for."""
        return [(source, port, body) for kind, source, _, port, _, body in super().heard() if kind == DATA]


class Processor(Firmware):
    def __init__(self, device):
        super().__init__(device)
        self.talker = Talker(device, self)

    def start(self):
        super().start()
        self.talker.boot()


class Ground(World):
    """The secure world, which also reads the metadata."""

    def __init__(self, device, firmware):
        super().__init__(device, firmware)
        self.owner = None
        self.expected = {}       # metadata of each part
        self.failing = {}        # calls that fail this many times more
        device.channel.accept = self.accept

    def accept(self, text):
        if self.device.channel.broken:
            self.device.channel.messages.pop()
        else:
            self.story.append(text)

    @property
    def powered(self):
        return self.owner is not None and self.owner.state == "on"

    @powered.setter
    def powered(self, value):
        """Only the supplies change it."""

    def finish(self, function, kinds, *arguments):
        processor = arguments[0]
        if function == INIT and self.owner.take("metadata") != self.expected[processor]:
            raise Violation("metadata of another image")
        key = function, processor
        self.refused.discard(key)
        if self.failing.get(key):
            self.failing[key] -= 1
            self.refused.add(key)
        return super().finish(function, kinds, *arguments)


class Owner:
    """What the kernel supplies. The rules of the supplies are those of power/Supply.h."""
    SUPPLY, STATE, LENT, LOAD, CLOCK, CONNECTED, RECEIVED, METADATA, ENDED, PRESENT, TAKEN = range(0, 44, 4)

    def __init__(self, world):
        self.world, self.clock = world, 0
        self.state = "off"       # or on or part
        self.ons, self.offs = [], []   # what comes of the next votes in place of success
        self.present = True      # there is a power state
        self.answer = None
        self.words = {}
        self.refuse_load = 0     # loads that fail
        self.sessions = {}

    def needed(self):
        world = self.world
        return any(step != "off" for step in world.steps.values()) and not world.firmware.levels & HANDOVER

    def vote(self, on):
        if on:
            if self.state != "off":
                raise Violation("vote for a block that is not off")
            result = self.ons.pop(0) if self.ons else "on"
            self.state = result
            self.world.story.append("power" if result == "on" else f"no power, {result}")
            return result == "on"
        if self.state == "off":
            return True
        if self.needed():
            raise Violation("the votes are still needed")
        if self.offs:
            self.state = self.offs.pop(0)
            self.world.story.append(f"not dark, {self.state}")
            return False
        self.state = "off"
        self.world.story.append("dark")
        return True

    def take(self, what):
        """One block of bytes that starts with its length."""
        words = self.words.pop(getattr(self, what.upper()), [0])
        if len(words) != 1 + words[0]:
            raise Violation(f"length of {what}")
        return bytes(words[1:])

    def write(self, offset, value):
        if offset == self.SUPPLY:
            self.answer = self.vote(value)
            return
        words = self.words.setdefault(offset, [])
        words.append(value)
        if offset == self.CONNECTED and len(words) == 2:
            user, session = self.words.pop(offset)
            if session and (self.sessions.get(user) or session in self.sessions.values()):
                raise Violation("session in a session")
            if not session and not self.sessions.get(user):
                raise Violation("end of no session")
            self.sessions[user] = session
            self.world.story.append(("connected", user, session))
        elif offset == self.ENDED and len(words) == 2:
            self.world.story.append(("ended", *self.words.pop(offset)))
        elif offset == self.PRESENT and len(words) == 2:
            self.world.story.append(("present", *self.words.pop(offset)))
        elif offset == self.TAKEN and len(words) == 1 + words[0]:
            _, sensor, taken, count, *rest = self.words.pop(offset)
            reports = []
            while rest:
                high, low, size, *rest = rest
                reports.append((high << 32 | low, bytes(rest[:size])))
                rest = rest[size:]
            if len(reports) != count:
                raise Violation("reports are missing")
            self.world.story.append(("taken", sensor, taken, reports))
        elif offset == self.RECEIVED and len(words) > 2 and len(words) == 4 + 2*words[2]:
            user, session, size, *rest = self.words.pop(offset)
            if rest[:size] != rest[size + 1:] or self.sessions.get(user) != session:
                raise Violation("message of another session")
            self.world.story.append(("received", user, session, bytes(rest[:size])))

    def read(self, offset):
        world = self.world
        if offset == self.SUPPLY:
            return self.answer
        if offset == self.STATE:
            return ("off", "on", "part").index(self.state)
        if offset == self.LENT:
            return self.present
        if offset == self.CLOCK:
            return self.clock + world.device.time
        high, low, total, size, *data = self.words.pop(offset)
        address = high << 32 | low
        processor = next((p for p, (_, at) in PLACES.items() if at <= address and address + total <= at + ROOM[p]), None)
        if processor is None or len(data) != size:
            raise Violation(f"load to {address:#x}")
        if world.steps[processor] not in ("checked", "placed"):
            raise Violation("write to protected memory")
        if self.refuse_load:
            self.refuse_load -= 1
            return 0
        world.loaded[processor].append([address - PLACES[processor][1], bytes(data), total])
        return 1


class AdspServiceTest(Bridge):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(folder.cleanup)
        cls.exe = Path(folder.name) / "service.exe"
        subprocess.run(["clang", "-std=c11", "-O1", "-g", "-Wall", "-Wextra", "-Werror", "-fno-omit-frame-pointer",
                        "-fsanitize=address,undefined", "-fno-sanitize-recover=all", *HOST_FLAGS,
                        *(f"-I{path}" for path in (*INCLUDE, SOC / "tests")), *(KITS / name for name in KIT),
                        *(PACKAGE / f"remote/{name}.c" for name in (
                            "AdspService", "AudioService", "SensorFiles", "SensorReports", "SensorService")),
                        ROOT / "tests/adsp_service.c", "-o", cls.exe], check=True)

    def attach(self, users=(SENSORS, AUDIO), build=mdt):
        device = self.start(Phone())
        self.firmware = firmware = Processor(device)
        self.talker = firmware.talker
        device.controller.sent[SIGNAL] = firmware.signal
        self.world = world = device.secure = Ground(device, firmware)
        self.owner = world.owner = device.owner_of_adsp = Owner(world)
        self.assertEqual(self.call("o", 5, device.size), [1])
        for index, processor in enumerate((DTB, CODE)):
            self.part(index, processor, parts(base=PLACES[processor][1], count=index + 1), build)
        self.users(*users)
        device.time = self.seen = 0
        return device

    def file(self, part, number, data):
        self.assertEqual(self.call("f", part, number, len(data), *data), [1])

    def part(self, index, processor, table, build=mdt):
        """Give the service one part of the firmware. Its data differs in every segment."""
        data, memory = build(table), PLACES[processor][1]
        self.file(index, 0, data)
        expected = []
        for i, s in enumerate(table):
            content = bytes([i] if build is mbn else [0x40*index + i])*s[4] if s[0] == 1 else b""
            if build is mdt:
                self.file(index, i + 1, content)
            if s[0] == 1:
                expected.append([s[3] - memory, content, s[5]])
        self.metadata = header(table) + hashes(table)
        self.world.expected[processor] = self.metadata
        self.world.images[processor] = expected, 0x2000*(index + 1) + 0x3000 if table[1][6] & 1 << 27 else None
        self.place(index, count=len(table) if build is mdt else 0)

    def place(self, index, memory=None, size=None, pages=None, page_bytes=PAGE, count=None, mapped=1):
        processor = (DTB, CODE)[index]
        values = [PLACES[processor][1] if memory is None else memory, ROOM[processor] if size is None else size,
                  PLACES[processor][0] if pages is None else pages, page_bytes]
        words = [w for value in values for w in (value >> 32, value & 0xffffffff)]
        self.assertEqual(self.call("a", index, *words, 5 if count is None else count, len(self.world.expected[processor]),
                                   mapped), [1])

    def users(self, *users):
        self.assertEqual(self.call("u", len(users), *(w for user in users for w in user)), [1])

    def open(self):
        return self.call("O")[0]

    def close(self):
        return self.call("C")[0]

    def run_once(self):
        return self.call("R")[0]

    def told(self):
        """What happened since the last call."""
        story = self.world.story[self.seen:]
        self.seen = len(self.world.story)
        return story

    def users_told(self):
        return [s for s in self.told() if isinstance(s, tuple) and s[0] in ("connected", "received")]

    def state(self):
        running, starts, failures, strays, *reason = self.call("s")
        return running, starts, failures, strays, bytes(reason)

    def send(self, user, session, data=b"ask"):
        return self.call("S", user, session, len(data), *data)[0]

    def go(self, **options):
        """Open the service, start the ADSP and find both services."""
        device = self.attach(**options)
        self.assertEqual((self.open(), self.run_once(), self.run_once()), (1, 0, POLL))
        self.assertEqual(self.state()[:3], (1, 1, 0))
        return device

    def check_off(self):
        """Nothing of the ADSP is on and its memory is free."""
        world = self.world
        self.assertEqual((world.steps, self.owner.state), ({CODE: "off", DTB: "off"}, "off"))
        self.assertEqual(any(self.owner.sessions.values()), False)
        said = [s for s in self.device.channel.messages]
        self.assertEqual(said, [SAY % "on", SAY % "off"]*(len(said) // 2))

    STARTED = [SAY % "on", "power", (INIT, DTB), (SETUP, DTB), (AUTH, DTB), (INIT, CODE), (SETUP, CODE), (AUTH, CODE),
               "dark"]
    STOPPED = ["power", (SHUTDOWN, CODE), (SHUTDOWN, DTB), SAY % "off", "dark"]

    def test_arguments(self):
        self.attach()
        self.assertEqual(self.call("b"), [1])

    def test_life(self):
        for build in (mdt, mbn):
            self.attach(build=build)
            for life in range(2):
                first = 1 + 2*life
                self.assertEqual((self.open(), self.open(), self.told()), (1, 0, []))
                self.assertEqual((self.run_once(), self.told()), (0, self.STARTED))
                self.assertEqual((self.run_once(), self.told()), (POLL, [("connected", 0, first),
                                                                         ("connected", 1, first + 1)]))
                self.assertEqual((self.run_once(), self.told(), self.state()), (POLL, [], (1, 1, 0, 0, b"")))
                # The users hear of the end first.
                self.assertEqual((self.close(), self.told()), (1, [("connected", 0, 0), ("connected", 1, 0),
                                                                   *self.STOPPED]))
                self.check_off()
                self.assertEqual((self.firmware.requests, self.run_once(), self.close()), (life + 1, IDLE, 1))

    def test_messages(self):
        self.go()
        self.users_told()
        self.assertEqual(self.send(0, 1, b"sensors?"), SENT)
        self.assertEqual(self.send(1, 2, b"audio?"), SENT)
        self.assertEqual(self.talker.heard(), [(0x4001, 21, b"sensors?"), (0x4002, 23, b"audio?")])
        self.talker.say_to(0x4002, 23, b"loud")
        self.talker.say_to(0x4001, 21, b"light")
        self.assertEqual((self.run_once(), self.users_told()), (POLL, [("received", 1, 2, b"loud"),
                                                                       ("received", 0, 1, b"light")]))
        # From another port or node, or for a port that nobody has
        for target, port, node in ((0x4001, 23, FAR), (0x4001, 21, BEHIND), (0x4003, 21, FAR)):
            self.talker.say_to(target, port, b"stray", node)
        self.assertEqual((self.run_once(), self.users_told(), self.state()), (POLL, [], (1, 1, 0, 3, b"")))
        # A session belongs to one user, and there is no message without content.
        for user, session in ((0, 2), (1, 1), (0, 0), (0, 3), (2, 1), (0xffffffff, 1)):
            self.assertEqual(self.send(user, session), NEVER)
        self.assertEqual((self.send(0, 1, b""), self.talker.heard()), (NEVER, []))

    def test_answers_from_within(self):
        """A user may send while it is told something."""
        self.attach()
        self.call("A", 1)
        self.assertEqual((self.open(), self.run_once(), self.run_once()), (1, 0, POLL))
        self.assertEqual(self.talker.heard(), [(0x4001, 21, b"hello")])
        self.call("A", 1)
        self.talker.say_to(0x4002, 23, b"and you?")
        self.run_once()
        self.assertEqual(self.talker.heard(), [(0x4002, 23, b"hello")])

    def test_late_sending(self):
        """The firmware has lent three buffers and returns them late."""
        self.go()
        self.talker.holds = True
        self.assertEqual([self.send(0, 1, b"x") for _ in range(4)], [SENT, SENT, SENT, LATER])
        self.talker.release()
        self.assertEqual((self.run_once(), self.send(0, 1, b"x")), (POLL, SENT))

    # The range of the firmware and its memory

    def test_places(self):
        """Nothing is touched if a part does not fit its memory or two places overlap."""
        self.attach()
        dtb, code, smem = PLACES[DTB], PLACES[CODE], 0x82700000
        fine = dict(size=0x5000), dict(size=0x10000), dict(memory=code[1] - 0x5000, size=0x5000)
        bad = [dict(memory=0), dict(size=0), dict(size=0x4000), dict(size=0x5800), dict(memory=dtb[1] + 0x800),
               dict(memory=2**64 - 0x10000, size=0x10000), dict(memory=code[1]), dict(memory=code[1] - 0x4000, size=0x5000),
               dict(memory=code[1] + ROOM[CODE] - 0x1000), dict(memory=code[1] - 0x10000, size=0x100000),
               # Shared memory, the command database, registers
               dict(memory=smem), dict(memory=smem - 0xf000), dict(memory=smem + 0x3ff000), dict(memory=smem - 0x1000,
                                                                                                 size=0x500000),
               dict(memory=0x81c70000), dict(memory=0x2e00000), dict(memory=0xc300000), dict(memory=0xf000000),
               # The pages of the metadata
               dict(pages=0), dict(page_bytes=0), dict(pages=dtb[0] + 0x1000), dict(page_bytes=0x5000), dict(mapped=0),
               dict(pages=code[0]), dict(pages=code[0] - PAGE, page_bytes=2*PAGE), dict(pages=dtb[1]),
               dict(pages=code[1] + ROOM[CODE] - PAGE), dict(pages=smem), dict(pages=2**64 - PAGE)]
        for good, options in ((True, fine), (False, bad)):
            for option in options:
                with self.subTest(option):
                    if not good and option.get("pages") == dtb[1]:
                        option = dict(option, memory=dtb[1] - 0x10000, size=0x10000 + 0x1000)
                    self.place(0, **option)
                    self.assertEqual(self.open(), int(good))
                    self.assertEqual((self.close(), self.told(), self.world.entries), (1, [], 1))
        # Right behind and in front of shared memory
        for memory in (smem + 0x400000, smem - 0x10000):
            self.place(0, memory=memory)
            self.assertEqual((self.open(), self.close()), (1, 1))
        # The same for the code
        for option in (dict(size=0x6000), dict(memory=dtb[1]), dict(pages=dtb[0]), dict(pages=dtb[1])):
            self.place(0)
            self.place(1, **option)
            self.assertEqual(self.open(), 0, option)

    def test_metadata_room(self):
        self.attach()
        table = parts(base=PLACES[DTB][1], count=1)
        for size, good in ((PAGE - 52 - 32*len(table), 1), (PAGE - 51 - 32*len(table), 0)):
            table[-1][4] = table[-1][5] = size
            self.file(0, 0, header(table) + bytes(size))
            self.assertEqual((self.open(), self.close()), (good, 1))

    def test_files(self):
        """Every file that is loaded has to be there in full size before anything starts."""
        self.attach()
        table = parts(base=PLACES[CODE][1], count=2)
        size, data = table[2][4], mdt(table)
        for content in (b"", bytes(size - 1), bytes(size + 1)):
            self.file(1, 3, content)
            self.assertEqual(self.open(), 0)
        self.file(1, 3, bytes(size))
        for count, good in ((2, 0), (3, 1), (0, 0)):
            self.place(1, count=count)
            self.assertEqual((self.open(), self.close()), (good, 1))
        self.place(1, count=5)
        for content in (b"", data[:-1], data[:52], b"\0" + data[1:]):
            self.file(1, 0, content)
            self.assertEqual(self.open(), 0)
        # A segment past the end of the memory
        for total, good in ((0x3b000, 1), (0x3b001, 0)):
            table[-2][5] = total + 0x1000
            self.file(1, 0, mdt(table))
            self.assertEqual((self.open(), self.close()), (good, 1))
        self.assertEqual((self.told(), self.world.entries), ([], 1))

    def test_users(self):
        self.attach()
        for users, good in (((), 1), (((0, 1, 2),), 0), (((1, 1, 0),), 0), (((1, 1, 0xfffffffe),), 0),
                            (((1, 1, 2), (2, 1, 2)), 0), (tuple((5, 0, port) for port in range(1, 9)), 1),
                            (tuple((5, 0, port) for port in range(1, 10)), 0)):
            self.users(*users)
            self.assertEqual((self.open(), self.close()), (good, 1), users)

    # Start

    def test_never_ready(self):
        """Three starts that take too long, then it stays off."""
        device = self.attach()
        self.firmware.plan = [(3, 0), (5, HANDOVER)]
        self.assertEqual(self.open(), 1)
        for turn, delay in enumerate((POLL, POLL, IDLE), 1):
            device.time = 0
            self.assertEqual((self.run_once(), device.time // 10), (delay, 500))
            self.assertEqual((self.told(), self.state()), (self.STARTED + self.STOPPED, (0, turn, turn, 0, b"")))
            self.check_off()
        self.assertEqual((self.run_once(), self.told(), self.close()), (IDLE, [], 1))
        # A new owner may try again.
        self.firmware.plan = [(3, 0), (4999, HANDOVER | READY)]
        self.assertEqual((self.open(), self.run_once(), self.state()), (1, 0, (1, 1, 0, 0, b"")))

    def test_votes_until_handover(self):
        self.attach()
        self.firmware.plan = [(2, 0), (3, READY), (20, HANDOVER)]
        self.assertEqual((self.open(), self.run_once(), self.run_once(), self.owner.state), (1, 0, POLL, "on"))
        for _ in range(20):
            self.device.tick()
        self.assertEqual((self.run_once(), self.owner.state), (POLL, "off"))

    def test_failed_start(self):
        """Every step fails once. Then the next start works."""
        faults = [(name, {(function, processor): 1}) for name, function in (("init", INIT), ("setup", SETUP),
                                                                           ("auth", AUTH)) for processor in (DTB, CODE)]
        for name, failing in faults + [("load", None), ("off", None), ("part", None), ("absent", None)]:
            with self.subTest(name, failing=failing):
                self.attach()
                self.assertEqual(self.open(), 1)
                self.world.failing = failing or {}
                self.owner.refuse_load = int(name == "load")
                self.owner.ons = [name] if name in ("off", "part") else []
                self.owner.present = name != "absent"
                self.assertEqual((self.run_once(), self.state()[:3]), (POLL, (0, 1, 1)))
                self.check_off()
                self.owner.present = True
                self.assertEqual((self.run_once(), self.run_once(), self.state()[:3]), (0, POLL, (1, 2, 1)))

    def test_no_shared_memory(self):
        device = self.attach()
        device.set(device.table, 0)
        self.assertEqual((self.open(), self.run_once(), self.told()), (1, POLL, []))
        device.set(device.table, 0x434f5424)
        self.assertEqual((self.run_once(), self.run_once(), self.state()[:3]), (0, POLL, (1, 2, 1)))

    def test_votes_that_stay(self):
        """A failed vote that stays in part is taken back before the next start and before the end."""
        self.attach()
        self.owner.ons, self.owner.offs = ["part"], ["part"]*3
        self.assertEqual((self.open(), self.run_once(), self.owner.state, self.world.steps[DTB]), (1, RETRY, "part", "off"))
        self.assertEqual((self.run_once(), self.close(), self.owner.state), (RETRY, 1, "off"))
        self.owner.ons, self.owner.offs = ["part"], ["part"]*2
        self.assertEqual((self.open(), self.run_once(), self.run_once(), self.run_once()), (1, RETRY, POLL, 0))

    def test_silent_mailbox(self):
        """The mailbox is opened again after a message that nobody has read."""
        device = self.attach()
        device.channel.broken = True
        self.assertEqual((self.open(), self.run_once(), self.told()), (1, POLL, []))
        device.channel.broken = False
        # The other side has started again as well.
        for register in (0x10, 0x14, 0x18, 0x28, 0x2c, 0x30):
            device.channel.r[register] = 0xffff0000
        self.assertEqual((self.run_once(), self.run_once()), (0, POLL))
        device.channel.broken = True
        self.assertEqual((self.close(), self.owner.state, self.world.steps[CODE]), (0, "off", "off"))
        device.channel.broken = False
        for register in (0x10, 0x14, 0x18, 0x28, 0x2c, 0x30):
            device.channel.r[register] = 0xffff0000
        self.assertEqual((self.close(), self.close()), (0, 1))
        self.check_off()

    # Crash and restart

    def crash(self, text=b""):
        if text:
            if not hasattr(self.firmware, "text"):
                self.firmware.text = self.device.allocate(ANY, 423, 200)
            self.device.data[self.firmware.text:self.firmware.text + 200] = text.ljust(200, b"\0")
        self.firmware.raise_bits(FATAL)

    def test_crash(self):
        """Old sessions end before anything is turned off, and nothing of them survives."""
        self.go()
        self.told()
        self.talker.say_to(0x4001, 21, b"last words")
        self.assertEqual(self.send(0, 1), SENT)
        self.crash(b"sensor process\0died")
        self.assertEqual((self.run_once(), self.told()), (POLL, [("connected", 0, 0), ("connected", 1, 0), *self.STOPPED]))
        self.assertEqual((self.state(), self.firmware.requests), ((0, 1, 1, 0, b"sensor process"), 0))
        self.check_off()
        self.assertEqual([self.send(user, session) for user, session in ((0, 1), (1, 2), (0, 0))], [NEVER]*3)
        self.assertEqual((self.run_once(), self.told()), (0, self.STARTED))
        # The services are not known before the firmware has announced them again.
        self.assertEqual((self.send(0, 1), self.send(0, 3)), (NEVER, NEVER))
        self.assertEqual((self.run_once(), self.told()), (POLL, [("connected", 0, 3), ("connected", 1, 4)]))
        # The ports are the same, but the sessions are not.
        self.assertEqual((self.send(0, 1), self.send(0, 3, b"again")), (NEVER, SENT))
        self.assertEqual(self.talker.heard(), [(0x4001, 21, b"again")])

    def test_moved_services(self):
        """After a restart a service has another port, or is missing."""
        self.go()
        self.crash()
        self.talker.services = (400, 9, 23), (1234, 1, 21)
        self.assertEqual([self.run_once() for _ in range(3)], [POLL, 0, POLL])
        self.assertEqual(self.users_told()[-3:], [("connected", 0, 0), ("connected", 1, 0), ("connected", 0, 3)])
        self.assertEqual((self.send(0, 3, b"here"), self.send(1, 2)), (SENT, NEVER))
        self.assertEqual(self.talker.heard(), [(0x4001, 23, b"here")])

    def test_crash_loop(self):
        self.go()
        for turn, delay in enumerate((POLL, POLL, IDLE), 1):
            self.crash()
            self.assertEqual((self.run_once(), self.state()[:3]), (delay, (0, turn, turn)))
            if delay != IDLE:
                self.assertEqual((self.run_once(), self.run_once()), (0, POLL))
        self.check_off()
        self.told()
        self.assertEqual((self.run_once(), self.told(), self.close()), (IDLE, [], 1))
        # A long run ends the row.
        for after, failures in ((STABLE - 1, 2), (STABLE, 1)):
            self.go()
            self.crash()
            self.assertEqual([self.run_once() for _ in range(2)], [POLL, 0])
            self.owner.clock += after
            self.crash()
            self.assertEqual((self.run_once(), self.state()[:3]), (POLL, (0, 2, failures)))

    def test_hang(self):
        """The watchdog ends a run without asking the firmware."""
        device = self.go()
        self.firmware.stop_delay, device.time = None, 0
        self.assertEqual((self.call("W"), self.run_once()), ([1], POLL))
        self.assertEqual((self.firmware.requests, device.time < 10, self.state()[:3]), (0, True, (0, 1, 1)))
        self.check_off()
        self.assertEqual((self.call("W"), self.run_once(), self.run_once(), self.state()[:3]), ([0], 0, POLL, (1, 2, 1)))

    def test_damaged_link(self):
        """A ring that makes no sense can only be repaired by a restart."""
        self.go()
        self.talker.cursor(3, 0x7ffffff8)
        self.assertEqual((self.run_once(), self.firmware.requests), (POLL, 1))
        self.check_off()
        self.told()
        self.assertEqual((self.run_once(), self.run_once(), self.users_told()),
                         (0, POLL, [("connected", 0, 3), ("connected", 1, 4)]))

    def test_deaf(self):
        device = self.go()
        self.firmware.stop_delay, device.time = None, 0
        self.assertEqual((self.close(), device.time), (1, 5001))
        self.check_off()

    # Release

    def test_memory_that_stays(self):
        """Until the secure world has given everything back nothing is free and nothing starts."""
        for processor in (CODE, DTB):
            self.go()
            self.crash()
            self.told()
            self.world.failing = {(SHUTDOWN, processor): 4}
            ends = [("connected", 0, 0), ("connected", 1, 0)]
            self.assertEqual((self.run_once(), self.owner.state), (RETRY, "on"))
            self.assertEqual(self.told()[:3], [*ends, "power"])
            self.assertEqual([self.run_once(), self.run_once(), self.close()], [RETRY, RETRY, 0])
            self.assertEqual((self.owner.state, self.state()[:3], self.open()), ("on", (0, 1, 1), 0))
            self.assertEqual({s for s in self.told() if not isinstance(s, tuple)}, set())
            # After close has begun nothing starts again.
            self.assertEqual((self.run_once(), self.run_once()), (IDLE, IDLE))
            self.check_off()
            self.assertEqual((self.close(), self.open()), (1, 1))

    def test_lost_call(self):
        """The secure world keeps a call and everything with it, for good."""
        self.go()
        self.world.turns = [[2, 4, 0x77]]
        self.assertEqual((self.close(), self.close(), self.run_once()), (0, 0, RETRY))
        self.assertEqual((self.owner.state, self.world.steps[CODE], self.open()), ("on", "runs", 0))

    def test_votes_taken_back_in_part(self):
        """A failed handover is tried again, and a stop has all votes again."""
        self.attach()
        self.owner.offs = ["part", "part"]
        self.assertEqual((self.open(), self.run_once(), self.owner.state), (1, 0, "part"))
        self.assertEqual((self.run_once(), self.owner.state), (POLL, "part"))
        self.assertEqual((self.run_once(), self.owner.state), (POLL, "off"))
        self.assertEqual(self.close(), 1)
        for ons, closes in (([], [1]), (["off"], [0, 1]), (["part"], [0, 1])):
            self.owner.offs, self.owner.ons = ["part"], []
            self.assertEqual((self.open(), self.run_once(), self.owner.state), (1, 0, "part"))
            self.told()
            self.owner.ons = list(ons)
            self.assertEqual([self.close() for _ in closes], closes)
            self.check_off()

    def test_votes_at_the_end(self):
        """The ADSP is off, but the last vote is not confirmed."""
        self.go()
        self.owner.offs = ["on", "part"]
        self.assertEqual((self.close(), self.world.steps[CODE], self.close(), self.close()), (0, "off", 0, 1))
        self.check_off()

    def test_everything_fails_once(self):
        """Each thing that the owner or the secure world does fails once, in two lives with a crash."""

        def life(at):
            self.attach()
            world, owner, channel = self.world, self.owner, self.device.channel
            count = [0]

            def fails():
                count[0] += 1
                return count[0] - 1 == at
            vote, finish, accept, read = owner.vote, world.finish, channel.accept, owner.read

            def voting(on):
                if owner.state != ("on" if on else "off") and fails():
                    (owner.ons if on else owner.offs).append("part")
                return vote(on)

            def finishing(function, kinds, *arguments):
                if function in (INIT, SETUP, AUTH, SHUTDOWN) and fails():
                    world.failing[function, arguments[0]] = 1
                return finish(function, kinds, *arguments)

            def accepting(text):
                channel.broken = fails()
                accept(text)

            def reading(offset):
                if offset == owner.LOAD and fails():
                    owner.refuse_load = 1
                return read(offset)
            owner.vote, world.finish, channel.accept, owner.read = voting, finishing, accepting, reading
            self.assertEqual(self.open(), 1)
            for end in ("crash", "close"):
                for _ in range(12):
                    if self.state()[0]:
                        break
                    self.assertIn(self.run_once(), (0, POLL, RETRY))
                self.assertEqual(self.run_once(), POLL)
                self.assertEqual(sorted(user for user, session in owner.sessions.items() if session), [0, 1])
                if end == "crash":
                    self.crash()
                    self.assertIn(self.run_once(), (POLL, RETRY))
            closes = [self.close()]
            while not closes[-1] and len(closes) < 4:
                closes.append(self.close())
            self.assertEqual(closes[-1], 1)
            self.check_off()
            return count[0]
        total = life(None)
        self.assertGreater(total, 30)
        for at in range(total):
            with self.subTest(at):
                life(at)

    # Services that come and go while the ADSP runs

    def test_service_restarts(self):
        """One program of the firmware has started again."""
        self.go()
        self.users_told()
        self.talker.announce(400, 1, 21, kind=NO_SERVICE)
        self.assertEqual((self.run_once(), self.users_told(), self.send(0, 1)), (POLL, [("connected", 0, 0)], NEVER))
        self.talker.say_to(0x4001, 21, b"late")
        self.talker.announce(400, 1, 21)
        self.talker.say_to(0x4001, 21, b"new")
        self.assertEqual((self.run_once(), self.users_told()), (POLL, [("connected", 0, 3), ("received", 0, 3, b"new")]))
        # Within one run as well
        self.talker.announce(400, 1, 21, kind=NO_SERVICE)
        self.talker.announce(400, 1, 21)
        self.assertEqual((self.run_once(), self.users_told()), (POLL, [("connected", 0, 0), ("connected", 0, 4)]))
        # Its port was closed without a word about the service.
        self.talker.send(old(NO_CLIENT, control(NO_CLIENT, FAR, 21)))
        self.assertEqual((self.run_once(), self.users_told()), (POLL, [("connected", 0, 0)]))

    def test_another_instance(self):
        """Without a wish any instance will do, also in place of one that is gone."""
        self.attach()
        self.talker.services = (400, 5, 30), (400, 6, 31), (1234, 1, 32)
        self.open(), self.run_once(), self.run_once()
        self.assertEqual(self.users_told(), [("connected", 0, 1)])
        self.talker.announce(400, 6, 31, kind=NO_SERVICE)
        self.assertEqual((self.run_once(), self.users_told()), (POLL, []))
        self.talker.announce(400, 6, 33)
        self.talker.announce(400, 5, 30, kind=NO_SERVICE)
        self.assertEqual((self.run_once(), self.users_told()), (POLL, [("connected", 0, 0), ("connected", 0, 2)]))
        self.assertEqual((self.send(0, 2), self.talker.heard()), (SENT, [(0x4001, 33, b"ask")]))

    def test_goodbye(self):
        """The firmware leaves without a crash and comes back."""
        self.go()
        self.users_told()
        self.talker.send(old(BYE, control(BYE)))
        self.assertEqual((self.run_once(), self.users_told(), self.send(0, 1)),
                         (POLL, [("connected", 0, 0), ("connected", 1, 0)], NEVER))
        self.talker.send(old(HELLO, control(HELLO)))
        self.assertEqual((self.run_once(), self.run_once(), self.users_told()),
                         (POLL, POLL, [("connected", 0, 3), ("connected", 1, 4)]))

    def test_much_to_read(self):
        """A flood does not keep the service from looking at the ADSP."""
        self.go()
        self.told()
        before = self.talker.read
        sent = [0]

        def flood():
            before()
            if self.talker.alive and sent[0] < 1000:
                sent[0] += 1
                self.talker.say_to(0x4001, 21, b"x")
        self.talker.read = flood
        self.talker.say_to(0x4001, 21, b"x")
        self.assertEqual(self.run_once(), POLL)
        self.assertLess(sent[0], 300)
        self.crash()
        self.assertEqual((self.run_once(), self.state()[:3]), (POLL, (0, 1, 1)))


if __name__ == "__main__":
    unittest.main()
