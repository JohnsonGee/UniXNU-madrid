# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Inventory synthetic FDTs and compare the public board facts without a private firmware image."""
from contextlib import redirect_stdout
from dataclasses import asdict, replace
from io import StringIO
import json
import struct
import unittest
from unittest.mock import patch

import sequence   # finds the tools
import board
from charging_tree import render
from memory_map import check_board, inventory, main, soc_tree, stock_inventory, summary
from tree import board_tree


def cells(*values):
    return struct.pack(f">{len(values)}I", *values)


def wide(*values):
    return struct.pack(f">{len(values)}Q", *values)


def bus(address=2, size=2):
    return {"#address-cells": cells(address), "#size-cells": cells(size)}


def memory(reg, name="memory"):
    return name, {"device_type": b"memory\0", "reg": reg}, []


def blob(*regions, nodes=(), widths=(2, 2), parent=None, reservations=()):
    props = bus(*widths)
    reserved = ("reserved-memory", {**props, "ranges": b""} if parent is None else parent, regions)
    raw = render(("", props, [*nodes, reserved]))
    # Insert the FDT header reservations before the existing zero terminator.
    extra = b"".join(wide(base, size) for base, size in reservations)
    header = list(struct.unpack_from(">10I", raw))
    for i in (1, 2, 3):
        header[i] += len(extra)
    return cells(*header) + extra + raw[40:]


def apps(base, size, ranges=b""):
    controller = ("apps-smmu@1000", {"compatible": b"qcom,qsmmu-v500\0", "#iommu-cells": cells(2),
                                     "reg": wide(base, size)}, [])
    return "soc", {**bus(), "ranges": ranges}, [controller]


