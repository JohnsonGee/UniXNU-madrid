# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Run charging/ChargerBus.c, the bus, pins and sensors of charging, on stand-ins for the SoC kit."""
import ctypes
import json
from pathlib import Path
import struct
import tempfile
import unittest

from sequence import HOST_FLAGS, PACKAGE, ROOT, compile_all, shared_library

FACTS = json.loads((ROOT / "data/charging.json").read_bytes())
ENXIO, EIO, EAGAIN, ENODEV, EINVAL, ETIMEDOUT = 6, 5, 11, 19, 22, 110
INPUT, LOW, HIGH = range(3)
FAILED, BUSY, DONE = range(3)
TLMM, PMIC, CHARGER_PMIC = (int(FACTS["controllers"][name], 16) for name in ("tlmm", "pmh0101", "pmih010x"))


class Fake(ctypes.Structure):
    _fields_ = [*((name, ctypes.c_int) for name in (
                    "absent no_supply no_rate no_spmi on ons opens open_result transfers").split()),
                ("results", ctypes.c_int * 4),
                *((name, ctypes.c_int) for name in (
                    "runs inside outside slept address out_bytes in_bytes pin level drive pull pmic pmic_pin "
                    "pmic_level pmic_fails supply strength armed pending acknowledged input busy adc_result code").split()),
                ("memory", ctypes.c_uint8 * 256)]


class Gauge(ctypes.Structure):
    _fields_ = [(name, ctypes.c_int) for name in (
        "percent millivolts milliamps remaining full decicelsius cycles").split()]


