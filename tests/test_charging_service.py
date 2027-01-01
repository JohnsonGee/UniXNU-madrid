# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Run the charging services of charging/ChargePolicy.c without the vendor's modules."""
import ctypes
from pathlib import Path
import struct
import tempfile
import unittest

from sequence import HOST_FLAGS, PACKAGE, ROOT, compile_all, shared_library

NONE = -(1 << 31)
NOT_ALLOWED, NO_SHELL, NO_CONNECTOR, TRIPPED, WRONG_BATTERY = 1, 2, 4, 8, 16
TRIP_GAUGE, TRIP_VOLTAGE, TRIP_CURRENT, TRIP_TEMPERATURE, TRIP_STOP = range(1, 6)
GAUGE, PUMP = 0x55, 0x6E
ON, OFF = b"\x0b\xb8", b"\x0b\x38"


class Host(ctypes.Structure):
    _fields_ = [("time", ctypes.c_uint64), ("online", ctypes.c_int), ("temperature", ctypes.c_int),
                ("zones", ctypes.c_int * 6), ("connector", ctypes.c_int),
                *((name, ctypes.c_int) for name in (
                    "chip_ok match authentic log_level verify verify_writes current current_writes level gauge_fails "
                    "kelvin volt milliamps pump_control pump_fails pump_sticks pump_timers timers_stick feeds "
                    "transactions messages").split())]


class State(ctypes.Structure):
    _fields_ = [("bound", ctypes.c_bool), ("online", ctypes.c_bool), ("pumping", ctypes.c_bool),
                ("blocked", ctypes.c_uint8), ("trip", ctypes.c_uint8), ("step", ctypes.c_uint8),
                ("level", ctypes.c_uint8), ("shell", ctypes.c_int), ("limit", ctypes.c_int),
                ("refused", ctypes.c_uint), ("refused_last", ctypes.c_uint32)]