class MemoryMap(unittest.TestCase):
    def test_banks_and_fixed_ranges(self):
        high = 1 << 34
        ram = memory(wide(0, 0x8000, high, 0x40000))
        disabled = ("memory@2", {"device_type": b"memory\0", "reg": wide(2, 8), "status": b"disabled\0"}, [])
        log = ("logs", {"reg": wide(high + 0x1000, 0x800, high + 0x2000, 0x2000), "no-map": b"",
                        "alignment": wide(0x1000), "size": wide(123), "compatible": b"ramoops\0",
                        "phandle": cells(8)}, [])
        user = ("writer", {"memory-region": cells(8)}, [])
        off = ("off", {"status": b"disabled\0", "reg": wide(high, 0x40000)}, [])
        found = inventory(blob(log, off, nodes=[ram, disabled, user], reservations=[(0, 0x4000)]))
        self.assertEqual([(r.base, r.end) for r in found.memory], [(0, 0x8000), (high, high + 0x40000)])
        header, first, second = found.fixed
        self.assertEqual((header.source, header.base, header.size), ("/memreserve/[0]", 0, 0x4000))
        self.assertEqual((first.alignment, first.observed_alignment), (0x1000, 0x800))
        self.assertEqual((first.users, first.flags), (("/writer",), ("no-map",)))
        self.assertIn("crash log", first.purpose)
        self.assertEqual((second.source, second.end), ("/reserved-memory/logs:reg[1]", high + 0x4000))
        self.assertFalse(found.dynamic or found.unknown or found.fully_reserved)
        self.assertEqual(summary(found)["fixed_with_partial_pages"], 2)

    def test_placeholders_and_fully_reserved_memory(self):
        ram, special = memory(wide(0, 0)), memory(wide(0x2000, 0x4000), "memory@2000")
        reserved = ("cache", {"reg": wide(0x1000, 0x3000, 0x4000, 0x2000)}, [])
        found = inventory(blob(reserved, ("pending", {}, []), nodes=[ram, special]))
        self.assertEqual(len(found.memory), 1)
        self.assertEqual(found.fully_reserved, {"/memory@2000:reg[0]": tuple(r.source for r in found.fixed)})
        self.assertEqual(set(found.unknown), {"/memory:reg[0]", "/reserved-memory/pending"})
        self.assertEqual(summary(found)["fully_reserved_memory_ranges"], 1)
        self.assertIn("/memory", inventory(blob(reserved, nodes=[special])).unknown)
        no_reg = ("memory", {"device_type": b"memory\0"}, [])
        self.assertIn("/memory", inventory(blob(nodes=[no_reg])).unknown)
        self.assertEqual(set(inventory(render(("", bus(), []))).unknown), {"/memory", "/reserved-memory"})

    def test_dynamic_requests_are_never_placed(self):
        pool = ("pool", {"size": cells(0x1000), "alignment": cells(0x2000), "reusable": b"",
                         "compatible": b"shared-dma-pool\0", "linux,cma-default": b"",
                         "alloc-ranges": cells(0x1001, 0x1000, 0x1fff, 0x1001)}, [])
        other = ("second", {"size": cells(0x800)}, [])
        found = inventory(blob(pool, other, widths=(1, 1), nodes=[memory(cells(0x1000, 0x8000))]))
        first, second = found.dynamic
        self.assertEqual(first.alloc_ranges, ((0x1001, 0x1000), (0x1fff, 0x1001)))
        self.assertEqual((first.base, first.end, first.size, first.alignment), (None, None, 0x1000, 0x2000))
        self.assertEqual(first.flags, ("reusable", "linux,cma-default"))
        self.assertEqual((second.alignment, second.observed_alignment, second.alloc_ranges), (None, None, ()))
        self.assertEqual(set(found.unknown), {first.source, second.source})
        self.assertFalse(found.fixed)
        self.assertEqual(summary(found)["requested_bytes"], 0x1800)

    def test_mixed_cell_widths_and_address_limits(self):
        high = 1 << 64
        found = inventory(blob(("top", {"reg": wide(high - 32) + cells(32)}, []), widths=(2, 1),
                               nodes=[memory(wide(1 << 36) + cells(128))]))
        self.assertEqual(found.fixed[0].end, high)
        self.assertEqual(found.memory[0].base, 1 << 36)
        for raw in (blob(nodes=[memory(wide(high - 32, 33))]),
                    blob(("edge", {"reg": cells(0xffffffff, 2)}, []), widths=(1, 1)),
                    blob(("pool", {"size": wide(4), "alloc-ranges": wide(high - 2, 8)}, [])),
                    blob(reservations=[(high - 2, 3)])):
            with self.subTest(raw=raw[:24]), self.assertRaisesRegex(ValueError, "overflows"):
                inventory(raw)

    def test_invalid_reservations(self):
        for props in ({"reg": b""}, {"reg": cells(0, 0, 1)}, {"reg": wide(0x4000, 0)},
                      {"reg": wide(0x1020, 4), "alignment": wide(0x1000)},
                      {"size": wide(0)}, {"size": cells(2)}, {"size": wide(4), "alignment": cells(4)},
                      {"size": wide(4), "alignment": wide(3)}, {"size": wide(4), "alignment": wide(0)},
                      {"size": wide(4), "alloc-ranges": b""}, {"size": wide(4), "alloc-ranges": wide(1)},
                      {"size": wide(4), "alloc-ranges": wide(1, 0, 4, 4)},
                      {"size": wide(4), "alignment": wide(8), "alloc-ranges": wide(1, 10)},
                      {"size": wide(1), "no-map": b"", "reusable": b""},
                      {"size": wide(1), "no-map": cells(1)}):
            with self.subTest(props=props), self.assertRaises(ValueError):
                inventory(blob(("bad", props, [])))

    def test_invalid_tree_shape(self):
        for raw in (blob(widths=(0, 1)), blob(widths=(2, 3)), blob(parent=bus()),
                    blob(parent={**bus(1, 1), "ranges": b""}), blob(parent={**bus(), "ranges": cells(0)}),
                    blob(nodes=[memory(wide(1, 0))]), blob(nodes=[memory(b"\0")]),
                    blob(("huge", {"size": wide((1 << 32) + 1)}, []), widths=(1, 2)),
                    blob(nodes=[("missing", {"memory-region": cells(77)}, [])]),
                    blob(("nested", {}, [("child", {"reg": wide(1, 2)}, [])]))):
            with self.subTest(raw=raw[:24]), self.assertRaises(ValueError):
                inventory(raw)

    def test_reservation_block_boundaries(self):
        raw = blob(reservations=[(8, 8)])
        for broken in (raw[:39], raw[:-1], bytes(4) + raw[4:], raw[:16] + cells(41) + raw[20:],
                       raw[:16] + cells(72) + raw[20:], raw[:56] + wide(16, 8) + raw[72:],
                       blob(reservations=[(8, 0)])):
            with self.subTest(length=len(broken)), self.assertRaises(ValueError):
                inventory(broken)
        # Each word of the header that places a block. A table read from the wrong place looks like memory.
        words = struct.unpack_from(">10I", raw)
        for at, value in ((1, len(raw) + 4), (2, words[2] + 2), (2, 56), (3, words[3] - 4), (3, len(raw)),
                          (4, 32), (4, 44), (4, words[2]), (8, words[8] + 4), (9, words[9] + 4)):
            broken = raw[:4 * at] + cells(value) + raw[4 * at + 4:]
            with self.subTest(word=at, value=value), self.assertRaisesRegex(ValueError, "reservation|block boundaries"):
                inventory(broken)

    def test_disabled_parent(self):
        off = {**bus(), "ranges": b"", "status": b"disabled\0"}
        found = inventory(blob(("log", {"reg": wide(0x1000, 0x1000)}, []), parent=off))
        self.assertEqual((found.fixed, set(found.unknown)), ([], {"/memory", "/reserved-memory"}))

    def test_overlaps_in_each_physical_address_space(self):
        left = ("first", {"reg": wide(0x8000, 0x200)}, [])
        right = ("second", {"reg": wide(0x81ff, 2)}, [])
        for raw in (blob(left, right), blob(left, reservations=[(0x7fff, 2)]),
                    blob(nodes=[memory(wide(0x8000, 0x2000, 0x9000, 1))]),
                    blob(left, nodes=[apps(0x8000, 1)]), blob(nodes=[memory(wide(0, 0x9000)), apps(0x8000, 1)])):
            with self.subTest(raw=raw[:24]), self.assertRaisesRegex(ValueError, "overlaps"):
                inventory(raw)
        inventory(blob(left, reservations=[(0x7fff, 1)]))

    def test_iova_is_separate_from_physical_memory(self):
        target = ("dma", {"phandle": cells(7)}, [])
        bus_node = ("bridge", bus(1, 1), [target])
        io = ("virtual", {"iommu-addresses": cells(7, 0x100, 4, 7, 0x800, 4)}, [])
        both = ("mapped", {"iommu-addresses": cells(7, 0x900, 8), "reg": wide(0x100, 8)}, [])
        found = inventory(blob(io, both, nodes=[bus_node]))
        self.assertEqual([r.base for r in found.iova], [0x100, 0x800, 0x900])
        self.assertEqual(found.iova[0].users, ("/bridge/dma",))
        self.assertEqual((len(found.fixed), len(found.dynamic)), (1, 0))
        self.assertNotIn("/reserved-memory/virtual", found.unknown)
        for raw, reason in ((b"", "empty"), (cells(7, 0), "short"), (cells(7, 0, 4, 7, 8), "short"),
                            (cells(8, 1, 1), "target"), (cells(7, 0, 0), "zero size"),
                            (cells(7, 0xffffffff, 2), "IOVA overflows")):
            with self.subTest(raw=raw), self.assertRaisesRegex(ValueError, reason):
                inventory(blob(("bad", {"iommu-addresses": raw}, []), nodes=[bus_node]))

    def test_smmu_uses_physical_address(self):
        translated = apps(0x1000, 0x100, wide(0x1000, 1 << 35, 0x100))
        found = inventory(blob(nodes=[translated]))
        self.assertEqual((found.apps_smmu.base, found.apps_smmu.size), (1 << 35, 0x100))
        with self.assertRaisesRegex(ValueError, "translation"):
            inventory(blob(nodes=[apps(0x1000, 0x101, wide(0x1000, 1 << 35, 0x100))]))

    def test_only_the_apps_smmu(self):
        name, props, (controller,) = apps(0x1000, 0x100)
        path, settings, _ = controller
        other = ("apps-smmu@8000", {**settings, "reg": wide(0x8000, 0x100)}, [])
        for nodes, reason in (([(name, props, [controller, other])], "multiple"),
                              ([("gpu", props, [controller])], "unexpected"), ([controller], "unexpected"),
                              ([(name, props, [(path, {**settings, "compatible": b"qcom,adreno-smmu\0"}, [])])],
                               "unexpected"),
                              ([(name, props, [(path, {**settings, "#iommu-cells": cells(1)}, [])])], "unexpected"),
                              ([(name, props, [(path, {**settings, "reg": wide(0x1000, 0x100, 0x2000, 0x100)}, [])])],
                               "one register window")):
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                inventory(blob(nodes=[*nodes, *([] if nodes[0][0] == "soc" else [("soc", props, [])])]))
        gpu = ("kgsl-smmu@1000", settings, [])
        self.assertIsNone(inventory(blob(nodes=[(name, props, [gpu])])).apps_smmu)

    def test_public_summary_omits_details(self):
        found = inventory(blob(("local", {"size": wide(20)}, []), nodes=[("chosen", {"bootargs": b"secret\0"}, [])]))
        self.assertNotIn("secret", json.dumps(asdict(found)))
        self.assertNotIn("local", json.dumps(summary(found)))
        self.assertIn("local", json.dumps(asdict(found)))
        with self.assertRaisesRegex(ValueError, "expected the merged FDT"):
            stock_inventory(blob())
        # Ranges and paths are printed on request only.
        for options, keys in (([], {"summary"}), (["--details"], {"summary", "inventory"})):
            with patch("sys.argv", ["memory_map.py", __file__, *options]), redirect_stdout(StringIO()) as output:
                with patch("memory_map.stock_inventory", return_value=found):
                    main()
            self.assertEqual(json.loads(output.getvalue()).keys(), keys)


