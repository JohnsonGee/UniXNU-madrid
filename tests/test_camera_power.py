# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Read synthetic camera module files that describe their own records."""
import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import camera_power

STRUCT, LIST, U32, U16, DOUBLE, TEXT, ENUM = 5, 4, 13, 11, 17, 24, 23
SETTINGS = {0: "MCLK", 1: "VANA", 3: "VIO", 5: "VAF_PWDN", 8: "RESET"}
SENSOR = dict(up=[("VIO", 1, 3), ("VANA", 2800000, 1), ("MCLK", 19200000, 1), ("RESET", 1, 12)],
              down=[("MCLK", 0, 0), ("RESET", 0, 1), ("VANA", 0, 0), ("VIO", 0, 0)])
MOTOR = dict(up=[("VIO", 1, 5)], down=[("VIO", 0, 1)])


def text(value):
    data = value.encode() + b"\0"
    return struct.pack("<I", len(data)) + data


def field(name, kind, number=0, least=1, most=1, flags=0):
    return struct.pack("<BI", kind, number) + text(name) + struct.pack("<HII", flags, least, most) + text("")


class Module:
    """Builds a file with one root for each device."""

    def __init__(self, devices, rename=None, size=0):
        self.names = {**SETTINGS, **(rename or {})}
        self.body, self.refs, self.schema, roots = b"", [(0, 0, 0)], b"", b""
        records = []
        for i, (root, device) in enumerate(devices.items()):
            digest, first = bytes([i + 1]) * 8, 10 * i
            self.schema += struct.pack("<BI", 4, 0) + digest + text(root) + text(root + ".xsd")
            types = {
                0: [field("version", U16), field("slaveInfo", STRUCT, first + 1), field("ratio", DOUBLE)],
                1: [field("name", TEXT), field("feature", U32, 0, 0), field("powerUpSequence", STRUCT, first + 2, 0),
                    field("registers", U32, 0, 1, 1, LIST), field("powerDownSequence", STRUCT, first + 2, 0)],
                2: [field("powerSetting", STRUCT, first + 3, 1, 0xffffffff)],
                3: [field("configType", ENUM, first + 4), field("configValue", U32), field("delayMs", U32)]}
            for number, fields in types.items():
                self.schema += (struct.pack("<BI", 5, first + number) + text(f"Type{number}") + bytes(8) +
                                struct.pack("<I", len(fields)) + b"".join(fields))
            self.schema += struct.pack("<BI", 6, first + 4) + text("Setting") + bytes(8)
            self.schema += struct.pack("<I", len(self.names)) + b"".join(
                struct.pack("<IB", value, 0) + text(name) + text("") for value, name in self.names.items())
            records.append((digest, self.record(device)))
        for digest, record in records:
            roots += digest + struct.pack("<6I", 1, 0, 0, len(self.body), len(record) + size, 0)
            self.body += record
        # A root without records and one that the schema does not know
        self.schema += struct.pack("<BI", 4, 0) + bytes(8) + text("other") + text("other.xsd")
        self.roots = bytes(32) + roots + b"\xee" * 8 + struct.pack("<6I", 1, 0, 0, 0, 4, 0)

    @staticmethod
    def sized(data):
        return struct.pack("<I", len(data)) + data

    def refer(self, items):
        """Count and reference of values that lie elsewhere."""
        self.refs.append((len(self.body), sum(map(len, items)), len(self.refs)))
        self.body += b"".join(items)
        return struct.pack("<II", len(items), len(self.refs) - 1)

    def record(self, device):
        values = {name: value for value, name in self.names.items()}

        def sequence(steps):
            rows = [self.sized(struct.pack("<3I", values[name], value, delay)) for name, value, delay in steps]
            return self.refer([self.sized(self.refer(rows))])
        label = self.refer([b"sensor\0"])
        slave = self.sized(struct.pack("<I", 7) + label[4:] + self.refer([]) + sequence(device["up"]) +
                           self.refer([bytes(4)] * 3) + sequence(device["down"]))
        return self.sized(struct.pack("<H", 1) + slave + struct.pack("<d", 1.5))

    def file(self, name):
        full = f"com.qti.sensormodule.{name}"
        refs = b"".join(struct.pack("<III", *row) for row in self.refs)
        parts, table, at = ((0, self.roots), (3, refs), (2, bytes(152)), (1, self.body), (4, self.schema)), b"", 228
        for tag, data in parts:
            table += struct.pack("<III", tag, at, len(data))
            at += len(data)
        head = b"QTI Chromatix Header".ljust(28, b"\0") + struct.pack("<II", at - len(self.schema), 7) + bytes(4)
        head += b"Parameter Parser V7.1.1 ".ljust(48, b"\0") + full.encode().ljust(72, b"\0")
        return head + struct.pack("<II", 168, 5) + table + b"".join(data for _, data in parts) + bytes(8)


