# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Give the simulated ADSP its settings with remote/SensorFiles.c and see which sensors it has then.

The program that reads the files is that of the tests of the pinned UniXNU-sm8975-common. It offers a
sensor only after it has read the file that describes it. All files are made up here."""
import json
import struct
import sys
import unittest

from sequence import SOC

sys.path.insert(0, str(SOC / "tests"))
import rpc
import test_adsp_service
import test_audio_service
import test_glink as glink
import test_sensor_service
from bridge import Violation
from remote import FATAL
from rpc import RpcService
from sensor import CHANGE, Sensor
from test_adsp_service import IDLE, POLL
from test_audio_service import FAST, Sound
from test_sensor_service import ACCELEROMETER, ADDRESSES, ALL, GYROSCOPE, LIGHT, PROXIMITY, REAR_LIGHT

SETTINGS, FOLDER = "/vendor/etc/sensors/sns_reg_config", "/odm/etc/sensors/config/"
LIST, TOUCH = FOLDER + "json.lst", "thp_sensor_v2.json"
# What the program changes, and its list of that
SAVED, PARSED, VERSION = "/mnt/vendor/persist/sensors/registry/", "parsed_file_list.csv", "sns_reg_version"
DATE, CONFIG, BIAS = 1230768000, ".chip.config", ".chip.fac_cal.bias"
STREAM = 5 << 56                 # number of the stream at the IOMMU
BASES, SIZES = (STREAM | 0x7000_0000, STREAM | 0x7100_0000), (0x1000, 0x4000)
READY, READ_ONLY = 4, 30
TYPES = "accel", "gyro", "ambient_light", "proximity", "ambient_light_back"
CHIPS = [f"chip_{kind}.json" for kind in TYPES]


def vendor(types=TYPES, **more):
    """Files as the vendor has them. Each chip has one with its type and a filler that needs several reads."""
    files = {SETTINGS: b"version=2\nlist=" + LIST.encode() + b"\n"}
    for kind in types:
        files[FOLDER + f"chip_{kind}.json"] = json.dumps({"chip": {"type": kind, "filler": "x"*9000}}).encode()
    files[FOLDER + TOUCH] = b'{"touch": {"type": "touch"}}'
    names = [name.rsplit("/", 1)[1] for name in files if name.startswith(FOLDER)]
    files[LIST] = "".join(name + "\n" for name in names).encode()
    return {**files, **more}


def phone(date=DATE, end="\n"):
    """Files as they are on a phone that has started before: what the program has made of each file of the vendor,
    the dates of these, and the lists"""
    made = {TOUCH + ".touch_platform.config": b"pin 158"}
    for kind in TYPES:
        made[f"chip_{kind}.json" + CONFIG] = json.dumps({"chip": {"type": kind}}).encode()
        made[f"chip_{kind}.json" + BIAS] = f"factory {kind}".encode()
    made["sns_reg_config"] = json.dumps({name: date for name in (TOUCH, *CHIPS)}).encode()
    files = {"registry/" + name: data for name, data in made.items()}
    return {**files, PARSED: "".join(name + end for name in made).encode(), VERSION: b"2",
            "corrupted_file_list.csv": (TOUCH + ".touch.config" + end).encode()}


class Ram:
    """The ADSP reaches the memory of the calls while it runs."""

    def __init__(self, test):
        self.test = test

    def place(self, address, size):
        for i, (base, room) in enumerate(zip(BASES, SIZES)):
            if base <= address and address + size <= base + room:
                return 3 + i, address - base
        raise Violation(f"{size} bytes at {address:#x}")

    def read(self, address, size):
        (value,) = self.test.call("M", *self.place(address, size), size)
        return value.to_bytes(size + 1, "big")[1:]

    def write(self, address, data):
        if data:
            self.test.call("N", *self.place(address, len(data)), len(data), int.from_bytes(b"\1" + data, "big"))


class Reader(RpcService):
    """The program for sensors. It shares the rings with the other channels."""
    number = 42

    def __init__(self, talker, ram):
        self.talker = talker
        super().__init__(talker.device, talker.size, ram, self.life)

    def put(self, data):
        self.talker.put(data)

    def connect(self):
        number = next(n for n, other in self.talker.others().items() if other is self)
        self.name(self.number, "fastrpcglink-apps-dsp")
        self.say(glink.OPEN_SEEN, number)
        self.lend(64, 64)

    def life(self):
        """The steps in docs/sensor-hardware.md, and what they lead to: {name: what describes the chip}"""
        self.parsed, self.bias, self.direct = [], {}, 0
        part, error = yield from rpc.find()
        result, number = yield from rpc.fopen_in(part, SAVED + "registry/DIR", "w")
        if error or result not in (0, READ_ONLY):
            raise Violation(f"{error}, {result} for a file to write")
        if result:
            return (yield from rpc.sensors(SETTINGS, FOLDER, 0x1000))   # without a registry
        yield from rpc.fwrite(part, number, b"DIR")
        yield from rpc.simple(part, rpc.FCLOSE, number)
        version = (yield from rpc.load(part, SETTINGS)).split(b"\n")[0].split(b"=")[1]
        made, again, changed, found = {}, set(), {}, {}
        for name in ((yield from rpc.load(part, SAVED + PARSED)) or b"").decode().split():
            data = yield from rpc.load(part, SAVED + "registry/" + name)
            if data:
                made[name] = data
            else:
                yield from rpc.fremove(part, SAVED + "registry/" + name)
                again.add(name.split(".json.")[0] + ".json")
        dates = json.loads(made.get("sns_reg_config", b"{}"))
        for name in (yield from rpc.load(part, LIST)).decode().split():
            result, parts = yield rpc.Request(part, rpc.STAT, [rpc.words(len(FOLDER + name) + 1),
                                                               rpc.text(FOLDER + name)], [96])
            if result:
                continue
            (date,) = struct.unpack_from("<q", parts[0], 64)
            if date != dates.get(name) or name in again:
                self.parsed.append(name)
                data = json.loads((yield from rpc.load(part, FOLDER + name)))
                changed[name + CONFIG] = json.dumps({"chip": {"type": data["chip"]["type"]}}).encode()
                changed[name + BIAS] = b"default"
                dates[name] = date
        if changed:
            changed["sns_reg_config"] = json.dumps(dates).encode()
            made.update(changed)
            for name, data in changed.items():
                yield from self.save(part, "registry/" + name, data)
            yield from self.save(part, PARSED, "".join(name + "\n" for name in made).encode())
        if (yield from rpc.load(part, SAVED + VERSION)) != version:
            yield from self.write(part, VERSION, version)
        for name, data in made.items():
            if name.endswith(CONFIG):
                found[name[:-len(CONFIG)]] = data
            elif name.endswith(BIAS):
                self.bias[name[:-len(BIAS)]] = data.decode()
        return found

    def save(self, part, name, data):
        """If another file with a new name does not work, it writes into the old one."""
        if (yield from rpc.save(part, SAVED, name, data)):
            self.direct += 1
            yield from self.write(part, name, data)

    @staticmethod
    def write(part, name, data):
        result, number = yield from rpc.fopen_in(part, SAVED + name, "w")
        for at in range(0, len(data), 0x1000):
            result = result or (yield from rpc.fwrite(part, number, data[at:at + 0x1000]))[0]
        if result or (yield from rpc.simple(part, rpc.FCLOSE, number)):
            raise Violation(f"{name} was not saved")


class SensorFilesTest(test_sensor_service.SensorServiceTest):
    def attach(self, files=None, memory=BASES, saved=None, room=(32, 200), **options):
        device = super().attach(**options)
        self.assertEqual(self.call("n", 0), [0])
        self.files = vendor() if files is None else files
        for name, data in self.files.items():
            self.call("n", len(name), *name.encode(), len(data), *data)
        for i, (address, size) in enumerate(zip(memory, SIZES)):
            self.assertEqual(self.call("w", i, address >> 32, address & 0xffffffff, size), [1])
        room = (0, 0) if saved is None else room
        self.assertEqual(self.call("F", *room), [room[0]])
        self.room = room[0]
        if saved:
            self.assertEqual(self.copy(saved), 1)
        self.chosen = self.call("m")[0]
        self.reader = self.talker.files = Reader(self.talker, Ram(self)) if self.chosen else None
        device.controller.sent[glink.SIGNAL] = self.talker.signal
        return device

    def fresh(self):
        """No sensor is known before the files were read."""
        super().fresh()
        self.hub.sensors.clear()
        self.told_of = False

    def offer(self):
        """The program has read its files and offers what they describe."""
        kinds = [next(iter(json.loads(data).values()))["type"] for data in self.reader.returned_to.values()]
        for i, kind in enumerate(TYPES):
            if kind in kinds:
                self.hub.sensors.append(self.sensors[i])
                if kind in self.hub.lookups:
                    self.say(self.hub.found(kind))
        self.told_of = True

    def go_on(self, count=400):
        """Both sides work until the files were read, and then some more. Returns how often we were asked to
        come back soon."""
        soon = quiet = 0
        for _ in range(count):
            ms = self.run_once()
            self.assertIn(ms, (POLL, FAST))
            soon, quiet = soon + (ms == FAST), quiet + 1 if ms == POLL else 0
            if self.reader and self.reader.work():
                quiet = 0
            if self.reader and self.reader.done and not self.told_of:
                self.offer()
                quiet = 0
            if quiet == 12:
                return soon
        self.fail("this does not come to an end")

    def look(self):
        """What the service says of the files"""
        step, error, opened, missing, refused, strays, *last = self.call("j")
        return dict(step=step, error=error, opened=opened, missing=missing, refused=refused, strays=strays,
                    last=bytes(last).decode())

    def content(self):
        """What the ADSP can read: {name: data}"""
        out = {}
        for i in range(self.chosen):
            name, _, data = bytes(self.call("i", i)).partition(b"\0")
            out[name.decode()] = data
        return out

    def copy(self, files):
        """Fill the folder with files of the phone."""
        values = []
        for name, data in files.items():
            path = (name if name.startswith("/") else SAVED + name).encode()
            values += len(path), *path, len(data), *data
        return self.call("c", len(files), *values)[0]

    def saved(self):
        """What is in the folder that the ADSP can change"""
        out = {}
        for i in range(self.room):
            name, _, data = bytes(self.call("d", i)).partition(b"\0")
            if name:
                out[name.decode()] = data
        return out

    def begin(self, **options):
        device = self.attach(**options)
        for sensor in ALL:
            self.set(sensor)
        self.assertEqual((self.open(), self.run_once()), (1, 0))
        return device

    # Which files

    def test_files_of_the_vendor(self):
        """Everything is the same except for the touch controller, which is gone from the list too."""
        self.attach()
        found = self.content()
        self.assertEqual(found.pop(LIST).decode().split(), CHIPS)
        rest = dict(self.files)
        for name in LIST, FOLDER + TOUCH:
            del rest[name]
        self.assertEqual(found, rest)

    def test_list_of_files(self):
        """The line goes wherever it is, and nothing but it."""
        touch = TOUCH.encode()
        for before, after in ((b"", b""), (touch, b""), (touch + b"\n", b""), (b"a\n" + touch + b"\nb", b"a\nb"),
                              (b"a\r\n" + touch + b"\r\nb\r\n", b"a\r\nb\r\n"), (b"a\n" + touch, b"a\n"),
                              (b"a\n" + FOLDER.encode() + touch + b" \n\nb\n", b"a\n\nb\n"), (touch[1:], touch[1:]),
                              (b"x" + touch + b"\n" + touch + b"x\n", b"x" + touch + b"\n" + touch + b"x\n"),
                              (touch + b"\n" + b"y"*4096, b"y"*4096), (touch + b"\n" + b"y"*4097, None),
                              (b"y\n"*2048 + touch, b"y\n"*2048), (b"y\n"*2049, None)):
            with self.subTest(before[:40]):
                self.attach(vendor((), **{LIST: before}))
                self.assertEqual(self.content().get(LIST), after)

    def test_incomplete_files(self):
        for missing in SETTINGS, LIST:
            files = vendor()
            del files[missing]
            self.attach(files)
            self.assertEqual(self.chosen, 0)
        most = {f"/odm/{i}": b"" for i in range(62)}
        self.attach(vendor((), **most))                    # with the one that goes
        self.assertEqual(self.chosen, 64)
        self.attach(vendor((), **most, more=b""))
        self.assertEqual(self.chosen, 0)

    # What the ADSP does with them

    def test_sensors_of_the_files(self):
        """No sensor is there until its file was read, and the service looks more often meanwhile."""
        self.begin()
        self.run_once()
        self.assertEqual(self.news(), ([], []))
        self.assertGreater(self.go_on(), 30)
        self.assertEqual(sorted(self.reader.returned_to), sorted(CHIPS))
        self.assertEqual(self.news()[0], [(i, 1) for i in ALL])
        self.assertEqual(self.look(), dict(step=READY, error=0, opened=7, missing=0, refused=1, strays=0, last=""))
        self.measure(ACCELEROMETER, (2000, (0, 0, 9.8)))
        self.rounds(3)
        self.assertEqual(self.news()[1], [(ACCELEROMETER, 1, [2000])])

    def restart(self):
        """The ADSP crashes and everything begins again."""
        self.firmware.raise_bits(FATAL)
        self.fresh()
        self.assertEqual((self.run_once(), self.run_once()), (POLL, 0))
        self.news()
        self.go_on()

    def test_calibration(self):
        """The ADSP gets the calibration of the phone and parses nothing again. Nothing leads to the touch screen."""
        files = phone()
        self.begin(saved=files)
        want = {name: data for name, data in files.items() if TOUCH not in name}
        for name in PARSED, "corrupted_file_list.csv":
            want[name] = b"".join(line for line in files[name].splitlines(True) if TOUCH.encode() not in line)
        self.assertEqual((self.saved(), want["corrupted_file_list.csv"]), (want, b""))
        self.go_on()
        want["registry/DIR"] = b"DIR"
        for start in range(2):
            self.assertEqual(self.reader.parsed, [])
            self.assertEqual(self.reader.bias, {f"chip_{kind}.json": f"factory {kind}" for kind in TYPES})
            self.assertEqual(len(self.hub.sensors), len(TYPES))
            self.assertEqual((self.look()["refused"], self.look()["missing"], self.look()["error"]), (0, 0, 0))
            self.assertEqual(self.saved(), want)
            if not start:
                self.restart()
        self.assertEqual(self.close(), 1)
        self.assertEqual(self.saved(), want)

    def test_another_date(self):
        """Why the files need their date: with another one the ADSP puts its defaults over the calibration."""
        self.begin(saved=phone(DATE + 1))
        self.go_on()
        self.assertEqual((self.reader.parsed, set(self.reader.bias.values())), (CHIPS, {"default"}))

    def test_without_calibration(self):
        """In an empty folder the ADSP makes everything new, and only once."""
        self.begin(saved={})
        self.go_on()
        self.assertEqual(self.news()[0], [(i, 1) for i in ALL])
        self.assertEqual((self.reader.parsed, set(self.reader.bias.values())), (CHIPS, {"default"}))
        made = self.saved()
        self.restart()
        self.assertEqual((self.news()[0], self.reader.parsed, self.saved()), ([(i, 1) for i in ALL], [], made))

    def test_crash_while_saving(self):
        """A file is either the old one or the new one, wherever the ADSP stops."""
        self.begin(saved={})
        self.go_on()
        whole = self.saved()
        for steps in range(50, 150, 11):
            with self.subTest(steps):
                self.begin(saved={})
                for _ in range(steps):
                    self.run_once()
                    self.reader.work()
                for name, data in self.saved().items():
                    if name not in ("registry/DIR", VERSION, "fstempfile"):
                        self.assertEqual(data, whole[name])
                self.restart()
                left = self.saved()
                left.pop("fstempfile", None)
                self.assertEqual(left, whole)
                self.assertEqual(self.close(), 1)

    def test_little_room(self):
        """Without room for another file the ADSP writes into the old one, which a crash could leave empty."""
        files = phone(DATE + 1)
        kept = [name for name in files if TOUCH not in name]
        self.begin(saved=files)
        self.go_on()
        self.assertEqual(self.reader.direct, 0)
        want = self.saved()
        blocks = sum(-(-len(data) // 508) for name, data in want.items())
        self.begin(saved=files, room=(len(kept) + 1, blocks))
        self.go_on()
        self.assertEqual(self.reader.direct, 2 * len(CHIPS) + 2)
        self.assertEqual({**self.saved(), "fstempfile": b""}, {**want, "fstempfile": b""})

    def test_real_size(self):
        """As many bytes and files as on the phone fit into the room that SensorFiles.h names."""
        self.attach(saved={}, room=(512, 1024))
        names = [f"chip_{i:03}.json.".ljust(100, "g") for i in range(340)]
        files = {"registry/" + name: bytes([i & 255 or 1]) * (19000 if not i else 360) for i, name in enumerate(names)}
        files[PARSED] = "".join(name + "\n" for name in names).encode()
        self.assertEqual((self.copy(files), self.saved()), (1, files))

    def test_what_is_copied(self):
        """All that the list names has to be there, or there is no copy at all."""
        good = phone()
        bias = f"registry/{CHIPS[0]}{BIAS}"
        self.attach(saved=good)
        self.assertEqual(self.copy({VERSION: b"2"}), 0)     # it is there already
        for files in ({name: data for name, data in good.items() if name != bias}, {**good, bias: b""},
                      {name: data for name, data in good.items() if name != PARSED}, {},
                      {**good, "/mnt/vendor/persist/sensors/other": b"1"}, {**good, "../other": b"1"},
                      {**good, "registry/" + "n"*119: b"1"}, {**good, PARSED: good[PARSED] + b"n"*119},
                      {**good, "large": bytes(200*508)}, {**good, **{f"{i}": b"" for i in range(20)}}):
            self.attach(saved={})
            self.assertEqual((self.copy(files), self.saved()), (0, {}))
        for files in (phone(end="\r\n"), {**good, PARSED: good[PARSED].rstrip()}, {**good, "registry/more": b"1"},
                      {name: data for name, data in good.items() if TOUCH not in name}):
            self.attach(saved=files)
            self.assertNotIn(TOUCH, "".join(self.saved()) + self.saved()[PARSED].decode())
            self.assertEqual(len(self.saved()), len([name for name in files if TOUCH not in name]))

    def test_fewer_files(self):
        """A chip without a file is not there. A name that only the list has does no harm."""
        files = vendor(("accel", "ambient_light"))
        files[LIST] += b"not_there.json\n"
        self.begin(files=files)
        self.go_on()
        self.assertEqual(self.news()[0], [(ACCELEROMETER, 1), (LIGHT, 1)])
        found = self.look()
        self.assertEqual((found["opened"], found["missing"], found["last"]), (4, 1, FOLDER + "not_there.json"))

    def test_without_files(self):
        """Nobody takes the channel. The ADSP runs, but it has no sensors."""
        self.begin(files={})
        self.talker.name(42, "fastrpcglink-apps-dsp")
        self.assertEqual(self.go_on(), 0)
        self.assertEqual((self.news(), self.state()[:3]), (([], []), (1, 1, 0)))
        self.assertEqual(sorted(self.hub.lookups), sorted(TYPES))

    def test_crash_while_reading(self):
        """After a crash at any place everything is read again from the beginning."""
        for steps in 1, 2, 5, 9, 20, 30:
            with self.subTest(steps):
                self.begin()
                for _ in range(steps):
                    self.run_once()
                    self.reader.work()
                self.assertFalse(self.reader.done)
                self.firmware.raise_bits(FATAL)
                self.fresh()
                self.assertEqual((self.run_once(), self.run_once()), (POLL, 0))
                self.go_on()
                self.assertEqual((self.news()[0], self.look()["opened"]), ([(i, 1) for i in ALL], 7))
                # And once more when all of it was done
                self.firmware.raise_bits(FATAL)
                self.fresh()
                self.assertEqual((self.run_once(), self.news()[0], self.run_once()), (POLL, [(i, 0) for i in ALL], 0))
                self.go_on()
                self.assertEqual((self.news()[0], self.state()[1]), ([(i, 1) for i in ALL], 3))
                self.assertEqual(self.close(), 1)
                self.check_off()

    def test_refused_step(self):
        """The program is not ready at first. We ask again a second later."""
        self.begin()
        self.reader.refuse[rpc.REGISTRY, 0] = [0x2c]
        self.go_on()
        self.assertEqual((self.look()["error"], self.reader.done), (0x2c, False))
        self.owner.clock += 1000
        self.go_on()
        self.assertEqual(self.news()[0], [(i, 1) for i in ALL])

    def test_useless_memory(self):
        """Without pages for the calls nothing is turned on."""
        for memory in ((BASES[0] + 8, BASES[1]), (BASES[0], BASES[0]), (0, BASES[1])):
            self.attach(memory=memory)
            self.assertEqual([self.open(), self.run_once(), self.run_once(), self.run_once()], [1, POLL, POLL, IDLE])
            self.assertEqual((self.told(), self.state()[:3]), ([], (0, 3, 3)))
            self.assertEqual(self.close(), 1)

    def test_files_beside_sound(self):
        """Sound plays on a channel of its own while the files are read."""
        self.attach()
        self.sound = self.talker.sound = Sound(self.talker, test_audio_service.Ram(self))
        self.talker.device.controller.sent[glink.SIGNAL] = self.talker.signal
        for route in range(3):
            address = test_audio_service.BASE + route*test_audio_service.STEP
            self.assertEqual(self.call("e", route, test_audio_service.SLOTS, 3, 48000, 32, 4, address >> 32,
                                       address & 0xffffffff, 0x4000), [1])
        self.assertEqual((self.open(), self.run_once()), (1, 0))
        while not self.call("r")[0]:
            self.run_once()
        self.assertEqual(self.call("p", 0, 48000, 480, 4, 480, 0, 0), [1])
        for _ in range(100):
            self.sound.advance(2)
            self.owner.clock += 2
            self.assertEqual(self.run_once(), FAST)
            self.reader.work()
        self.assertEqual(sorted(self.reader.returned_to), sorted(CHIPS))
        heard = test_audio_service.AudioServiceTest.heard(self)
        self.assertGreater(len(heard), 48*150)
        self.assertEqual(heard, test_audio_service.wave(len(heard)))


# Only the tests of this file
for name in dir(test_sensor_service.SensorServiceTest):
    if name.startswith("test_"):
        setattr(SensorFilesTest, name, None)

if __name__ == "__main__":
    unittest.main()
