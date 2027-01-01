# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Read the power sequences of a Madrid camera from the vendor module files. A file describes its own records."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import struct

from tree import ROOT, require

STORED = ROOT / "data/camera-power.json"
SLOTS = ("wide", "front", "ultra", "tele")
NAME, TABLE, PARTS = 88, 168, 5   # offsets in a module file: its own name, and the table of its parts
STRUCT, ENUM, TEXT, LIST = 5, 23, 24, 4
# Bytes of each simple type. Only the unsigned 32-bit ones are decoded.
WIDTHS = {9: 1, 10: 2, 11: 2, 12: 4, 13: 4, 16: 4, 17: 8, 18: 1, 20: 4, 22: 4, ENUM: 4}
ROLES = {"sensorDriverData": "sensor", "EEPROMDriverData": "eeprom", "actuatorDriver": "actuator", "OISDriver": "ois"}
# The sequences of a flash are empty, because the PMIC drives it.
STEPS = ("MCLK", "VANA", "VDIG", "VIO", "VAF", "CUSTOM_REG1", "CUSTOM_REG2", "CUSTOM_REG3", "RESET", "CUSTOM_GPIO1",
         "BOB", "BOB2")


def sections(data, filename):
    """The five parts of a module file: roots, records, a part without a known use, references and schema."""
    magic, name = b"QTI Chromatix Header\0", filename.removesuffix(".bin").encode() + b"\0"
    require(len(data) >= TABLE + 12*PARTS and data.startswith(magic) and data[NAME:].startswith(name) and
            struct.unpack_from("<II", data, TABLE - 8) == (TABLE, PARTS), "camera module header")
    found = {}
    for tag, start, size in struct.iter_unpack("<3I", data[TABLE:TABLE + 12*PARTS]):
        require(tag < PARTS and tag not in found and TABLE + 12*PARTS <= start <= len(data) - size,
                "camera module sections")
        found[tag] = data[start:start + size]
    return [found[tag] for tag in range(PARTS)]


class Schema:
    """Types, fields and enumerators in the order of the file."""

    def __init__(self, data):
        self.data, self.at = bytes(data), 0
        self.roots, self.types, self.enums = [], {}, {}
        while self.at < len(self.data):
            kind, number = self.take("<BI")
            if kind == 4:
                digest = self.raw(8)
                self.roots.append([digest, self.text(), self.text(), None])
                continue
            require(kind in (5, 6) and self.roots and number not in self.types.keys() | self.enums.keys(),
                    "camera schema type")
            name = self.text()
            self.raw(8)
            count, = self.take("<I")
            if kind == 5:
                self.types[number] = name, [self.field() for _ in range(count)]
                if self.roots[-1][3] is None:
                    self.roots[-1][3] = number
            else:
                self.enums[number] = dict(self.enumerator() for _ in range(count))
        for _, fields in self.types.values():
            for _, kind, of, _ in fields:
                require(of in {STRUCT: self.types, ENUM: self.enums}.get(kind, (of,)), "undefined camera type")

    def raw(self, size):
        require(size <= len(self.data) - self.at, "truncated camera schema")
        self.at += size
        return self.data[self.at - size:self.at]

    def take(self, layout):
        return struct.unpack(layout, self.raw(struct.calcsize(layout)))

    def text(self):
        data = self.raw(*self.take("<I"))
        require(data and data.find(b"\0") == len(data) - 1, "camera schema string")
        return data[:-1].decode("ascii")

    def field(self):
        kind, number = self.take("<BI")
        require(kind in (STRUCT, TEXT) or kind in WIDTHS, "camera field type")
        name = self.text()
        flags, least, most = self.take("<HII")
        self.text()   # the default
        return name, kind, number, least == most == 1 and not flags & LIST

    def enumerator(self):
        value, _ = self.take("<IB")
        name = self.text()
        self.text()
        return value, name


