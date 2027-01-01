#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Write dts/stock.dtsi: the hardware description of the nodes in tools/stock.toml.

usage: import_stock.py MERGED_DTB [-o OUTPUT]

MERGED_DTB is the device tree of the stock firmware with the overlays for the phone applied. Addresses, interrupts,
clocks, supplies and pins are copied under their stock names. Comments, tuning tables and firmware names are not.
"""
import argparse
from fnmatch import fnmatchcase
from hashlib import sha256
from pathlib import Path
import re
import tempfile
import textwrap
import tomllib

from tree import ROOT, Tree, compile_dts, require

SELECTION = ROOT / "tools/stock.toml"
OUTPUT = ROOT / "dts/stock.dtsi"
HEADER = """// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Written by tools/import_stock.py from the device tree of the stock firmware
// {release}. Do not edit. Nothing here is enabled. A node
// without a status belongs to the one above it.
"""
# How much of a node is written. PINS is a pin state with everything below it.
PROVIDER, DEVICE, PINS = range(3)
HEX = re.compile(r"reg|ranges|iommus|iommu-map|.+-seq")


def content(tree, path, key):
    """Compare references by provider path and arguments, independent of phandle allocation."""
    rows = tree.references(tree[path], key)
    named = [(provider and tree.path(provider), *numbers) for provider, numbers in rows]
    return named or tree[path].properties[key]


class Import:
    """The chosen part of the stock tree, and how much of each node."""

    def __init__(self, stock, selection, *, allow_missing=False):
        self.stock, self.selection, self.kinds, self.labels = stock, selection, {"/": PROVIDER}, {}
        self.devices = set()
        for label, raw in sorted(stock["/__symbols__"].properties.items()):
            self.labels.setdefault(raw.rstrip(b"\0").decode(), label)
        self.given = {path for path, label in self.labels.items() if label in selection["given"]}
        for pattern in selection["nodes"]:
            found = [path for path in stock.nodes if fnmatchcase(path, pattern)]
            require(found or allow_missing, f"the stock tree has no {pattern}")
            self.devices.update(found)
            for path in found:
                self.take(path, DEVICE)

    def take(self, path, kind):
        """Add a node with everything that it needs."""
        if self.kinds.get(path, -1) >= kind:
            return
        self.kinds[path] = kind
        self.take(path.rsplit("/", 1)[0] or "/", PROVIDER)
        node = self.stock[path]
        if kind == PINS:
            for child in node.children:
                self.take(self.stock.path(child), PINS)
        for key in self.keys(path):
            for provider, _ in self.stock.references(node, key):
                if not provider:
                    continue
                other = self.stock.path(provider)
                self.labels.setdefault(other, re.sub(r"\W", "_", provider.name))
                self.take(other, PINS if key.startswith("pinctrl") else DEVICE if key.endswith("-supply") else PROVIDER)

    def keys(self, path):
        """Properties that are written, apart from the status."""
        if path == "/" or path in self.given:
            return []
        lists, kind = self.selection, self.kinds[path]
        keys = [key for key in self.stock[path].properties if key not in ("phandle", "status", *lists["ignore"])]
        if kind == PINS:
            return keys
        wanted = lists["provider"] + (lists["device"] if kind == DEVICE else [])
        unwanted = [key for nodes, keys in lists["without"].items() if fnmatchcase(path, nodes) for key in keys]
        return [key for key in keys if any(fnmatchcase(key, pattern) for pattern in wanted) and
                not any(fnmatchcase(key, pattern) for pattern in unwanted)]

    def value(self, node, key):
        """A property in source form, with labels in place of phandles."""
        raw = node.properties[key]
        strings = raw[:-1].split(b"\0") if raw.endswith(b"\0") else [b""]
        if all(re.fullmatch(rb"[!#-\[\]-~]+", text) for text in strings):
            return ", ".join(f'"{text.decode()}"' for text in strings)
        def text(number):
            return f"{number:#x}" if number > 9 and HEX.fullmatch(key) else str(number)
        rows = []
        for provider, numbers in self.stock.references(node, key):
            words = [text(number) for number in numbers]
            words.insert(key == "iommu-map", "&" + self.labels[self.stock.path(provider)] if provider else "0")
            rows.append(words)
        if not rows:
            words = [text(number) for number in node.cells(key)]
            width = 3 if key == "interrupts" else len(words)
            if key == "reg":
                width = sum(node.parent.scalar(f"#{part}-cells") for part in ("address", "size"))
            rows = [words[i:i + width] for i in range(0, len(words), width)]
        return ", ".join(f"<{' '.join(words)}>" for words in rows)

    def lines(self, path="/", depth=0):
        """The source of a node and of everything below it."""
        node, indent, rows = self.stock[path], "    " * depth, []
        for key in self.keys(path):
            text = f"{key} = {self.value(node, key)};" if node.properties[key] else f"{key};"
            rows += textwrap.wrap(text, 116 - len(indent), break_long_words=False, break_on_hyphens=False,
                                  subsequent_indent="    ")
        above = path.rsplit("/", 1)[0]
        if path not in ("/", *self.given) and ("compatible" in node.properties or above in ("", *self.given)):
            rows.append('status = "disabled";')
            if node.strings("status") == ["disabled"]:
                rows[-1] += "  // in the stock tree too"
        rows = [f"{indent}    {row}" for row in rows]
        for child in node.children:
            below = self.stock.path(child)
            if below in self.kinds and (source := self.lines(below, depth + 1)):
                rows += ([""] if rows and depth < 2 else []) + source
        if not rows:
            return []
        label = f"{self.labels[path]}: " if path in self.labels and path not in self.given else ""
        return [f"{indent}{label}{node.name or '/'} {{", *rows, f"{indent}}};"]

    def compare(self, written):
        """Check that every property arrived unchanged."""
        for path in self.kinds:
            for key in self.keys(path):
                require(content(self.stock, path, key) == content(written, path, key), f"{path}: {key} changed")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("tree", type=Path, help="merged device tree of the stock firmware")
    parser.add_argument("-o", "--output", type=Path, default=OUTPUT)
    options = parser.parse_args()
    selection = tomllib.loads(SELECTION.read_text("utf8"))
    blob = options.tree.read_bytes()
    require(sha256(blob).hexdigest() == selection["sha256"], f"this is not the tree of {selection['release']}")
    chosen = Import(Tree(blob), selection)
    text = HEADER.format(release=selection["release"]) + "\n".join(chosen.lines()) + "\n"
    with tempfile.TemporaryDirectory() as folder:
        source = Path(folder) / "stock.dts"
        source.write_text('/dts-v1/;\n/include/ "sm8975.dtsi"\n' + text, "ascii", newline="\n")
        chosen.compare(Tree(compile_dts(source)))
    options.output.write_text(text, "ascii", newline="\n")
    print(f"{options.output}: {len(chosen.kinds)} nodes")


if __name__ == "__main__":
    main()
