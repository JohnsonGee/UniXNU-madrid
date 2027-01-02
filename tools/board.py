#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Make package/board/BoardData.inc from dts/madrid.dts.

usage: board.py [--write]

Without --write it fails if the file differs from the device tree.
"""
import argparse
import re
import sys

from tree import ROOT, board_tree, registers, require

OUTPUT = ROOT / "package/board/BoardData.inc"
HEADER = """// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Written by tools/board.py from dts/madrid.dts. Do not edit.
"""
RSC, ARBITER, TLMM = "/soc/rsc@18900000", "/soc/arbiter@c400000", "/soc/pinctrl@f000000"
TOUCH_WRAPPER = "/soc/geniqup@1ac0000"
# The main screen comes first. Its controller also has a line that follows the refresh of the panel.
TOUCH = [(f"{TOUCH_WRAPPER}/spi@1a80000", "goodix_gt9926@0", ("reset", "irq", "tpsync")),
         (f"{TOUCH_WRAPPER}/spi@1a84000", "goodix_gt9615v@0", ("reset", "irq"))]
CHARGER_BUS, AMPLIFIERS = "/soc/geniqup@ac0000/i2c@a94000", "/soc/geniqup@ac0000/i2c@a8c000"
# Three amplifiers in the order of their addresses and the haptic motor, as in board/Board.h
CHIPS = [*(f"{AMPLIFIERS}/tfa98xx_{i + 1}@{0x34 + i:x}" for i in range(3)),
         "/soc/geniqup@8c0000/i2c@890000/haptic_hv@5A"]
RADIO, BLUETOOTH = "/soc/qcom,cnss-fig@b0000000", "/soc/bt_fig"
REPEATER = f"{ARBITER}/spmi@c437000/qcom,pmih010x@7/eusb2-repeater@fd00"
TUNES, EYES = list(range(0x50, 0x5c)), [0x1f38, 0x1f6c]   # registers that ArtLinks/Usb.h sets from the tables

# Regulators of ArtPower/Rpmh.h by their type in the tree. A plain one has no modes to choose from.
FAMILIES = {"pmic5-bob": "ART_BOB", "pmic7-ldo": "ART_PMIC7_LDO", "pmic5-ldo": "ART_PMIC5_LDO",
            "pmic7-ftsmps": "ART_FTSMPS"}
MODE_NONE = 5
HIGHEST_UV = 4000000   # of the boost converters, which give the highest voltage on the board
TLMM_PINS, PMIC_PINS, SECOND_BUS = 226, 18, 32   # from ArtCore/Tlmm.h and ArtPower/Spmi.h
LANES, MODES, LINE_EXTRA = 4, 5, 8   # DSI lanes, rates of a panel, bytes around a line: header, command and checksum


def node_names(tree):
    """The kernel finds its two nodes by name, and must not find them until they are enabled on purpose."""
    for name in ("peripherals", "charger"):
        node = tree["/" + name]
        require(node.strings("compatible") == [f"xiaomi,madrid-{name}"] and not node.enabled() and
                node.strings("unixnu,adt-name") == [f"madrid-{name}"], f"/{name} has another name or is enabled")


def pin(tree, node, key):
    """Bank and number of an output or input. The bank is 0 for the SoC or the address of a PMIC."""
    bank, (number, flags) = tree.reference(node, key)
    require(key.endswith("irq-gpio") or not flags, f"{node.name}: {key} is not active high")
    if bank is tree[TLMM]:
        require(number < TLMM_PINS, f"{node.name}: {key} is not a GPIO")
        return 0, number
    path, slave = tree.path(bank), bank.parent.cells("reg")[0]
    require(path.startswith(ARBITER) and 0 < slave < SECOND_BUS and 0 < number <= PMIC_PINS, f"{node.name}: {key}")
    return slave + SECOND_BUS * ("/spmi@c437000/" in path), number
def block(tree, path):
    """Address and size of a node with one range of registers."""
    found = registers(tree[path])
    require(len(found) == 1, f"{path}: registers")
    return found[0]


def soc_pin(tree, node, key):
    bank, number = pin(tree, node, key)
    require(not bank, f"{node.name}: {key} belongs to a PMIC")
    return number


def timings(panel):
    """The modes of a panel in the order of their numbers."""
    found = sorted((child for group in panel.children for child in group.children),
                   key=lambda timing: timing.scalar("cell-index"))
    require([timing.scalar("cell-index") for timing in found] == list(range(MODES)), f"{panel.name}: number of modes")
    return found


def screens(tree):
    rows = []
    for bus, name, _ in TOUCH:
        node = tree[f"{bus}/{name}"]
        panel, _ = tree.reference(node, "panel")
        timing = timings(panel)[0]
        chip = re.fullmatch(r"goodix,gt(\d{4})", *node.strings("compatible"))
        require(chip, f"{name} is another controller")
        size = [timing.scalar(f"qcom,mdss-dsi-panel-{side}") for side in ("width", "height")]
        raw = [node.scalar(f"goodix,max-{axis}") for axis in "xy"]
        require(sorted(size) == sorted(raw), f"{name} does not fit its panel")
        rows.append([block(tree, bus)[0], node.scalar("spi-max-frequency"), int(chip[1]), *size, *raw,
                     *(soc_pin(tree, node, f"goodix,{line}-gpio") for line in ("irq", "reset")),
                     *(panel.scalar(f"qcom,mdss-pan-physical-{side}-dimension") for side in ("width", "height"))])
    return rows


def panels(tree):
    """Link, timing and refresh rates of each panel. A panel keeps the picture and takes whole compressed frames."""
    rows = []
    for index, (bus, name, _) in enumerate(TOUCH):
        panel, _ = tree.reference(tree[f"{bus}/{name}"], "panel")
        found, wrong = timings(panel), f"{panel.name}: "
        # The modes only differ in their rate, so a change of the rate never resizes a frame.
        shape = [{key: value for key, value in timing.properties.items()
                  if key not in ("phandle", "cell-index", "qcom,mdss-dsi-panel-framerate")} for timing in found]
        require(all(other == shape[0] for other in shape), wrong + "modes of another shape")
        first = found[0]
        width, height, clock, sent = (first.scalar(f"qcom,mdss-{key}") for key in (
            "dsi-panel-width", "dsi-panel-height", "dsi-panel-clockrate", "mdp-transfer-time-us"))
        across, down = ([first.scalar(f"qcom,mdss-dsi-{axis}-{part}") for part in (
            "front-porch", "back-porch", "pulse-width")] for axis in "hv")
        slices = [first.scalar(f"qcom,mdss-dsc-slice-{key}") for key in ("width", "height", "per-pkt")]
        rates = [timing.scalar("qcom,mdss-dsi-panel-framerate") for timing in found]
        link, = (panel.scalar(key) for key in panel.properties if re.fullmatch("qcom,dsi-(sec-)?ctrl-num", key))
        lanes = [f"qcom,mdss-dsi-lane-{i}-state" in panel.properties for i in range(LANES)]
        count = lanes.count(True)
        require(panel.strings("qcom,mdss-dsi-panel-type") == ["dsi_cmd_mode"] and link == index and
                count and lanes == sorted(lanes, reverse=True), wrong + "link")
        # One byte for each pixel of 30 bits
        require(first.strings("qcom,compression-mode") == ["dsc"] and first.scalar("qcom,mdss-dsc-bit-per-pixel") == 8
                and first.scalar("qcom,mdss-dsc-bit-per-component") == 10, wrong + "compression")
        require(slices[0] * slices[2] == width and height % slices[1] == 0, wrong + "slices do not fill the panel")
        require(rates == sorted(set(rates), reverse=True) and 0 < rates[-1] and rates[0] <= 120, wrong + "rates")
        # A frame has to cross the link in the time that is set for it, and that before the next one is due.
        needed = (width + LINE_EXTRA) * height * 8 * 1000000 / (count * clock)
        require(needed < sent < 1000000 / rates[0], wrong + "a frame takes too long")
        rows.append([link, count, clock, sent, first.scalar("qcom,mdss-dsc-version"), *slices,
                     *(f"{{{', '.join(map(str, part))}}}" for part in (across, down, rates))])
    return rows


def touch_pins(tree):
    return [soc_pin(tree, tree[f"{bus}/{name}"], f"goodix,{line}-gpio") for bus, name, lines in TOUCH for line in lines]


def touch_captures(tree):
    """What a capture on a phone confirmed: the address of the touch frames, the rotation and the sensor.

    The property xiaomi,confirmed-capture holds the three numbers. Without it a controller stays off."""
    rows, key = [], "xiaomi,confirmed-capture"
    for bus, name, _ in TOUCH:
        node, values = tree[f"{bus}/{name}"], [0, 0, 0]
        if key in node.properties:
            values = node.cells(key)
            turns = (0,) if node.scalar("goodix,max-x") < node.scalar("goodix,max-y") else (90, 270)
            require(len(values) == 3 and 0 < values[0] < 0xffffff00 and values[1] in turns and values[2] < 256,
                    f"{name}: impossible capture")
        rows.append(values)
    return rows


def touch_identities(tree):
    """Product and version that each controller has to report."""
    rows = []
    for bus, name, _ in TOUCH:
        node = tree[f"{bus}/{name}"]
        product, version = node.strings("xiaomi,product"), node.properties.get("xiaomi,version", b"")
        require(len(product) == 1 and re.fullmatch(r"\w{1,7}", product[0]) and len(version) == 4, f"{name}: identity")
        rows.append([f'"{product[0]}"', f"{{{', '.join(map(str, version))}}}"])
    return rows


def chips(tree):
    rows = []
    for path in CHIPS:
        node = tree[path]
        speaker = soc_pin(tree, node, "spk-sw-gpio") if "spk-sw-gpio" in node.properties else 0
        rows.append([node.scalar("reg"), soc_pin(tree, node, "reset-gpio"), speaker])
    return rows


def resources(tree, kind, pattern):
    """Regulators behind the power controller by the name of their resource, with the nodes of their limits."""
    rows = {}
    for node in tree.nodes.values():
        if "qcom,resource-name" not in node.properties:
            continue
        name, = node.strings("qcom,resource-name")
        if node.strings("compatible") == [f"qcom,rpmh-{kind}-regulator"]:
            require(re.fullmatch(pattern, name) and name not in rows and node.children, f"resource {name}")
            rows[name] = node
    return dict(sorted(rows.items()))


def limits(node):
    """The range that every user of a resource allows."""
    least = max(child.scalar("regulator-min-microvolt") for child in node.children)
    most = min(child.scalar("regulator-max-microvolt") for child in node.children)
    require(least <= most, f"{node.name}: no common range")
    return least, most


def rails(tree):
    """Voltage rails: name, resource, range in uV, family and the mode for full load."""
    rows = []
    for name, node in resources(tree, "vrm", r"[BLS]\d+[A-Z]_E[01]").items():
        least, most = limits(node)
        require(0 < least and most <= HIGHEST_UV and not least % 1000 and not most % 1000, f"{name}: voltage")
        kind = node.strings("qcom,regulator-type")
        require(not kind or kind[0] in FAMILIES, f"{name}: unknown regulator {kind}")
        modes = node.cells("qcom,supported-modes")
        require(bool(modes) == bool(kind) and all(mode < MODE_NONE for mode in modes), f"{name}: modes")
        for child in node.children:
            require(set(child.cells("qcom,init-mode")) <= set(modes), f"{name}: mode of {child.name}")
        rows.append([name.split("_")[0], f'"{name}"', least, most, FAMILIES[kind[0]] if kind else "ART_PLAIN",
                     max(modes, default=MODE_NONE)])
    return rows


def levels(tree):
    """Voltage levels that several blocks of the SoC share."""
    return [[name.split(".")[0].upper(), f'"{name}"', *limits(node)]
            for name, node in resources(tree, "arc", r"[a-z]+\.lvl").items()]


def output_stage(tree, user, bank, number):
    """Input voltage and strength of a PMIC pin, from the pin state that its user selects."""
    states = [state for state, _ in tree.references(user, "pinctrl-0")
              if f"gpio{number}" in state.strings("pins") and state.parent is bank]
    require(len(states) == 1, f"{user.name}: no single state of gpio{number}")
    supply, strength = states[0].scalar("power-source"), states[0].scalar("qcom,drive-strength")
    require(supply < 4 and 0 < strength < 4, f"{states[0].name}: output stage")
    return supply, strength


def switches(tree):
    """Supplies and chips that one pin turns on: name, bank and pin, and for a PMIC its output stage."""
    users = {"WLAN_EN": (tree[RADIO], "wlan-en-gpio"), "BT_EN": (tree[BLUETOOTH], "qcom,bt-reset-gpio")}
    require(pin(tree, tree[RADIO], "qcom,bt-en-gpio") == pin(tree, *users["BT_EN"]), "two pins enable Bluetooth")
    for node in tree.nodes.values():
        if "gpio" not in node.properties:
            continue
        require(node.strings("compatible")[0] in ("regulator-fixed", "qti-regulator-fixed") and
                "enable-active-high" in node.properties, f"{node.name} is not a switch")
        name = re.sub(r"_(ldo|vreg|madrid)(?=_|$)", "", *node.strings("regulator-name")).upper()
        require(name not in users, f"two switches {name}")
        users[name] = node, "gpio"
    rows = []
    for name, (node, key) in sorted(users.items()):
        slave, number = pin(tree, node, key)
        stage = output_stage(tree, node, tree.reference(node, key)[0], number) if slave else (0, 0)
        rows.append([name, slave, number, *stage])
    return rows


def windows(tree):
    """Address and size of the registers and memory in enum MdrWindowId, in its order."""

    def whole(path):
        """Everything from the first to the last register of a node and the nodes below it."""
        parts = [part for other, node in tree.nodes.items() if other == path or other.startswith(path + "/spmi@")
                 and other.count("/") == path.count("/") + 1 for part in registers(node)]
        start = min(address for address, _ in parts)
        return start, max(address + size for address, size in parts) - start
    rows = [registers(tree[RSC])[2], whole(ARBITER)]
    rows += [block(tree, path) for path in (
        "/soc/clock-controller@100000", TLMM, "/soc/apps-smmu@2e00000", TOUCH_WRAPPER, TOUCH[0][0], TOUCH[1][0],
        CHARGER_BUS, "/reserved-memory/aop_cmd_db_region@81c60000", "/reserved-memory/smem_region@82700000",
        "/soc/syscon@3ad3000", "/soc/qcom,ipcc@1106000", "/soc/power-controller@c300000")]
    end = 0
    for start, size in sorted(rows):
        require(end <= start and size and start + size <= 1 << 32 and not (start | size) % 512, f"window at {start:#x}")
        end = start + size
    return [[f"{start:#x}", f"{size:#x}"] for start, size in rows]


def charge_pump(tree):
    """Whether the charge pump may feed the battery."""
    value = tree["/charger"].properties.get("xiaomi,allow-charge-pump")
    require(not value, "/charger: xiaomi,allow-charge-pump has no value")
    return int(value is not None)


def sequence(tree, path, key, wanted, register):
    """Values of a list of register writes. REGISTER is 1 if each value comes before its register."""
    cells = tree[path].cells(key)
    require(cells[register::2] == wanted and max(cells) < 0x10000, f"{path}: {key}")
    values = cells[1 - register::2]
    require(max(values) < 256, f"{path}: {key}")
    return values


def tables(tree):
    """Rows of every macro. Anything that the drivers cannot handle is an error."""
    node_names(tree)
    found = {"SCREENS": screens(tree), "PANELS": panels(tree), "BUS_CHIPS": chips(tree),
             "RAILS": rails(tree), "ARCS": levels(tree), "SWITCHES": switches(tree), "TOUCH_GPIOS": touch_pins(tree), "TOUCH_CAPTURES": touch_captures(tree),
             "GOODIX_IDENTITIES": touch_identities(tree), "POWER_WINDOWS": windows(tree),
             "CHARGE_PUMP": charge_pump(tree),
             "USB_TUNES": sequence(tree, REPEATER, "qcom,param-override-seq", TUNES, 1),
             "USB_EYES": sequence(tree, "/soc/phy@fe8000", "qcom,usb3-phy-eye-seq", EYES, 0)}
    # No two drivers share a pin. The lines of a serial bus are only in its pin state.
    pins = [*found["TOUCH_GPIOS"], *(number for _, *row in found["BUS_CHIPS"] for number in row if number)]
    pins += [number for _, slave, number, *_ in found["SWITCHES"] if not slave]
    for bus, *_ in TOUCH:
        for state, _ in tree.references(tree[bus], "pinctrl-0"):
            pins += {int(name[4:]) for node in state.walk() for name in node.strings("pins")}
    require(len(pins) == len(set(pins)), "a pin has two users")
    outputs = [(slave, number) for _, slave, number, *_ in found["SWITCHES"]]
    require(len(outputs) == len(set(outputs)), "a switch has two names")
    return found


def render(found):
    """The macros in C, with one row in a line."""

    def words(row):
        return ", ".join(map(str, row))
    text = HEADER
    for name, rows in found.items():
        listed = name in ("RAILS", "ARCS", "SWITCHES")
        if not isinstance(rows, list):
            body = f" {rows}"
        elif listed:
            body = "(X)" + "".join(f" \\\n    X({words(row)})" for row in rows)
        elif isinstance(rows[0], list):
            body = " {" + ",".join(f" \\\n    {{{words(row)}}}" for row in rows) + "}"
        else:
            body = f" {words(rows)}" if name == "TOUCH_GPIOS" else f" {{{words(rows)}}}"
        text += f"#define MDR_{name}{body}\n"
    return text


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--write", action="store_true", help="write the file instead of checking it")
    options = parser.parse_args()
    text = render(tables(board_tree()))
    if options.write:
        OUTPUT.write_text(text, "ascii", newline="\n")
    elif not OUTPUT.is_file() or OUTPUT.read_bytes() != text.encode():
        sys.exit(f"{OUTPUT} is not from this device tree, run tools/board.py --write")


if __name__ == "__main__":
    main()