def module(sensor=SENSOR, eeprom=SENSOR, **options):
    return Module({"sensorDriverData": sensor, "EEPROMDriverData": eeprom, "actuatorDriver": MOTOR}, **options)


def plain(device):
    return {key: [list(step) for step in steps] for key, steps in device.items()}


class CameraPower(unittest.TestCase):
    def read(self, built, name="mdr_wide_a"):
        return camera_power.sequences(built.file(name), f"com.qti.sensormodule.{name}.bin")

    def test_sequences(self):
        self.assertEqual(self.read(module(eeprom=MOTOR)),
                         {"sensor": plain(SENSOR), "eeprom": plain(MOTOR), "actuator": plain(MOTOR)})

    def test_damage(self):
        """A record, reference or name that does not fit the schema is refused."""
        with self.assertRaisesRegex(ValueError, "unexpected power setting VAF_PWDN"):
            self.read(module(dict(SENSOR, up=[("VAF_PWDN", 1, 0)])))
        with self.assertRaisesRegex(ValueError, "unexpected power setting NEW"):
            self.read(module(dict(SENSOR, up=[("NEW", 1, 0)]), rename={77: "NEW"}))
        with self.assertRaisesRegex(ValueError, "sensor powerUpSequence"):
            self.read(module(dict(SENSOR, up=[])))
        with self.assertRaisesRegex(ValueError, "camera devices"):
            self.read(Module({"sensorDriverData": SENSOR}))
        with self.assertRaisesRegex(ValueError, "camera record size"):
            self.read(module(size=-1))
        for index in range(1, len(module().refs)):
            for change in ((1 << 20, 0), (0, 1), (0, -1)):
                built = module()
                at, size, source = built.refs[index]
                # Nothing reads the name.
                if size and built.body[at:at + size] != b"sensor\0":
                    built.refs[index] = at + change[0], size + change[1], source
                    with self.subTest(index=index, change=change), self.assertRaises(ValueError):
                        self.read(built)
        size = len(module().schema)
        for cut in range(1, size, 7):
            built = module()
            built.schema = built.schema[:size - cut]
            with self.subTest(cut=cut), self.assertRaises((ValueError, UnicodeDecodeError)):
                self.read(built)

    def test_header(self):
        """A file with another name or header, or with a part that lies elsewhere, is refused."""
        name, table = "mdr_wide_a", camera_power.TABLE
        good = module().file(name)
        other = module().file("mdr_wide_b")
        damaged = [good[:table + 11], b"X" + good[1:], other]
        for at, value in ((table - 8, table + 4), (table - 4, camera_power.PARTS - 1), (table, camera_power.PARTS),
                          (table, 3), (table + 4, table), (table + 4, len(good)), (table + 8, len(good))):
            damaged.append(good[:at] + struct.pack("<I", value) + good[at + 4:])
        for index, data in enumerate(damaged):
            with self.subTest(index=index), self.assertRaisesRegex(ValueError, "camera module (header|sections)"):
                camera_power.sequences(data, f"com.qti.sensormodule.{name}.bin")

    def test_report(self):
        """Variants with the same sequences share an entry."""
        slow = dict(SENSOR, down=[("MCLK", 0, 3), *SENSOR["down"][1:]])
        with tempfile.TemporaryDirectory() as temp:
            files = []
            for name, sensor in (("mdr_tele_a", SENSOR), ("mdr_tele_b", slow), ("mdr_tele_c", SENSOR)):
                files.append(Path(temp) / f"com.qti.sensormodule.{name}.bin")
                files[-1].write_bytes(module(sensor).file(name))
            found = camera_power.report(files)
        self.assertEqual(sorted(found["modules"]), ["mdr_tele_a", "mdr_tele_b", "mdr_tele_c"])
        self.assertEqual(found["sequences"]["tele"]["sensor"], [dict(variants="ac", **plain(SENSOR)),
                                                                dict(variants="b", **plain(slow))])
        self.assertEqual([group["variants"] for group in found["sequences"]["tele"]["eeprom"]], ["abc"])

    def test_stored(self):
        """The stored sequences turn off exactly what they turn on."""
        stored = json.loads(camera_power.STORED.read_bytes())
        self.assertEqual(list(stored["sequences"]), list(camera_power.SLOTS))
        for slot, devices in stored["sequences"].items():
            variants = sorted(name[-1] for name in stored["modules"] if name.split("_")[1] == slot)
            for role, groups in devices.items():
                with self.subTest(slot, role=role):
                    self.assertEqual(sorted("".join(group["variants"] for group in groups)), variants)
                    for group in groups:
                        up, down = ({name for name, *_ in group[key]} for key in ("up", "down"))
                        self.assertEqual(up, down)
                        self.assertTrue(up <= set(camera_power.STEPS))
                        self.assertEqual(len(up), len(group["up"]))


if __name__ == "__main__":
    unittest.main()
