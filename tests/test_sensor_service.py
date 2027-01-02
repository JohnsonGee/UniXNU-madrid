# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Read sensors with remote/SensorService.c through the simulated ADSP of tests/test_adsp_service.py.

Its service for sensors is that of the tests of the pinned UniXNU-sm8975-common. The reports are read
with a small HID parser of this file, so the descriptor and the values are checked against each other."""
import math
import struct
import sys
import unittest

from sequence import SOC

sys.path.insert(0, str(SOC / "tests"))
import sensor as hub
import test_adsp_service
from remote import FATAL
from sensor import CHANGE, FINDER, Hub, Sensor
from test_adsp_service import AUDIO, POLL, SENSORS

ACCELEROMETER, GYROSCOPE, LIGHT, PROXIMITY, REAR_LIGHT = ALL = range(5)
EVERY, QUEUE, FEW = 0x1f, 128, 0xffffffff
OURS, SERVICE = SENSORS[2], 21       # ports
ADDRESSES = (1, 2), (3, 4), (5, 6), (7, 8), (9, 10)
# Usage of each sensor and of its values, the unit of a report in the unit of the ADSP
USAGES = {ACCELEROMETER: (0x73, [0x453, 0x454, 0x455]), GYROSCOPE: (0x76, [0x457, 0x458, 0x459]),
          LIGHT: (0x41, [0x4d1]), PROXIMITY: (0x12, [0x4b1]), REAR_LIGHT: (0x41, [0x4d1])}
UNITS = {ACCELEROMETER: -9.80665, GYROSCOPE: math.pi/180, LIGHT: 1, PROXIMITY: 1, REAR_LIGHT: 1}


def signed(data):
    return int.from_bytes(data, "little", signed=True)


def describe(data):
    """{report ID: (usage of the collection, [(usage, bit, size, low, high, exponent)])} of a HID descriptor"""
    at, depth, found, state, usages = 0, 0, {}, {}, []
    while at < len(data):
        key, size = data[at] & 0xfc, (0, 1, 2, 4)[data[at] & 3]
        value, at = data[at + 1:at + 1 + size], at + 1 + size
        number = int.from_bytes(value, "little")
        if key == 0x08:
            usages.append(state["page"] << 16 | number)
        elif key == 0xa0:
            if (number, len(usages), depth) != (1, 1, 0):
                raise ValueError("one application with one usage on the top level")
            depth, top, usages = 1, usages[0], []
        elif key == 0xc0:
            depth -= 1
        elif key == 0x80:
            usage, fields, *_ = found[state["id"]]
            for i in range(state["count"]):
                if not number & 1:
                    fields.append((usages[i], state["bit"], state["size"], state["low"], state["high"], state["exponent"]))
                state["bit"] += state["size"]
            usages = []
        else:
            name = {0x04: "page", 0x14: "low", 0x24: "high", 0x54: "exponent", 0x74: "size", 0x84: "id", 0x94: "count"}[key]
            state[name] = signed(value) if name in ("low", "high") else number
            if name == "exponent":
                state[name] = number - 16 if number > 7 else number
            if name == "id":
                if number in found or not number:
                    raise ValueError("a report ID of its own")
                found[number], state["bit"] = (top, []), 0
    if depth or at != len(data):
        raise ValueError("the descriptor has no end")
    return found


def decode(found, report):
    """{usage: value} in the units of HID"""
    usage, fields = found[report[0]]
    bits = int.from_bytes(report[1:], "little")
    out = {}
    for name, bit, size, low, high, exponent in fields:
        value = bits >> bit & (1 << size) - 1
        if low < 0 and value >> size - 1:
            value -= 1 << size
        if not low <= value <= high:
            raise ValueError("value out of its range")
        out[name] = value*10**exponent
    return usage, out


class SensorServiceTest(test_adsp_service.AdspServiceTest):
    def attach(self, missing=(), **options):
        device = super().attach(**options)
        self.assertEqual(self.call("h", 0, OURS), [1])
        self.missing = missing
        self.fresh()
        return device

    def fresh(self):
        """The ADSP knows nothing after a start."""
        kinds = ("accel", {}), ("gyro", {}), ("ambient_light", dict(stream=CHANGE, rates=())), \
            ("proximity", dict(stream=CHANGE, rates=())), ("ambient_light_back", dict(stream=CHANGE, rates=()))
        self.sensors = [Sensor(kind, pair, **more) for (kind, more), pair in zip(kinds, ADDRESSES)]
        # The rear light sensor is no default one, and a second chip offers the same type.
        second = Sensor("ambient_light_back", (11, 12), CHANGE, rates=(), name="second")
        self.hub = Hub(*(s for i, s in enumerate(self.sensors) if i not in self.missing), second)
        self.hub.no_default = "ambient_light_back",
        self.talker.hubs[SERVICE] = self.hub

    def rounds(self, count=12):
        for _ in range(count):
            self.assertEqual(self.run_once(), POLL)

    def set(self, sensor, rate=100000):
        self.assertEqual(self.call("t", sensor, rate), [1])

    def start_all(self, *wanted, **options):
        """Turn the sensors on before the ADSP runs."""
        device = self.attach(**options)
        for sensor in wanted:
            self.set(sensor)
        self.assertEqual((self.open(), self.run_once()), (1, 0))
        self.rounds()
        return device

    def say(self, *messages):
        for message in messages:
            self.talker.say_to(OURS, SERVICE, message)

    def measure(self, sensor, *rows):
        self.say(self.hub.samples(self.sensors[sensor], *rows))

    def news(self):
        """Who came or went, and the offers as (sensor, taken, ticks)"""
        story = [s for s in self.told() if isinstance(s, tuple)]
        return sorted(s[1:] for s in story if s[0] == "present"), \
            [(s[1], s[2], [ticks for ticks, _ in s[3]]) for s in story if s[0] == "taken"]

    def lost(self):
        return self.call("l")[0]

    def descriptor(self, mask=EVERY, room=None):
        (length,) = self.call("D", mask, 0)
        found, *data = self.call("D", mask, length if room is None else room)
        self.assertEqual((found, len(data)), (length, length))
        return bytes(data)

    def convert(self, sensor, values, count=None, quality=3, ticks=1 << 40 | 7):
        """values in the unit of the ADSP. Returns the report, or None."""
        words = [round(v*1e6) if isinstance(v, float) else v*10**6 for v in values]
        words += [0]*(4 - len(words))
        split = [w for value in (ticks,) for w in (value >> 32, value & FEW)]
        rest = [w for value in words for w in (value >> 32 & FEW, value & FEW)]
        good, high, low, *data = self.call("v", sensor, *split, len(values) if count is None else count, quality, *rest)
        if not good:
            self.assertEqual(data, [])
            return None
        self.assertEqual(high << 32 | low, ticks)
        return bytes(data)

    # Reports

    def test_sensor_descriptor(self):
        """Every set of sensors is one device with a collection and a report of its own for each."""
        self.attach()
        for mask in range(32):
            found = describe(self.descriptor(mask))
            self.assertEqual({key - 1: (usage & 0xffff, [name & 0xffff for name, *_ in fields])
                              for key, (usage, fields) in found.items()},
                             {i: USAGES[i] for i in ALL if mask >> i & 1})
            for usage, fields in found.values():
                self.assertEqual({name >> 16 for name in (usage, *(f[0] for f in fields))}, {0x20})
                # Products of two ranges fit in 63 bits.
                self.assertTrue(all((high - low)**2 < 1 << 63 for _, _, _, low, high, _ in fields))
        length = len(self.descriptor())
        self.assertEqual(self.call("D", EVERY, length - 1), [0])
        self.assertEqual(self.descriptor(room=length + 9), self.descriptor())
        for mask in (32, 63, FEW):
            self.assertEqual((self.call("D", mask, 0), self.call("D", mask, 500)), ([0], [0]))

    def test_sensor_values(self):
        """A report read with the descriptor gives the sample again, in the unit and with the sign of HID."""
        self.attach()
        found = describe(self.descriptor())
        for sensor, values in ((ACCELEROMETER, (0.0, 0.1, 9.80665)), (ACCELEROMETER, (-78.5, 1e-4, 156.0)),
                               (GYROSCOPE, (0.0, 1e-3, -34.9)), (GYROSCOPE, (math.pi, -math.pi/2, 1.0)),
                               (LIGHT, (0.0,)), (LIGHT, (0.25,)), (LIGHT, (120000.0, 77.0)), (REAR_LIGHT, (12.5,)),
                               (PROXIMITY, (1, 300)), (PROXIMITY, (0, 300))):
            report = self.convert(sensor, values)
            usage, out = decode(found, report)
            self.assertEqual((report[0], usage), (sensor + 1, 0x200000 | USAGES[sensor][0]))
            # A device for this sensor alone has the same report.
            self.assertEqual(decode(describe(self.descriptor(1 << sensor)), report), (usage, out))
            for name, value in zip(USAGES[sensor][1], values):
                self.assertAlmostEqual(out[0x200000 | name]*UNITS[sensor], value, delta=max(2e-6, abs(value)*1e-6))
        # A phone on its back: 9.8 m/s^2 upwards for Android and -1 G for HID
        self.assertEqual(self.convert(ACCELEROMETER, (0, 0, 9.80665)), struct.pack("<B3i", 1, 0, 0, -1000000))
        self.assertEqual(self.convert(GYROSCOPE, (0, 0, 1)), struct.pack("<B3i", 2, 0, 0, 5729578))

    def test_sensor_limits(self):
        self.attach()
        most = 10**9
        for raw in 1 << 62, (1 << 63) - 1, 10**13:
            for sign in 1, -1:
                # The kit counts in millionths, so this is the largest number that it can give.
                words = [w for _ in range(4) for w in ((sign*raw) >> 32 & FEW, sign*raw & FEW)]
                for sensor, high, low in ((ACCELEROMETER, -most, most), (GYROSCOPE, most, -most)):
                    report = self.call("v", sensor, 0, 1, 3, 3, *words)
                    self.assertEqual(bytes(report[3:]), struct.pack("<B3i", sensor + 1, *[high if sign > 0 else low]*3))
                for sensor in LIGHT, REAR_LIGHT:
                    report = self.call("v", sensor, 0, 1, 1, 3, *words)
                    self.assertEqual(bytes(report[3:]), struct.pack("<Bi", sensor + 1, most if sign > 0 else 0))
        # Not valid, or with too few values
        for sensor in ALL:
            count, least = 3 if sensor < LIGHT else 1, 3 if sensor == PROXIMITY else 1
            self.assertIsNotNone(self.convert(sensor, (1, 1, 1), count, quality=least))
            self.assertIsNone(self.convert(sensor, (1, 1, 1), count, quality=least - 1))
            self.assertIsNone(self.convert(sensor, (1, 1, 1), count - 1))
        self.assertIsNone(self.convert(5, (1, 1, 1)))

    # Service

    def test_sensors(self):
        """Sensors that were turned on before the ADSP ran appear and measure."""
        self.start_all(*ALL)
        self.assertEqual(self.news(), ([(i, 1) for i in ALL], []))
        self.assertEqual([s.rate for s in self.sensors], [100.0, 100.0, 0.0, 0.0, 0.0])
        self.measure(ACCELEROMETER, (2000, (0, 0, 9.80665)), (2100, (0, 0, 9.80665)))
        self.measure(GYROSCOPE, (2050, (1, 2, 3)))
        self.measure(LIGHT, (2060, (55,)))
        self.say(hub.report(ADDRESSES[PROXIMITY], hub.event(hub.NEAR, 2070, Hub.near(1, 9))))
        self.measure(REAR_LIGHT, (2080, (7,)))
        self.assertEqual(self.run_once(), POLL)
        taken = [s for s in self.told() if s[0] == "taken"]
        found = describe(self.descriptor())
        self.assertEqual([(s[1], s[2], [ticks for ticks, _ in s[3]]) for s in taken],
                         [(0, 1, [2000, 2100]), (1, 1, [2050]), (2, 1, [2060]), (3, 1, [2070]), (4, 1, [2080])])
        self.assertEqual(decode(found, taken[0][3][0][1])[1][0x200455], -1)
        self.assertAlmostEqual(decode(found, taken[2][3][0][1])[1][0x2004d1], 55)
        self.assertEqual(decode(found, taken[3][3][0][1])[1][0x2004b1], 1)
        self.assertAlmostEqual(decode(found, taken[4][3][0][1])[1][0x2004d1], 7)
        # Nothing comes twice, and the service has nothing more to say.
        asked = len(self.hub.log)
        self.rounds(3)
        self.assertEqual((self.told(), len(self.hub.log), self.lost()), ([], asked, 0))

    def test_sensors_beside_others(self):
        """The other users of the ADSP still get their messages."""
        self.start_all(ACCELEROMETER)
        self.assertEqual(self.send(1, self.owner.sessions[1], b"audio?"), test_adsp_service.SENT)
        self.assertEqual(self.talker.heard()[-1], (AUDIO[2], 23, b"audio?"))
        self.talker.say_to(AUDIO[2], 23, b"loud")
        self.told()
        self.rounds(1)
        self.assertEqual(self.told(), [("received", 1, self.owner.sessions[1], b"loud")])

    def test_same_identifier(self):
        """The identifier of another sensor is refused. The others do not suffer."""
        self.attach()
        self.sensors[ACCELEROMETER].pair = ADDRESSES[LIGHT]
        self.hub.sensors.reverse()                         # this one answers for both
        for sensor in ALL:
            self.set(sensor)
        self.assertEqual((self.open(), self.run_once()), (1, 0))
        self.rounds()
        self.assertEqual(self.news()[0], [(i, 1) for i in ALL if i != ACCELEROMETER])
        # The second chip at the back is now the first one of its type.
        self.assertEqual([s.rate for s in self.sensors[:4] + self.hub.sensors[:1]], [None, 100.0, 0.0, 0.0, 0.0])
        self.measure(LIGHT, (2000, (1,)))
        self.rounds(1)
        self.assertEqual(self.news(), ([], [(LIGHT, 1, [2000])]))

    def test_short_queue(self):
        """What the owner does not take comes again as a whole, with the later reports behind it."""
        self.start_all(ACCELEROMETER, GYROSCOPE)
        self.news()
        self.call("y", 1 << ACCELEROMETER)
        self.measure(ACCELEROMETER, *((2000 + i, (i, 0, 0)) for i in range(3)))
        self.measure(GYROSCOPE, (2000, (1, 2, 3)))
        self.rounds(1)
        first = [2000, 2001, 2002]
        offers = self.news()[1]
        self.assertEqual(set(map(repr, offers)), set(map(repr, [(0, 0, first), (1, 1, [2000])])))
        self.rounds(2)
        self.assertEqual(self.news()[1], [(0, 0, first)]*2)
        self.measure(ACCELEROMETER, (2003, (3, 0, 0)))
        self.call("y", 0)
        self.rounds(3)
        self.assertEqual((self.news()[1], self.lost()), ([(0, 1, first + [2003])], 0))

    def test_full_queue(self):
        """When there is no room, only whole messages go: all that wait, and never a part of the new one."""
        self.start_all(LIGHT)
        self.news()
        self.call("y", 1 << LIGHT)
        ticks = 2000
        for count in (QUEUE - 2, 2):
            self.measure(LIGHT, *((ticks + i, (1,)) for i in range(count)))
            ticks += count
            self.rounds(1)
        self.assertEqual(self.news()[1][-1], (2, 0, list(range(2000, 2000 + QUEUE))))
        self.assertEqual(self.lost(), 0)
        self.measure(LIGHT, *((ticks + i, (1,)) for i in range(3)))
        self.rounds(1)
        self.assertEqual(self.news()[1][-1], (2, 0, [ticks, ticks + 1, ticks + 2]))
        self.assertEqual(self.lost(), QUEUE)
        # A message that can never fit is counted once and leaves the rest alone.
        self.measure(LIGHT, *((ticks + 10 + i, (1,)) for i in range(QUEUE + 1)))
        self.call("y", 0)
        self.rounds(1)
        self.assertEqual(self.news()[1], [(2, 1, [ticks, ticks + 1, ticks + 2])])
        self.assertEqual(self.lost(), QUEUE + 1)
        self.measure(LIGHT, *((ticks + 10 + i, (1,)) for i in range(QUEUE)))
        self.rounds(1)
        self.assertEqual(self.news()[1], [(2, 1, list(range(ticks + 10, ticks + 10 + QUEUE)))])

    def test_sensor_time(self):
        """Time only moves on. Late samples and those that are not valid do not count."""
        self.start_all(ACCELEROMETER)
        self.news()
        self.measure(ACCELEROMETER, (2000, (0, 0, 0)), (1999, (0, 0, 0)), (2001, (0, 0, 0)))
        self.measure(ACCELEROMETER, (2001, (0, 0, 0)), (1000, (0, 0, 0)))
        self.say(self.hub.samples(self.sensors[ACCELEROMETER], (2002, (0, 0, 0)), quality=0))
        self.measure(ACCELEROMETER, (2003, (0, 0, 0)))
        self.rounds(1)
        self.assertEqual(self.news()[1], [(0, 1, [2000, 2001]), (0, 1, [2003])])

    def test_sensors_after_a_crash(self):
        """What waits is gone with the ADSP. What was turned on measures again after its restart."""
        self.start_all(ACCELEROMETER, PROXIMITY)
        self.news()
        self.call("y", EVERY)
        self.measure(ACCELEROMETER, (2000, (1, 1, 1)), (2001, (1, 1, 1)))
        self.say(hub.report(ADDRESSES[PROXIMITY], hub.event(hub.NEAR, 2002, Hub.near(1))))
        self.rounds(1)
        self.assertEqual(len(self.news()[1]), 4)
        self.measure(ACCELEROMETER, (2003, (1, 1, 1)))  # on its way when it crashes
        self.firmware.raise_bits(FATAL)
        self.fresh()
        self.sensors[PROXIMITY].state = 500, Hub.near(0)   # the counter of the ADSP begins again
        self.assertEqual(self.run_once(), POLL)
        self.assertEqual(self.news(), ([(i, 0) for i in ALL], []))
        self.call("y", 0)
        self.assertEqual(self.run_once(), 0)
        self.rounds()
        came, offers = self.news()
        self.assertEqual((came, offers), ([(i, 1) for i in ALL], [(PROXIMITY, 1, [2002])]))
        self.assertEqual([s.rate for s in self.sensors], [100.0, None, None, 0.0, None])
        self.measure(ACCELEROMETER, (1500, (2, 2, 2)), (3000, (2, 2, 2)))
        self.rounds(1)
        self.assertEqual(self.news()[1], [(ACCELEROMETER, 1, [3000])])

    def test_service_returns(self):
        """The same without a crash, when only the service for sensors goes and comes."""
        self.start_all(GYROSCOPE)
        self.news()
        self.call("y", EVERY)
        self.measure(GYROSCOPE, (2000, (1, 1, 1)))
        self.rounds(1)
        self.talker.announce(400, 1, SERVICE, kind=test_adsp_service.NO_SERVICE)
        self.rounds(1)
        self.assertEqual(self.news()[0], [(i, 0) for i in ALL])
        self.measure(GYROSCOPE, (2001, (1, 1, 1)))
        self.rounds(1)
        self.fresh()
        self.talker.announce(400, 1, SERVICE)
        self.call("y", 0)
        self.rounds()
        self.assertEqual(self.news(), ([(i, 1) for i in ALL], []))
        self.measure(GYROSCOPE, (2002, (1, 1, 1)))
        self.rounds(1)
        self.assertEqual(self.news()[1], [(GYROSCOPE, 1, [2002])])

    def test_turn_off(self):
        """After a sensor was turned off nothing of it comes, not even what waited."""
        self.start_all(ACCELEROMETER, GYROSCOPE)
        self.news()
        self.call("y", EVERY)
        for sensor in ACCELEROMETER, GYROSCOPE:
            self.measure(sensor, (2000, (1, 1, 1)))
        self.rounds(1)
        self.news()
        self.set(ACCELEROMETER, 0)
        self.measure(ACCELEROMETER, (2001, (1, 1, 1)))
        self.call("z", 1, GYROSCOPE)                       # this one from within take, which returns false
        self.rounds(3)
        self.assertEqual(self.news(), ([], [(GYROSCOPE, 0, [2000])]))
        self.assertEqual([s.rate for s in self.sensors], [None]*5)
        # From within present, and on again
        self.set(ACCELEROMETER)
        self.set(GYROSCOPE)
        self.call("z", 0, GYROSCOPE)
        self.firmware.raise_bits(FATAL)
        self.fresh()
        self.assertEqual((self.run_once(), self.run_once()), (POLL, 0))
        self.rounds()
        self.assertEqual([s.rate for s in self.sensors], [100.0, None, None, None, None])

    def test_missing_sensors(self):
        """A phone without a gyroscope has the rest. Each sensor can appear later."""
        self.start_all(ACCELEROMETER, GYROSCOPE, missing=(GYROSCOPE,))
        self.assertEqual(self.news()[0], [(i, 1) for i in ALL if i != GYROSCOPE])
        self.hub.sensors.append(self.sensors[GYROSCOPE])
        self.say(self.hub.found("gyro"))
        self.rounds(4)
        self.assertEqual((self.news()[0], self.sensors[GYROSCOPE].rate), ([(1, 1)], 100.0))
        # One that fails goes alone, with what waited.
        self.call("y", EVERY)
        self.measure(GYROSCOPE, (2000, (1, 1, 1)))
        self.rounds(1)
        self.news()
        self.sensors[GYROSCOPE].available = False
        self.say(self.hub.describe(self.sensors[GYROSCOPE]))
        self.rounds(2)
        self.assertEqual(self.news(), ([(1, 0)], []))

    def test_slow_channel(self):
        """Requests that find no buffer are sent later."""
        self.attach()
        self.talker.holds = True
        for sensor in ALL:
            self.set(sensor)
        self.assertEqual((self.open(), self.run_once()), (1, 0))
        for _ in range(40):
            self.rounds(1)
            self.talker.release()
        self.assertEqual([s.rate for s in self.sensors], [100.0, 100.0, 0.0, 0.0, 0.0])

    def test_sensors_at_the_end(self):
        self.start_all(ACCELEROMETER)
        self.news()
        self.assertEqual(self.call("l"), [0, 1])  # open only once
        self.assertEqual((self.close(), self.news()), (1, ([(i, 0) for i in ALL], [])))
        self.check_off()
        self.fresh()
        self.assertEqual((self.call("h", 0, OURS), self.open(), self.run_once()), ([1], 1, 0))
        self.rounds()
        self.assertEqual((self.news()[0], self.sensors[ACCELEROMETER].rate), ([(i, 1) for i in ALL], 100.0))


# Only the tests of this file
for name in dir(test_adsp_service.AdspServiceTest):
    if name.startswith("test_"):
        setattr(SensorServiceTest, name, None)

if __name__ == "__main__":
    unittest.main()