class ChargingService(unittest.TestCase):
    count = 0

    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(temp.cleanup)
        cls.out = Path(temp.name)
        sources = [PACKAGE / "charging/ChargePolicy.c", ROOT / "tests/charging_host.c"]
        cls.image = shared_library(cls.out, "charging", compile_all(sources, ["-O2", *HOST_FLAGS], cls.out))

    def phone(self, allow=True, **values):
        # A copy of the library has state of its own.
        type(self).count += 1
        copy = self.out / f"{self.count}{self.image.suffix}"
        copy.write_bytes(self.image.read_bytes())
        self.lib = ctypes.CDLL(str(copy))
        for name in ("start", "allow_pump", "screen"):
            getattr(self.lib, name).argtypes = [ctypes.c_bool]
        self.lib.start.restype = ctypes.c_bool
        self.host = host = Host.in_dll(self.lib, "host")
        host.chip_ok = host.match = host.online = 1
        host.temperature, host.connector = 300, 30000
        host.kelvin, host.volt, host.milliamps = 2982, 4000, 9000
        self.shell(25)
        for name, value in values.items():
            setattr(host, name, value)
        self.assertTrue(self.lib.start(allow))
        self.assertFalse(self.lib.start(allow))
        return host

    def shell(self, degrees):
        """Set equal board sensors that result in this temperature of the hottest side."""
        share = 0.05 * self.host.temperature / 10
        value = round((degrees - 3 - share) / 0.812 * 1000)
        for i in range(6):
            self.host.zones[i] = value

    def run_for(self, seconds):
        for _ in range(seconds):
            self.lib.tick()
        return self.state()

    def state(self):
        state = State()
        self.lib.read_state(ctypes.byref(state))
        return state

    def i2c(self, address, data):
        return self.lib.i2c(ctypes.c_uint8(address), data, len(data))

    def glink(self, name, value, operation=2):
        message = struct.pack("<6I", 0x800A, 1, operation, name, 0, value).ljust(0x114, b"\0")
        return self.lib.glink(message, ctypes.c_size_t(len(message)))

    def test_order_of_the_start(self):
        host = self.phone(log_level=7)
        self.assertEqual(self.i2c(PUMP, ON), -1)
        state = self.run_for(1)
        self.assertEqual((state.bound, host.authentic, host.log_level, host.verify), (True, 1, 0, 1))
        state = self.run_for(2)
        self.assertEqual((state.blocked, host.verify, host.verify_writes), (0, 0, 1))
        self.run_for(20)
        self.assertEqual(host.verify_writes, 1)
        host.online, host.verify = 0, 1
        self.run_for(3)
        self.assertEqual(host.verify, 1)
        host.online = 1
        self.run_for(1)
        self.assertEqual(host.verify, 1)
        self.run_for(1)
        self.assertEqual(host.verify, 0)

    def test_pump_waits_for_every_condition(self):
        for values, reason in (({"allow": False}, NOT_ALLOWED), ({"chip_ok": 0}, WRONG_BATTERY),
                               ({"match": 0}, WRONG_BATTERY), ({"connector": NONE}, NO_CONNECTOR)):
            with self.subTest(**values):
                host = self.phone(**values)
                self.assertEqual(self.run_for(20).blocked, reason)
                self.assertEqual((host.verify, self.i2c(PUMP, ON), host.pump_control), (1, -1, 0))
                self.assertEqual(self.i2c(PUMP, OFF), 0)
        for i in range(6):
            for value in (NONE, 0, -40000, 125000):
                host = self.phone()
                host.zones[i] = value
                state = self.run_for(20)
                self.assertEqual((state.blocked, state.limit, host.current), (NO_SHELL, 1000000, 1000000))
                self.shell(25)
                self.assertEqual(self.run_for(4).blocked, 0)

    def test_permission_is_taken_back(self):
        host = self.phone()
        self.run_for(5)
        self.assertEqual(self.i2c(PUMP, ON), 0)
        self.assertTrue(self.state().pumping)
        self.lib.allow_pump(False)
        self.assertEqual(self.i2c(PUMP, ON), -1)
        state = self.run_for(1)
        self.assertEqual((host.pump_control, state.pumping), (0x38, False))

    def test_pump_that_does_not_stop(self):
        for fails, sticks in ((2, 0), (100, 0), (0, 1)):
            host = self.phone()
            self.run_for(5)
            self.assertEqual(self.i2c(PUMP, ON), 0)
            host.pump_fails, host.pump_sticks = fails, sticks
            self.lib.allow_pump(False)
            state = self.run_for(1)
            self.assertEqual(state.trip, TRIP_STOP if fails > 2 or sticks else 0)
            self.assertEqual(state.pumping, fails > 2 or bool(sticks))
            # It tries again until it works.
            host.pump_fails = host.pump_sticks = 0
            state = self.run_for(1)
            self.assertEqual((host.pump_control, state.pumping), (0x38, False))

    def test_watchdog(self):
        host = self.phone(pump_timers=0x28)
        self.run_for(5)
        self.assertEqual((host.feeds, host.pump_timers), (0, 0x28))
        # The pump stays off if its watchdog cannot be switched on.
        host.timers_stick = 1
        self.assertEqual((self.i2c(PUMP, ON), host.pump_control), (-5, 0))
        host.timers_stick, host.pump_fails = 0, 1
        self.assertEqual((self.i2c(PUMP, ON), host.pump_control), (-5, 0))
        self.assertFalse(self.state().pumping)
        self.assertEqual((self.i2c(PUMP, ON), host.pump_control, host.pump_timers), (0, 0xB8, 0x2C))
        # The modules may change the time for a start, but not the watchdog while the pump runs.
        for value, result in ((0x28, 0x2C), (0x00, 0x04), (0x2F, 0x2C)):
            self.assertEqual((self.i2c(PUMP, bytes((0x0D, value))), host.pump_timers), (0, result))
        feeds = host.feeds
        self.assertTrue(self.run_for(10).pumping)
        self.assertEqual(host.feeds, feeds + 10)
        self.assertEqual(self.i2c(PUMP, OFF), 0)
        self.assertEqual((self.i2c(PUMP, b"\x0d\x28"), host.pump_timers), (0, 0x28))
        self.run_for(10)
        self.assertEqual((host.feeds, host.pump_timers), (feeds + 11, 0x28))

    def test_guard(self):
        for name, good, bad, reason in (("volt", 4580, 4581, TRIP_VOLTAGE), ("milliamps", 19500, 19501, TRIP_CURRENT),
                                        ("kelvin", 3252, 3253, TRIP_TEMPERATURE),
                                        ("kelvin", 2782, 2781, TRIP_TEMPERATURE), ("gauge_fails", 4, 99, TRIP_GAUGE)):
            with self.subTest(name=name, bad=bad):
                host = self.phone()
                self.run_for(5)
                self.assertEqual(self.i2c(PUMP, ON), 0)
                setattr(host, name, good)
                self.assertTrue(self.run_for(10).pumping)
                setattr(host, name, bad)
                self.assertTrue(self.run_for(2).pumping)
                state = self.run_for(3)
                self.assertEqual((state.pumping, state.blocked, state.trip), (False, TRIPPED, reason))
                # Only a new connection clears it.
                setattr(host, name, good)
                self.assertEqual(self.run_for(30).blocked, TRIPPED)
                self.assertEqual(self.i2c(PUMP, ON), -1)
                host.online = 0
                self.run_for(1)
                host.online = 1
                self.assertEqual(self.run_for(2).blocked, 0)
                self.assertEqual(self.i2c(PUMP, ON), 0)

    def test_steps(self):
        host = self.phone()
        # Up with the trip temperatures, down with the clear temperatures
        for degrees, step, level in ((14, 0, 0), (16, 1, 0), (25, 1, 0), (32, 1, 0), (33.5, 2, 0), (34.2, 2, 5),
                                     (35, 3, 5), (37.5, 3, 8), (39.2, 4, 10), (41.5, 5, 12), (43.2, 5, 13), (44.7, 6, 14),
                                     (45.2, 7, 15), (46.5, 8, 15), (45.7, 8, 15), (45.3, 7, 15), (44.3, 6, 15),
                                     (43.8, 5, 14), (42.5, 5, 13), (40.2, 4, 12), (38, 4, 8), (36.5, 3, 8),
                                     (34.1, 2, 5), (31, 2, 0), (29, 1, 0), (20, 1, 0), (13, 0, 0)):
            self.shell(degrees)
            state = self.run_for(2)
            self.assertAlmostEqual(state.shell / 1000, degrees, delta=0.15)
            self.assertEqual((state.step, state.level, host.level), (step, level, level), degrees)
            self.assertEqual(state.limit, host.current)
            fixed = {0: 22000, 1: 17600, 2: 12000, 6: 1000, 7: 500, 8: 300}.get(step)
            if fixed:
                self.assertEqual(state.limit, fixed * 1000)

    def test_screen_and_unplugged(self):
        host = self.phone()
        self.shell(42)
        self.run_for(2)
        self.assertEqual(host.level, 12)
        self.lib.screen(False)
        state = self.run_for(2)
        self.assertEqual((host.level, state.step), (0, 5))
        host.online = 0
        self.assertEqual(self.run_for(2).limit, 22000000)

    def test_controller(self):
        host = self.phone()
        self.shell(34)
        self.run_for(4)
        self.assertEqual(host.current, 12000000)
        shells = [self.state().shell] * 3
        current = host.current
        for degrees in (36, 36.4, 36.7, 36.9, 37.0, 37.0, 36.8, 36.6, 36.7):
            self.shell(degrees)
            shells = [self.run_for(2).shell, *shells[:2]]
            e0, e1, e2 = (36900 - t for t in shells)
            current += int((150000 * e0 + 6650000 * (e0 - e1) + 500000 * (e0 - 2 * e1 + e2)) / 1000)
            current = max(5000000, min(12000000, current))
            self.assertEqual(host.current, current)
        self.assertTrue(5000000 < current < 12000000)

    def test_glitch(self):
        host = self.phone()
        self.shell(34)
        self.run_for(2)
        self.shell(50)
        self.assertEqual(self.run_for(4).step, 2)
        self.shell(34)
        self.assertEqual(self.run_for(2).step, 2)
        self.shell(50)
        self.assertEqual(self.run_for(8).step, 8)
        self.assertEqual(host.current, 300000)

    def test_refused_writes(self):
        host = self.phone(allow=False)
        before = host.transactions
        # Unseal, program memory, shutdown, reset, seal, data flash and values out of range
        for data in (b"\x3e\x14\x04", b"\x3e\x72\x36", b"\x3e\x00\x0f", b"\x3e\x10\x00", b"\x3e\x12\x00",
                     b"\x3e\x41\x00", b"\x3e\x30\x00", b"\x3e\x14\x44" + bytes(32), b"\x3e\x14\x44\0\0",
                     b"\x3e\x03\x30\x00\x20", b"\x3e\x4f\x00\x00\x20", b"\x60\x00\x04", b"\x08\x00\x00", b"\x3e\x4a"):
            self.assertEqual(self.i2c(GAUGE, data), -1, data.hex())
        for address, data in ((PUMP, ON), (PUMP, b"\x6e\x00"), (PUMP, b"\x0a\x00\x80"), (0x34, b"\0\0")):
            self.assertEqual(self.i2c(address, data), -1)
        self.assertEqual((host.transactions, self.state().refused), (before, 18))
        # A checksum may only follow data that was allowed.
        for data, result in ((b"\x3e\x4a\x00", 0), (b"\x60\x00\x04", -1), (b"\x3e\x03\x30\xb2\x11", 0),
                             (b"\x60\x00\x06", 0), (b"\x60\x00\x06", -1), (b"\x3e\x4f\x00\x22\x0b", 0)):
            self.assertEqual(self.i2c(GAUGE, data), result, data.hex())
        for name, value in ((5, 1), (6, 1), (0x200F, 1), (0x2012, 5000), (0x2005, 5001), (0x2007, 4561), (0x2007, 0),
                            (0x2008, 5001), (0x2101A, 1051 << 16 | 60), (0x2101A, 500 << 16 | 125), (0x2101B, 28000),
                            (0x2102C, 1), (0xFFFF, 0)):
            self.assertEqual(self.glink(name, value), -1, hex(name))
        self.assertEqual(self.glink(5, 0, operation=3), -1)
        self.assertEqual(host.messages, 0)
        for name, value in ((0x2005, 4000), (0x2007, 4530), (0x2101A, 1000 << 16 | 100), (0x2101B, 9000), (0x201C, 1)):
            self.assertEqual(self.glink(name, value), 0, hex(name))
        self.assertEqual(self.glink(5, 0, operation=1), 0)
        self.assertEqual(self.state().refused_last, 5)


if __name__ == "__main__":
    unittest.main()