class Charger(unittest.TestCase):
    count = 0

    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(temp.cleanup)
        cls.out = Path(temp.name)
        sources = [PACKAGE / "charging/ChargerBus.c", ROOT / "tests/charger.c"]
        cls.image = shared_library(cls.out, "charger", compile_all(sources, ["-O2", *HOST_FLAGS], cls.out))

    def board(self, start=True, **values):
        # A copy of the library has state of its own.
        type(self).count += 1
        copy = self.out / f"{self.count}{self.image.suffix}"
        copy.write_bytes(self.image.read_bytes())
        self.lib = ctypes.CDLL(str(copy))
        for name in ("start", "refused", "fired"):
            getattr(self.lib, name).restype = ctypes.c_bool
        fake = Fake.in_dll(self.lib, "fake")
        fake.adc_result = DONE
        for name, value in values.items():
            setattr(fake, name, value)
        if start:
            self.assertTrue(self.lib.start())
        return fake

    def transfer(self, address=0x6E, count=2):
        data = (ctypes.c_uint8 * 64)()
        return self.lib.transfer(address, 0x10, data, count), bytes(data[:count])

    def temperature(self, zone):
        value = ctypes.c_int()
        return self.lib.temperature(zone.encode(), ctypes.byref(value)), value.value

    def test_start(self):
        fake = self.board()
        self.assertTrue(self.lib.start())
        self.assertEqual((fake.ons, fake.opens, fake.runs, fake.outside), (1, 1, 1, 0))
        for fault in ("absent", "no_supply", "no_rate", "open_result"):
            with self.subTest(fault):
                fake = self.board(False, **{fault: 1})
                self.assertFalse(self.lib.start())
                self.assertEqual((self.transfer()[0], fake.transfers), (-ENODEV, 0))
                self.assertEqual((self.lib.pin(TLMM, 105, HIGH), self.lib.watch(TLMM, 67), self.lib.fired(),
                                  self.temperature("conn_therm")[0]), (-ENODEV, -ENODEV, False, -ENODEV))
                setattr(fake, fault, 0)
                self.assertTrue(self.lib.start())
                # The block that is on already is not turned on again.
                self.assertEqual(fake.ons, 1 + (fault == "no_supply"))
        self.board(False)
        for missing in range(4):
            self.assertTrue(self.lib.refused(missing))

    def test_transfers(self):
        fake = self.board()
        fake.memory[0x10:0x12] = 0x12, 0x34
        self.assertEqual(self.transfer(), (0, b"\x12\x34"))
        self.assertEqual((fake.address, fake.out_bytes, fake.in_bytes, fake.runs), (0x6E, 1, 2, 1))
        for status, error in ((1, EINVAL), (3, EIO), (4, EIO), (5, EAGAIN), (6, ENXIO), (7, EAGAIN), (8, ETIMEDOUT)):
            fake.results[:] = [status] * 4
            self.assertEqual((self.transfer()[0], fake.opens), (-error, 1))
        # A closed engine is opened once.
        fake.results[:] = [2] * 4
        fake.results[(fake.transfers + 1) % 4] = 0
        self.assertEqual((self.transfer()[0], fake.opens), (0, 2))
        fake.results[:] = [2] * 4
        self.assertEqual((self.transfer()[0], fake.opens), (-EIO, 3))
        fake.open_result = 5
        count = fake.transfers
        self.assertEqual((self.transfer()[0], fake.transfers - count), (-EIO, 1))

    def test_gauge(self):
        words = {0x06: 2981, 0x08: 4321, 0x0C: 65536 - 850, 0x10: 5000, 0x12: 8000, 0x2A: 12, 0x2C: 63}
        fake = self.board()

        def read(**changes):
            for at, value in {**words, **{int(k[1:], 16): v for k, v in changes.items()}}.items():
                fake.memory[at:at + 2] = struct.pack("<H", value)
            gauge = Gauge()
            return self.lib.gauge(ctypes.byref(gauge)), tuple(getattr(gauge, name) for name, _ in Gauge._fields_)
        self.assertEqual(read(), (0, (63, 4321, -850, 5000, 8000, 250, 12)))
        self.assertEqual(fake.address, 0x55)
        for changes in ({"x2C": 101}, {"x8": 1999}, {"x8": 5001}, {"x6": 2330}, {"x6": 3732}, {"x12": 0},
                        {"x12": 20001}, {"x10": 0xFFFF}):
            self.assertEqual(read(**changes), (-EIO, (0,) * 7))
        fake.results[:] = [6] * 4
        self.assertEqual(read()[0], -ENXIO)

    def test_pins(self):
        fake = self.board()
        for request, drive in ((LOW, 1), (HIGH, 2)):
            self.assertEqual(self.lib.pin(TLMM, 105, request), 0)
            self.assertEqual((fake.pin, fake.drive, fake.pull), (105, drive, 3))
            self.assertEqual(self.lib.pin(CHARGER_PMIC, 5, request), 0)
            self.assertEqual((fake.pmic, fake.pmic_pin, fake.supply, fake.pmic_level), (39, 5, 0, request - 1))
            self.assertEqual(self.lib.pin(CHARGER_PMIC, 5, INPUT), request - 1)
        for level in (0, 1):
            fake.level = fake.pmic_level = level
            self.assertEqual((self.lib.pin(TLMM, 67, INPUT), fake.pin), (level, 67))
            self.assertEqual((self.lib.pin(PMIC, 4, INPUT), fake.pmic, fake.pmic_pin), (level, 1, 4))
        runs = fake.runs
        for controller, number, request in ((TLMM, 67, LOW), (TLMM, 52, INPUT), (TLMM, 4, INPUT), (TLMM, 5, LOW),
                                            (PMIC, 4, HIGH), (PMIC, 5, LOW), (PMIC, 105, LOW), (CHARGER_PMIC, 4, INPUT),
                                            (CHARGER_PMIC, 105, HIGH), (1, 105, LOW)):
            self.assertEqual(self.lib.pin(controller, number, request), -EINVAL)
        self.assertEqual(fake.runs, runs)
        # A level that was not set is not remembered.
        self.lib.pin(CHARGER_PMIC, 5, LOW)
        fake.pmic_fails = 1
        self.assertEqual((self.lib.pin(CHARGER_PMIC, 5, HIGH), self.lib.pin(CHARGER_PMIC, 5, INPUT)), (-EIO, 0))
        self.assertEqual(self.lib.pin(PMIC, 4, INPUT), -EIO)
        fake.pmic_fails, fake.no_spmi = 0, 1
        self.assertEqual((self.lib.pin(CHARGER_PMIC, 5, HIGH), self.lib.pin(PMIC, 4, INPUT)), (-EIO, -EIO))
        self.assertEqual(fake.outside, 0)

    def test_interrupt(self):
        fake = self.board()
        self.assertEqual((self.lib.watch(TLMM, 105), self.lib.watch(PMIC, 67)), (-EINVAL, -EINVAL))
        self.assertEqual((self.lib.watch(TLMM, 67), fake.armed), (0, 67))
        self.assertFalse(self.lib.fired())
        fake.pending = 1
        self.assertEqual((self.lib.fired(), self.lib.fired(), fake.acknowledged), (True, False, 1))
        self.assertEqual(fake.outside, 0)

    def test_temperatures(self):
        """Every zone has the input that the vendor's tree gives it."""
        fake = self.board(code=1234)
        for zone, reg in FACTS["zones"].items():
            self.assertEqual(self.temperature(zone), (0, -1234))
            self.assertEqual(fake.input, reg)
        self.assertEqual((self.temperature("conn"), self.temperature("conn_therm3")), ((-ENODEV, 0),) * 2)
        fake.busy, fake.slept = 30, 0
        self.assertEqual((self.temperature("quiet_therm"), fake.slept), ((0, -1234), 30))
        fake.busy = 1000
        self.assertEqual(self.temperature("quiet_therm")[0], -ETIMEDOUT)
        fake.busy, fake.adc_result = 0, FAILED
        self.assertEqual(self.temperature("quiet_therm")[0], -EIO)
        fake.adc_result, fake.no_spmi = DONE, 1
        self.assertEqual(self.temperature("quiet_therm")[0], -ENODEV)
        self.assertEqual(fake.outside, 0)


if __name__ == "__main__":
    unittest.main()
