#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Compare the board properties selected by stock.toml in two merged device trees.

Without --base, compare against the public stock.dtsi before the changes in madrid.dts.
Only the names of nodes and properties are reported. No stock file is written.
"""
import argparse
from collections import Counter, defaultdict
from hashlib import sha256
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import tomllib

from import_stock import HEADER, OUTPUT, PINS, SELECTION, Import, content
from tree import Tree, compile_dts, require
from unixnu.util import Error


def public_tree(selection):
    """Rebuild the public subset with the labels that identify the nodes supplied by the SoC."""
    text = OUTPUT.read_text("ascii")
    require(text.startswith(HEADER.format(release=selection["release"])), "stock.dtsi: unexpected release or header")
    symbols = " ".join(f"{label} = &{label};" for label in selection["given"])
    with tempfile.TemporaryDirectory() as folder:
        source = Path(folder) / "public.dts"
        source.write_text('/dts-v1/;\n/include/ "sm8975.dtsi"\n' + text +
                          "/ { __symbols__ { " + symbols + " }; };\n", "ascii")
        return compile_dts(source)


def version(blob, selection, label):
    if sha256(blob).hexdigest() == selection["sha256"]:
        require(label in (None, selection["release"]), "release label contradicts the pinned SHA-256")
        return selection["release"] + " (SHA-256 verified)"
    if label is None:
        return "unknown (unverified)"
    require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}", label), "invalid release label")
    return label + " (unverified)"


class StockTree(Tree):
    def references(self, node, key):
        try:
            return super().references(node, key)
        except (Error, IndexError) as error:
            raise ValueError(f"{self.path(node)}: invalid {key}: {error}") from error


def read_tree(path, blob):
    try:
        return StockTree(blob)
    except Error as error:
        # read_fdt detects a repeated property before returning the node. Ask dtc for its path.
        if str(error).startswith("Duplicate FDT property:"):
            result = subprocess.run(["dtc", "-I", "dtb", "-O", "null", path.resolve().as_posix()],
                                    capture_output=True, text=True, errors="replace")
            match = re.search(r"\(duplicate_property_names\): (/[^:\r\n]*):", result.stderr)
            if match:
                key = str(error).partition(": ")[2]
                raise ValueError(f"{match[1]}: duplicate property {key}") from error
        raise


class Inventory:
    """Keep the selected properties and the reverse links from a provider to its peripherals."""

    def __init__(self, tree, selection, *, allow_missing=False):
        chosen = Import(tree, selection, allow_missing=allow_missing)
        self.devices, self.users, self.properties = chosen.devices, defaultdict(set), {}
        for path, kind in chosen.kinds.items():
            parent = path.rsplit("/", 1)[0]
            if parent:
                if kind == PINS and chosen.kinds[parent] == PINS:
                    self.users[path].add(parent)
                else:
                    self.users[parent].add(path)
            props = self.properties[path] = {}
            for key in chosen.keys(path):
                value = props[key] = content(tree, path, key)
                if isinstance(value, list):
                    for target, *_ in value:
                        if target:
                            self.users[target].add(path)

    def consumers(self, path):
        pending, seen, devices = [path], set(), set()
        while pending:
            here = pending.pop()
            if here in seen:
                continue
            seen.add(here)
            if here in self.devices:
                devices.add(here)
            else:
                pending.extend(self.users.get(here, ()))
        return devices - {path}


def repeated(old, new):
    """The stock tree itself can repeat a reference. Only flag new repetitions."""
    if not isinstance(new, list):
        return False
    counts = Counter(old) if isinstance(old, list) else {}
    return any(n > max(1, counts.get(row, 0)) for row, n in Counter(new).items() if row[0])


def differences(base, candidate):
    """One line per changed property, or one per node if the entire node came or went."""
    for path in sorted(base.properties.keys() | candidate.properties.keys()):
        old, new = base.properties.get(path), candidate.properties.get(path)
        if not old and not new:  # The importer omits empty nodes.
            continue
        if old == new:
            continue
        users = sorted(base.consumers(path) | candidate.consumers(path))
        suffix = " (used by " + ", ".join(users) + ")" if users else ""
        if old is None or new is None:
            yield f"{path}: {'added' if old is None else 'missing'} node{suffix}"
            continue
        for key in sorted(old.keys() | new.keys()):
            if old.get(key) == new.get(key):
                continue
            if repeated(old.get(key), new.get(key)):
                change = "duplicate reference in"
            else:
                change = "added" if key not in old else "missing" if key not in new else "changed"
            yield f"{path}: {change} {key}{suffix}"


def load(side, path, selection, label):
    if path is None:
        print(f"{side}: {selection['release']} (repository stock.dtsi)")
        tree = StockTree(public_tree(selection))
    else:
        blob = path.read_bytes()
        print(f"{side}: {version(blob, selection, label)}")
        tree = read_tree(path, blob)
    return Inventory(tree, selection, allow_missing=side == "candidate")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("candidate", type=Path, help="merged DTB to inspect")
    parser.add_argument("--base", type=Path, help="reference merged DTB (default: repository stock.dtsi)")
    parser.add_argument("--release", help="candidate release label, e.g. synthetic")
    parser.add_argument("--base-release", help="release label for --base")
    args = parser.parse_args()
    if args.base_release and not args.base:
        parser.error("--base-release needs --base")
    side = "base"
    try:
        selection = tomllib.loads(SELECTION.read_text("utf8"))
        base = load(side, args.base, selection, args.base_release)
        side = "candidate"
        candidate = load(side, args.candidate, selection, args.release)
    except (OSError, Error, ValueError, RecursionError) as error:
        reason = error.strerror if isinstance(error, OSError) else str(error)
        print(f"{side}: {reason}", file=sys.stderr)
        return 2
    changes = list(differences(base, candidate))
    for change in changes:
        print(change)
    print(f"{sum(map(len, base.properties.values()))} base properties, {len(changes)} differences")
    return int(bool(changes))


if __name__ == "__main__":
    sys.exit(main())
