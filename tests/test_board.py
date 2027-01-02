# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Check the tables that tools/board.py makes from the device tree, and that it refuses one the drivers cannot use."""
import struct
import unittest

import sequence   # finds the tools
import board
from tree import BOARD_DTS, Tree, compile_dts
from unixnu.devicetree import hardware_properties
from unixnu.util import Error

WRAPPER = "/soc/geniqup@1ac0000"
MAIN_BUS, REAR_BUS = WRAPPER + "/spi@1a80000", WRAPPER + "/spi@1a84000"
MAIN, REAR = MAIN_BUS + "/goodix_gt9926@0", REAR_BUS + "/goodix_gt9615v@0"
RPMH = "/soc/rsc@18900000/drv@2"
RADIO = "/soc/qcom,cnss-fig@b0000000"
AVDD, REAR_AVDD, REAR_IOVDD = "/soc/touch_avdd_vreg", "/soc/touch_avdd_vreg_second", "/soc/touch_iovdd_vreg_second"
REAR_AVDD_PIN = "/soc/arbiter@c400000/spmi@c426000/pmh0110@3/pinctrl@8800/touch-avdd-second-on"
PANELS = [f"/soc/qcom,mdss_mdp@0/qcom,mdss_dsi_madrid_42_{name}_dsc_cmd" for name in ("02_0a_prim", "06_0a_sec")]


def cells(*values):
    return struct.pack(f">{len(values)}I", *values)


def argument(index, value):
    """Change one number of a property and keep the others."""
    return lambda old: old[:4 * index] + cells(value) + old[4 * index + 4:]