class Records:
    """Walk the records along the schema. Every reference must have the exact size of its type."""

    def __init__(self, data, filename):
        roots, self.body, _, self.refs, schema = sections(data, filename)
        self.schema = Schema(schema)
        known = {digest: (name, number) for digest, name, _, number in self.schema.roots}
        self.roots = {}
        for digest, *_, at, size, _ in struct.iter_unpack("<8s6I", roots):
            name, number = known.get(digest, (None, None))
            if number is not None:
                require(name not in self.roots and at <= len(self.body) - size, "camera root")
                self.roots[name] = number, self.body[at:at + size]

    def width(self, kind, number):
        if kind == TEXT:
            return 8
        return self.size(number) if kind == STRUCT else WIDTHS[kind]

    def size(self, number):
        # A structure starts with its size. Lists and optional fields are a count and a reference.
        return 4 + sum(self.width(kind, of) if single else 8 for _, kind, of, single in self.schema.types[number][1])

    def fields(self, number, data):
        """Name, type, and the values of each field."""
        require(len(data) == self.size(number) and struct.unpack_from("<I", data)[0] == len(data) - 4,
                "camera record size")
        at = 4
        for name, kind, of, single in self.schema.types[number][1]:
            width = self.width(kind, of)
            if single:
                yield name, kind, of, [data[at:at + width]]
                at += width
                continue
            count, index = struct.unpack_from("<II", data, at)
            require(index < len(self.refs) // 12, "camera reference index")
            start, size, _ = struct.unpack_from("<III", self.refs, 12 * index)
            require(size == count * width and start <= len(self.body) - size, "camera reference size")
            yield name, kind, of, [self.body[i:i + width] for i in range(start, start + size, width)]
            at += 8

    def find(self, number, data, wanted):
        """Structures in the field of this name, at any depth outside of lists."""
        for name, kind, of, values in self.fields(number, data):
            if kind == STRUCT and name == wanted:
                yield from ((of, value) for value in values)
            elif kind == STRUCT and len(values) == 1:
                yield from self.find(of, values[0], wanted)

    def sequence(self, number, data):
        steps = []
        for field, kind, of, values in self.fields(number, data):
            require((field, kind) == ("powerSetting", STRUCT), "camera sequence")
            for value in values:
                row = {name: (kind, of, struct.unpack("<I", item)[0])
                       for name, kind, of, (item,) in self.fields(of, value)}
                kind, names, step = row["configType"]
                require(row.keys() == {"configType", "configValue", "delayMs"} and kind == ENUM, "camera power setting")
                name = self.schema.enums[names].get(step)
                require(name in STEPS, f"unexpected power setting {name}")
                steps.append([name, row["configValue"][2], row["delayMs"][2]])
        return steps


def sequences(data, filename):
    """Name, value and delay in ms of every step of each device on the module."""
    records, result = Records(data, filename), {}
    for root, role in ROLES.items():
        if root not in records.roots:
            continue
        number, data = records.roots[root]
        result[role] = {}
        for key, name in (("up", "powerUpSequence"), ("down", "powerDownSequence")):
            found = [records.sequence(*item) for item in records.find(number, data, name)]
            require(len(found) == 1 and found[0], f"{role} {name}")
            result[role][key], = found
    require({"sensor", "eeprom", "actuator"} <= result.keys(), "camera devices")
    return result


def report(files):
    """Group the variants of each camera that share a sequence."""
    modules, slots = {}, {slot: {} for slot in SLOTS}
    for path in files:
        data = path.read_bytes()
        name = path.name.removesuffix(".bin").rsplit(".", 1)[-1]
        modules[name] = dict(bytes=len(data), sha256=sha256(data).hexdigest())
        _, slot, variant = name.split("_")
        for role, rows in sequences(data, path.name).items():
            groups = slots[slot].setdefault(role, [])
            match = next((group for group in groups if group["up"] == rows["up"] and group["down"] == rows["down"]),
                         None)
            if match:
                match["variants"] += variant
            else:
                groups.append(dict(variants=variant, **rows))
    return dict(modules=modules, sequences=slots)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("folder", type=Path, help="com.qti.sensormodule.madrid_*.bin of the vendor image")
    cli.add_argument("--print", action="store_true", help="show the report instead of comparing it")
    args = cli.parse_args()
    found = report(sorted(args.folder.glob("com.qti.sensormodule.madrid_*.bin")))
    if args.print:
        print(json.dumps(found, indent=1))
        return
    stored = json.loads(STORED.read_bytes())
    require(found["sequences"] == stored["sequences"], "camera power sequences differ from data/camera-power.json")
    same = found["modules"] == stored["modules"]
    print(f"{len(found['modules'])} modules, sequences match, files {'are the same' if same else 'differ'}")


if __name__ == "__main__":
    main()
