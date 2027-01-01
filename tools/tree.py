# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Compile a device tree and follow the references between its nodes."""
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from build import ROOT, SOC, UNIXNU

sys.path.append(str(UNIXNU / "scripts"))
from unixnu.devicetree import read_fdt, registers

BOARD_DTS = ROOT / "dts/madrid.dts"
# Properties that name providers, and the property of a provider with the number of cells after its name
SPECIFIERS = {"clocks": "#clock-cells", "resets": "#reset-cells", "power-domains": "#power-domain-cells",
              "interconnects": "#interconnect-cells", "iommus": "#iommu-cells",
              "interrupts-extended": "#interrupt-cells"}
GPIO = re.compile(r"(.+-)?gpios?")
# Properties that only name nodes
NAMES = re.compile(r".+-supply|pinctrl-\d+|interrupt-parent|panel")
# Warnings about names and cell counts that come from the stock tree
STYLE = ("unit_address_vs_reg", "unique_unit_address", "simple_bus_reg", "i2c_bus_reg", "avoid_unnecessary_addr_size")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def compile_dts(source):
    """Compile a source file to a blob. Any other warning is an error."""
    with tempfile.TemporaryDirectory() as folder:
        blob = Path(folder) / "tree.dtb"   # Windows would change the bytes of the standard output
        result = subprocess.run(["dtc", "-I", "dts", "-O", "dtb", "-i", SOC / "dts", "-o", blob,
                                 *(f"-Wno-{name}" for name in STYLE), Path(source).as_posix()],
                                capture_output=True, text=True, errors="replace")
        require(result.returncode == 0 and not result.stderr, result.stderr)
        return blob.read_bytes()


class Tree:
    """The nodes of a blob by path and by phandle."""

    def __init__(self, blob):
        self.nodes, self.handles, self.paths = {}, {}, {}
        for node in read_fdt(blob).walk():
            above = self.paths[id(node.parent)] if node.parent else ""
            path = f"{above.rstrip('/')}/{node.name}"
            require(path not in self.nodes, f"two nodes {path}")
            self.nodes[path], self.paths[id(node)] = node, path
            if "phandle" in node.properties:
                handle = node.scalar("phandle")
                require(handle not in self.handles, f"{path}: phandle {handle} is taken")
                self.handles[handle] = node

    def __getitem__(self, path):
        require(path in self.nodes, f"no node {path}")
        return self.nodes[path]

    def path(self, node):
        return self.paths[id(node)]

    def references(self, node, key):
        """Every provider that a property names, with the numbers that belong to it.

        An empty entry has no provider. In iommu-map the first number comes before the provider."""
        size = "#gpio-cells" if GPIO.fullmatch(key) else SPECIFIERS.get(key)
        before = int(key == "iommu-map")
        if not (size or before or NAMES.fullmatch(key)):
            return []
        cells, rows, where = node.cells(key), [], f"{self.path(node)}: {key}"
        while cells:
            handle = cells.pop(before)
            provider = self.handles.get(handle)
            require(provider or not handle, f"{where} has an unknown phandle")
            width = 3 if before else provider.scalar(size) if provider and size else 0
            require(width <= len(cells), f"{where} is too short")
            rows.append((provider, tuple(cells[:width])))
            del cells[:width]
        return rows

    def reference(self, node, key):
        """The same for a property that names exactly one."""
        rows = self.references(node, key)
        require(len(rows) == 1 and rows[0][0], f"{self.path(node)}: {key} has to name one node")
        return rows[0]


def board_tree():
    return Tree(compile_dts(BOARD_DTS))