class Board(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.blob = compile_dts(BOARD_DTS)

    def tree(self, path=None, key=None, value=None):
        """The device tree, with one property changed by a function, replaced or, for None, removed."""
        tree = Tree(self.blob)
        if path:
            properties = tree[path].properties
            new = value(properties[key]) if callable(value) else value
            self.assertNotEqual(properties.get(key), new)
            if new is None:
                del properties[key]
            else:
                properties[key] = new
        return tree

    def refused(self, *changes):
        for path, key, value in changes:
            tree = self.tree(path, key, value)
            used = tree[path].properties.get(key)
            with self.subTest(path=path, key=key, value=used), self.assertRaises((ValueError, Error)):
                board.tables(tree)

    def test_current(self):
        """The committed tables are those of the device tree."""
        self.assertEqual(board.OUTPUT.read_bytes().decode(), board.render(board.tables(self.tree())))

    def test_tables(self):
        found = board.tables(self.tree())
        self.assertEqual(found["TOUCH_GPIOS"], [66, 158, 223, 221, 174])
        rails, levels, switches = ({name: tuple(row) for name, *row in found[kind]}
                                   for kind in ("RAILS", "ARCS", "SWITCHES"))
        self.assertEqual((len(rails), len(levels), len(switches)), (36, 11, 18))
        self.assertEqual(rails["L10B"], ('"L10B_E0"', 1800000, 1800000, "ART_PMIC7_LDO", 3))
        self.assertEqual(rails["S1J"], ('"S1J_E1"', 400000, 1000000, "ART_PLAIN", 5))
        # The narrowest range of several regulators of one resource
        self.assertEqual((levels["CX"], levels["MX"]), (('"cx.lvl"', 48, 65535), ('"mx.lvl"', 16, 65535)))
        self.assertEqual([switches[name] for name in ("TOUCH_AVDD", "TOUCH_AVDD_SECOND", "TOUCH_IOVDD_SECOND",
                                                      "WLAN_EN", "BT_EN")],
                         [(0, 159, 0, 0), (3, 9, 2, 1), (0, 172, 0, 0), (41, 8, 1, 1), (41, 5, 1, 1)])

    def test_changed_supplies(self):
        """Anything that the driver cannot handle is an error."""
        ldo, arc = RPMH + "/rpmh-regulator-l10b-e0", RPMH + "/rpmh-regulator-cxlvl"
        rail = ldo + "/regulator-pmh0101-l10"
        tree = self.tree()
        bluetooth = tree[RADIO].properties["qcom,bt-en-gpio"]
        bank = cells(tree["/soc/pinctrl@f000000"].scalar("phandle"))
        self.refused(
            (AVDD, "enable-active-high", None), (AVDD, "gpio", argument(2, 1)), (AVDD, "gpio", argument(1, 226)),
            (ldo, "qcom,resource-name", b"L10B_E2\0"), (ldo, "qcom,regulator-type", b"pmic8-ldo\0"),
            (ldo, "qcom,supported-modes", None), (rail, "regulator-max-microvolt", cells(5000000)),
            (rail, "regulator-min-microvolt", cells(1800500)), (rail, "qcom,init-mode", cells(5)),
            (arc, "qcom,resource-name", b"cx\0"), (arc, "compatible", b"qcom,rpmh-vrm-regulator\0"),
            (REAR_AVDD, "enable-active-high", None), (REAR_AVDD, "gpio", argument(2, 1)),
            (REAR_AVDD, "gpio", argument(1, 19)), (REAR_AVDD, "pinctrl-0", None),
            (REAR_AVDD_PIN, "qcom,drive-strength", None),
            (REAR_IOVDD, "enable-active-high", None), (REAR_IOVDD, "compatible", b"regulator-gpio\0"),
            (REAR_IOVDD, "gpio", argument(2, 1)), (REAR_IOVDD, "gpio", argument(1, 159)),
            (RADIO, "wlan-en-gpio", argument(2, 1)), (RADIO, "wlan-en-gpio", bluetooth),
            (RADIO, "qcom,bt-en-gpio", bank + cells(5, 0)))

    def test_changed_touch(self):
        """A pin of a touch controller has no other user, also not the bus of the controller."""
        self.refused(
            (MAIN, "goodix,tpsync-gpio", argument(1, 66)), (MAIN, "goodix,reset-gpio", argument(1, 158)),
            (MAIN, "goodix,reset-gpio", argument(1, 159)), (MAIN, "goodix,reset-gpio", argument(2, 1)),
            (REAR, "goodix,reset-gpio", argument(1, 174)), (REAR, "goodix,irq-gpio", argument(1, 28)),
            (MAIN, "compatible", b"goodix,gt9916r\0"), (MAIN, "goodix,max-x", cells(1200)), (MAIN, "panel", None),
            (MAIN, "xiaomi,product", b"9926N123\0"), (REAR, "xiaomi,product", None),
            (MAIN, "xiaomi,version", bytes(3)))

    def test_changed_panels(self):
        """The modes of a panel differ in their rate only, and its link is fast enough for the highest one."""
        width, rate = "qcom,mdss-dsi-panel-width", "qcom,mdss-dsi-panel-framerate"
        for connector, path in enumerate(PANELS):
            tree = self.tree()
            timings = [tree.path(timing) for timing in board.timings(tree[path])]
            self.assertEqual([tree[timing].scalar(rate) for timing in timings], [120, 90, 60, 30, 24])
            number = "qcom,dsi-ctrl-num" if path == PANELS[0] else "qcom,dsi-sec-ctrl-num"
            self.refused(
                (path, "qcom,mdss-dsi-panel-type", b"dsi_video_mode\0"), (path, number, cells(1 - connector)),
                (path, "qcom,mdss-dsi-lane-0-state", None), (timings[0], rate, cells(60)),
                (timings[0], rate, cells(121)), (timings[4], rate, cells(0)), (timings[1], width, cells(600)),
                (timings[4], "cell-index", cells(3)), (timings[4], "cell-index", cells(5)),
                (timings[2], "qcom,mdss-dsi-v-front-porch", None))
            for key, value in (("dsi-panel-clockrate", 600000000), ("dsi-panel-clockrate", 300000000),
                               ("mdp-transfer-time-us", 3000), ("mdp-transfer-time-us", 8334),
                               ("dsc-slice-width", 302), ("dsc-slice-height", 15), ("dsc-slice-per-pkt", 3),
                               ("dsc-bit-per-pixel", 10), ("dsc-bit-per-component", 8)):
                if (path, value) == (PANELS[1], 600000000):
                    continue   # enough for the small screen
                tree = self.tree()
                for timing in timings:
                    tree[timing].properties["qcom,mdss-" + key] = cells(value)
                with self.subTest(path=path, key=key, value=value), self.assertRaises(ValueError):
                    board.tables(tree)

    def test_changed_links(self):
        """The settings for USB belong to registers that the kit knows."""
        self.refused(("/soc/phy@fe8000", "qcom,usb3-phy-eye-seq", argument(0, 0x1f34)),
                     (board.REPEATER, "qcom,param-override-seq", argument(0, 256)),
                     (board.REPEATER, "qcom,param-override-seq", argument(1, 0x51)),
                     (board.CHIPS[0], "spk-sw-gpio", argument(1, 142)))

    def test_windows(self):
        self.assertEqual([[int(value, 16) for value in row] for row in board.windows(self.tree())], [
            [0x18920000, 0x10000], [0xc400000, 0x900000], [0x100000, 0x1f4200], [0xf000000, 0x222000],
            [0x2e00000, 0x100000], [0x1ac0000, 0x2000], [0x1a80000, 0x4000], [0x1a84000, 0x4000],
            [0xa94000, 0x4000], [0x81c60000, 0x20000], [0x82700000, 0x400000], [0x3ad3000, 0x20000],
            [0x1106000, 0x1000], [0xc300000, 0x400]])
        self.refused((MAIN_BUS, "reg", cells(0, 0x1a82000, 0, 0x4000)),
                     (MAIN_BUS, "reg", cells(1, 0x1a80000, 0, 0x4000)),
                     (MAIN_BUS, "reg", cells(0, 0x1a80010, 0, 0x3ff0)), (MAIN_BUS, "reg", b""),
                     ("/peripherals", "compatible", b"xiaomi,madrid\0"))

    def test_disabled(self):
        """The kernel does not get a device to start from."""
        tree = self.tree()
        for name in ("peripherals", "charger"):
            node = tree["/" + name]
            self.assertFalse(node.enabled())
            self.assertEqual(node.strings("unixnu,adt-name"), ["madrid-" + name])
            # Only its name reaches the kernel. The addresses are compiled in.
            self.assertEqual(hardware_properties(node, {}), [("compatible", f"xiaomi,madrid-{name}\0".encode())])
            self.refused(("/" + name, "status", b"okay\0"))
        enabled = {path for path, node in tree.nodes.items() if node.enabled() and not path.startswith("/cpus")}
        self.assertEqual(enabled, {"/", "/psci", "/timer", "/soc", "/soc/interrupt-controller@17000000"})
    def test_charge_pump(self):
        key = "xiaomi,allow-charge-pump"
        self.assertEqual([board.tables(tree)["CHARGE_PUMP"] for tree in (self.tree(), self.tree("/charger", key, b""))],
                         [0, 1])
        self.refused(("/charger", key, bytes(4)))

    def test_captures(self):
        key = "xiaomi,confirmed-capture"
        self.assertEqual(board.touch_captures(self.tree()), [[0, 0, 0], [0, 0, 0]])
        self.assertEqual(board.touch_captures(self.tree(REAR, key, cells(0x10308, 270, 1))),
                         [[0, 0, 0], [0x10308, 270, 1]])
        self.refused(*((path, key, cells(*values)) for path, values in (
            (MAIN, (0x10308, 90, 1)), (MAIN, (0, 0, 1)), (MAIN, (0x10308, 0)), (MAIN, ()), (REAR, (0x10308, 0, 1)),
            (REAR, (0x10308, 90, 256)), (MAIN, (0xffffffff, 0, 1)))))

    def test_references(self):
        """A reference that leads nowhere or lacks a number is an error, and an empty one is not."""
        phy = "/soc/phy@fe3000"
        tree = self.tree()
        gcc = tree["/soc/clock-controller@100000"]
        handle = gcc.scalar("phandle")
        for raw, rows in ((cells(handle, 7, 0, handle, 8), [(gcc, (7,)), (None, ()), (gcc, (8,))]), (b"", [])):
            tree[phy].properties["clocks"] = raw
            self.assertEqual(tree.references(tree[phy], "clocks"), rows)
        for raw in (cells(handle), cells(0xfff0), cells(handle, 7, handle)):
            tree[phy].properties["clocks"] = raw
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                tree.references(tree[phy], "clocks")


if __name__ == "__main__":
    unittest.main()