class BoardFacts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.device, cls.soc, cls.generated = board_tree(), soc_tree(), board.OUTPUT.read_bytes()
        # Synthetic stock inputs contain just the public windows and reserved areas.
        # Board descriptions leave them disabled.
        def copy(node):
            props = {k: v for k, v in node.properties.items() if k in ("reg", "compatible", "#iommu-cells")}
            return node.name, props, []
        cls.path, = [p for p in cls.soc.nodes if p.startswith("/soc/apps-smmu@")]
        soc = ("soc", {**bus(), "ranges": b""}, [copy(cls.soc[cls.path])])
        shared = [copy(n) for n in cls.device["/reserved-memory"].children]
        cls.stock = inventory(blob(*shared, nodes=[soc]))

    def test_public_windows(self):
        check_board(self.stock, self.device, self.soc, self.generated)
        with self.assertRaisesRegex(ValueError, "BoardData.inc"):
            check_board(self.stock, self.device, self.soc, self.generated + b" ")

    def test_smmu_drift(self):
        window = self.stock.apps_smmu
        for changed in (None, replace(window, size=window.size // 2), replace(window, base=window.base + 0x1000)):
            with self.subTest(changed=changed), self.assertRaisesRegex(ValueError, "APPS SMMU"):
                check_board(replace(self.stock, apps_smmu=changed), self.device, self.soc, self.generated)
        for tree in (self.device, self.soc):
            with patch.dict(tree[self.path].properties, reg=wide(window.base + 0x1000, window.size)):
                with self.assertRaisesRegex(ValueError, "APPS SMMU"):
                    check_board(self.stock, self.device, self.soc, self.generated)

    def test_shared_region_drift(self):
        for i, row in enumerate(self.stock.fixed):
            name = row.compatible[0] if row.compatible else row.source.rsplit("/", 1)[1].removesuffix(":reg[0]")
            changed = list(self.stock.fixed)
            changed[i] = replace(row, size=row.size - 1)
            with self.subTest(source=row.source), self.assertRaisesRegex(ValueError, name):
                check_board(replace(self.stock, fixed=changed), self.device, self.soc, self.generated)
            for changed in (self.stock.fixed[:i] + self.stock.fixed[i + 1:], [*self.stock.fixed, row],
                            [replace(r, source="/reserved-memory/moved:reg[0]") if r is row else r
                             for r in self.stock.fixed]):
                with self.subTest(source=row.source), self.assertRaisesRegex(ValueError, name):
                    check_board(replace(self.stock, fixed=changed), self.device, self.soc, self.generated)

    def test_driver_windows(self):
        """The slots of the driver's table are checked on their own, also if the table matches the tree."""
        rows = board.tables(self.device)
        for slot, reason in ((4, "MDR_SMMU_WINDOW"), (9, "qcom,cmd-db"), (10, "qcom,smem")):
            windows = list(rows["POWER_WINDOWS"])
            windows[slot] = windows[slot - 1]
            changed = {**rows, "POWER_WINDOWS": windows}
            with self.subTest(slot=slot), patch.object(board, "tables", return_value=changed):
                with self.assertRaisesRegex(ValueError, reason):
                    check_board(self.stock, self.device, self.soc, board.render(changed).encode())


if __name__ == "__main__":
    unittest.main()
