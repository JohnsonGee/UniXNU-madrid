# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Charge a simulated phone with the vendor's own modules and the services of charging/ChargePolicy.c.

The modules are not part of this repository. MDR_MODULES names a directory with the .ko files of the phone and
MDR_TREE its merged device tree. Without them or without the unicorn package these tests are skipped. The objects are
those of the iOS kernel, and tools/install_modules.py adds the modules like it does for a kernel.
"""
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parents[1] / "tools")]
MODULES, TREE = os.environ.get("MDR_MODULES"), os.environ.get("MDR_TREE")
try:
    from build import CHARGING, LINUX_FLAGS, compile_all
    from install_modules import install
    from emulator import Machine, SEC, STACK
    from plant import ADAPTER_65W, ADAPTER_100W, BUS, GAUGE, OWNER, Plant, PUMP, PUMP_IRQ, SHORT_PIN, TLMM, WRITE
except ImportError:
    MODULES = ADAPTER_100W = None


def build(out):
    """Link the objects of the kernel with the host side of the emulator and install the modules."""
    objects = compile_all([*CHARGING, HERE / "port.S"], LINUX_FLAGS, out)
    image = out / "kernel.macho"
    subprocess.run([shutil.which("ld64.lld") or "ld64.lld", "-arch", "arm64", "-platform_version", "ios", "27.0",
                    "27.0", "-dylib", "-no_fixup_chains", *objects, "-o", image], check=True)
    raw, _ = install(image.read_bytes(), MODULES, Path(TREE).read_bytes())
    image = out / "installed.macho"
    image.write_bytes(raw)
    return image


@unittest.skipUnless(MODULES and TREE, "no vendor modules or no unicorn")
class ChargingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.image = build(Path(temp.name))

    def phone(self, adapter=ADAPTER_100W, allow=True, **state):
        self.log = []
        self.plant = plant = Plant(**state)
        self.machine = m = Machine(self.image, plant, lambda now, line: self.log.append((now, line)))
        self.assertTrue(m.start())
        m.spawn(m.symbols["linux_glink_state"], 1)
        self.assertEqual(m.call("mdr_charge_start", allow) & 1, 1)
        m.advance(8 * SEC)
        self.assertTrue(self.state()["bound"])
        if adapter:
            plant.plug(adapter)
        return m, plant

    def state(self):
        m = self.machine
        at = m.allocate(28)
        m.call("mdr_charge_read", at)
        names = "bound online pumping blocked trip step level percent shell limit refused last charging full".split()
        return dict(zip(names, struct.unpack("<8B2i2I2B", m.read(at, 26))))

    def run_for(self, seconds):
        self.machine.advance(self.machine.now + int(seconds * SEC))

    def since(self, now):
        return [row for row in self.plant.history if row[0] * SEC > now]

    def test_full_charge(self):
        m, p = self.phone()
        self.run_for(60)
        self.assertTrue(p.pumping())
        self.assertEqual(p.ratio(), 4)
        self.assertGreater(p.ibat, 16)
        self.assertGreater(p.vbus * p.ibus, 60)
        state = self.state()
        self.assertTrue(state["charging"] and not state["full"] and 8 <= state["percent"] <= 20, state)
        self.run_for(3600)
        rows = p.history
        self.assertEqual((self.state()["blocked"], self.state()["trip"]), (0, 0))
        self.assertLessEqual(max(r[3] for r in rows), 18500)
        self.assertLess(max(r[2] for r in rows), 4550)
        self.assertLessEqual(max(r[4] for r in rows), 21000)
        self.assertLessEqual(max(r[5] for r in rows), 5050)
        self.assertGreater(max(r[1] for r in rows), 99)
        self.assertEqual((self.state()["percent"], self.state()["full"]), (100, True))
        # It has ended the charge by itself and waits for the battery to sink.
        self.assertFalse(p.pumping())
        self.assertTrue(p.full)
        self.assertLess(rows[-1][3], 0)
        self.assertEqual([on for _, on in p.pump_events], [True, False])
        charged = next(r[0] for r in rows if r[1] >= 90)
        self.assertLess(charged, 45 * 60)

    def test_pump_needs_permission(self):
        m, p = self.phone(allow=False)
        self.run_for(60)
        self.assertFalse(p.pump_events)
        self.assertGreater(p.ibat, 1)
        m.call("mdr_charge_allow_pump", 1)
        self.run_for(20)
        self.assertTrue(p.pumping())
        m.call("mdr_charge_allow_pump", 0)
        self.run_for(1.2)
        self.assertFalse(p.pumping())
        self.run_for(60)
        self.assertFalse(p.pumping())
        self.assertLess(p.ibat, 5)

    def test_adapter_limit(self):
        m, p = self.phone(ADAPTER_65W)
        self.run_for(90)
        self.assertTrue(p.pumping())
        self.assertLessEqual(max(r[5] for r in p.history), 3050)
        self.assertGreater(p.ibat, 9)

    def test_thermal_levels(self):
        m, p = self.phone(soc=0.3)
        self.run_for(120)
        before = p.ibat
        currents = []
        for level in (4, 8, 12):
            self.assertEqual(m.call_signed("linux_cooling_set", m.string("battery"), level), 0)
            self.run_for(60)
            currents.append(p.ibat)
        self.assertEqual(sorted(currents, reverse=True), currents)
        self.assertLess(currents[-1], before / 2)
        m.call_signed("linux_cooling_set", m.string("battery"), 0)
        self.run_for(90)
        self.assertGreater(p.ibat, currents[0] - 0.5)

    def test_thermal_current(self):
        m, p = self.phone(soc=0.3)
        self.run_for(60)
        for limit in (8000, 5000):
            self.assertGreater(m.store("mca_charger_thermal", "wired_chg_curr", limit * 1000), 0)
            self.run_for(60)
            self.assertLess(p.ibat * 1000, limit + 300)
            self.assertGreater(p.ibat * 1000, limit - 1500)

    def test_hot_battery(self):
        m, p = self.phone(soc=0.3, temperature=46, ambient=40)
        self.run_for(40)
        self.assertTrue(p.pumping())
        now = m.now
        p.temperature = 49
        self.run_for(15)
        self.assertFalse(p.pumping())
        self.assertLess(p.ibat, 5)
        p.temperature = 61
        self.run_for(30)
        self.assertLessEqual(p.ibat, 0)
        self.assertLess(next(t for t, on in p.pump_events if not on) - now, 5 * SEC)

    def test_cold_battery(self):
        m, p = self.phone(soc=0.3, temperature=5, ambient=5)
        self.run_for(60)
        self.assertFalse(p.pump_events)
        self.assertLess(p.ibat, 4)

    def test_unplug_and_plug(self):
        m, p = self.phone(soc=0.3)
        for _ in range(4):
            self.run_for(30)
            self.assertTrue(p.pumping())
            p.unplug()
            self.run_for(5)
            self.assertFalse(p.pumping())
            p.plug(ADAPTER_100W)
        self.run_for(30)
        self.assertTrue(p.pumping())

    def test_hot_connector(self):
        m, p = self.phone(soc=0.3)
        self.run_for(30)
        p.connector = 70
        self.run_for(5)
        self.assertTrue(p.pins[SHORT_PIN])
        self.assertFalse(p.pumping())
        self.assertLessEqual(p.ibat, 0)
        p.connector = 30
        self.run_for(20)
        self.assertFalse(p.pins[SHORT_PIN])

    def test_firmware_falls_silent(self):
        m, p = self.phone(soc=0.3)
        self.run_for(30)
        p.silent = True
        self.run_for(120)
        self.assertLess(max(r[2] for r in p.history), 4550)
        p.silent = False
        self.run_for(120)

    def test_gauge_falls_silent(self):
        m, p = self.phone(soc=0.3)
        self.run_for(30)
        p.gauge_dead = True
        self.run_for(60)
        self.assertFalse(p.pumping())

    def test_pump_falls_silent(self):
        m, p = self.phone(soc=0.3)
        self.run_for(30)
        p.pump_dead = True
        self.run_for(60)
        p.pump_dead = False
        self.run_for(60)

    def test_pump_interrupt(self):
        m, p = self.phone(soc=0.3)
        self.run_for(30)
        for _ in range(20):
            m.interrupt(TLMM, PUMP_IRQ)
            self.run_for(0.01)
        self.run_for(5)
        self.assertTrue(p.pumping())

    def test_policy_while_warm(self):
        # The policy holds the shell near its targets in a warm room.
        m, p = self.phone(soc=0.2, temperature=34, ambient=34)
        m.call("mdr_charge_screen", 0)
        self.run_for(20 * 60)
        state, rows = self.state(), p.history
        self.assertEqual(state["blocked"], 0)
        self.assertGreater(state["step"], 2)
        self.assertLess(state["shell"], 44500)
        self.assertLess(max(r[6] for r in rows), 48)
        self.assertLess(p.ibat * 1000, state["limit"] / 1000 + 300)
        self.assertGreater(p.ibat, 2)
        m.call("mdr_charge_screen", 1)
        self.run_for(4)
        self.assertGreater(self.state()["level"], 7)

    def test_policy_steps(self):
        m, p = self.phone(soc=0.3)
        self.run_for(20)
        seen = {}
        for shell in (20, 34, 36, 40, 43, 44.8, 45.5, 47, 29):
            p.fixed_shell = shell
            self.run_for(14)
            state = self.state()
            self.assertAlmostEqual(state["shell"] / 1000, shell, delta=0.3)
            seen[shell] = state["step"], state["level"], state["limit"] // 1000
        self.assertEqual([v[0] for v in seen.values()], [1, 2, 3, 4, 5, 6, 7, 8, 1])
        self.assertEqual([v[1] for v in seen.values()], [0, 5, 5, 10, 13, 14, 15, 15, 0])
        self.assertEqual([seen[t][2] for t in (20, 34, 44.8, 45.5, 47, 29)], [17600, 12000, 1000, 500, 300, 17600])
        self.assertTrue(5000 <= seen[36][2] <= 12000 and 5500 <= seen[40][2] <= 8000 and 2600 <= seen[43][2] <= 4200)

    def test_lost_sensors(self):
        for zones, flag in (({"quiet_therm"}, 2), ({"conn_therm", "conn_therm2"}, 4)):
            m, p = self.phone(soc=0.3)
            self.run_for(30)
            self.assertTrue(p.pumping())
            p.missing = zones
            self.run_for(25)
            self.assertEqual(self.state()["blocked"], flag)
            self.assertFalse(p.pumping())
            self.assertLess(p.ibat, 5 if flag == 4 else 1.5)

    def test_guard(self):
        # Values that the modules would act on later than the guard, or not at all
        for name, value, reason in (("false_volt", 4600, 2), ("false_kelvin", 3300, 4)):
            m, p = self.phone(soc=0.3)
            self.run_for(30)
            self.assertTrue(p.pumping())
            setattr(p, name, value)
            self.run_for(5)
            self.assertFalse(p.pumping())
            setattr(p, name, 0)
            self.run_for(30)
            if self.state()["trip"]:
                self.assertEqual((self.state()["trip"], self.state()["blocked"]), (reason, 8))
                self.assertFalse(p.pumping())
            p.unplug()
            self.run_for(5)
            p.plug(ADAPTER_100W)
            self.run_for(30)
            self.assertEqual(self.state()["blocked"], 0)
            self.assertTrue(p.pumping())

    def test_hang(self):
        m, p = self.phone(soc=0.3)
        self.run_for(60)
        self.assertTrue(p.pumping())
        self.assertEqual(p.regs[0x0D] & 7, 4)
        # Time goes on for the hardware, but no instruction runs.
        p.step(m.now + 3 * SEC)
        self.assertTrue(p.pumping())
        p.step(m.now + 6 * SEC)
        self.assertFalse(p.pumping())
        self.assertLess(p.ibat, 5)

    def test_refused_writes(self):
        m, p = self.phone(allow=False)
        self.run_for(5)

        def i2c(address, data):
            at = m.allocate(len(data))
            m.write(at, data)
            return m.call_signed("linux_port_i2c", BUS, address, at, len(data), 0, 0)

        for data in (b"\x3e\x14\x04", b"\x3e\x72\x36", b"\x3e\x00\x0f", b"\x3e\x10\x00", b"\x3e\x12\x00",
                     b"\x3e\x30\x00", b"\x3e\x14\x44" + bytes(32), b"\x3e\x03\x30\x00\x20", b"\x60\x00\x04",
                     b"\x08\x00\x00"):
            self.assertEqual(i2c(GAUGE, data), -1, data.hex())
        self.assertEqual(i2c(GAUGE, b"\x3e\x4a\x00"), 0)
        self.assertEqual(i2c(PUMP, b"\x0b\xb8"), -1)
        self.assertEqual(i2c(PUMP, b"\x0b\x38"), 0)
        self.assertEqual(i2c(0x50, b"\x00\x00"), -1)
        for name, value in ((5, 1), (6, 1), (0x200f, 1), (0x2007, 4700), (0x2102c, 1), (0x2101a, 1100 << 16 | 60)):
            at = m.allocate(0x114)
            m.write(at, struct.pack("<6I", OWNER, 1, WRITE, name, 0, value))
            self.assertEqual(m.call_signed("linux_port_glink", at, 0x114), -1, hex(name))
        self.assertFalse(any(n in (5, 6, 0x200F) for _, n, _ in p.writes))

    def test_memory_and_stacks(self):
        m, p = self.phone(soc=0.3)
        self.run_for(60)

        def live():  # without the log, a ring of at most 40 blocks
            self.assertLessEqual(list(m.heap_live.values()).count(16400), 40)
            return sum(size for size in m.heap_live.values() if size != 16400)

        before = live()
        self.run_for(600)
        self.assertLess(live() - before, 4096)
        self.assertLess(live(), 1 << 20)
        used = max(STACK - (len(s) - len(s.lstrip(b"\xa5")))
                   for s in (m.read(t.stack, STACK) for t in m.threads.values()))
        self.assertLess(max(used, m.deepest[0]), 8 << 10)


if __name__ == "__main__":
    unittest.main()
