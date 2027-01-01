# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Cut the charging nodes out of the vendor's merged device tree.

The vendor's modules look for their parameters in the device tree of the phone. Only nodes whose name or compatible
string occurs in one of the modules are kept, with their original phandles, and the buses above them.
"""
import argparse
from pathlib import Path
import struct

from linux_modules import MODULES
from tree import require

MAGIC = 0xD00DFEED
# The business layer would wait forever for the wireless charging modules, which are not among the modules.
CHANGES = {("mca_business_charger", "support-wls"): bytes(4)}


def parse(blob):
    """Return the root as [name, {property: bytes}, [children]]."""
    magic, total, structure, strings, _, _, _, _, _, length = struct.unpack_from(">10I", blob)
    require(magic == MAGIC and total <= len(blob) and structure + length <= total, "device tree header")
    at, end, stack, root = structure, structure + length, [], None
    while at < end:
        token, = struct.unpack_from(">I", blob, at)
        at += 4
        if token == 1:
            stop = blob.index(b"\0", at)
            node = [blob[at:stop].decode(), {}, []]
            at = stop + 4 & ~3
            if stack:
                stack[-1][2].append(node)
            else:
                require(root is None, "second root")
                root = node
            stack.append(node)
        elif token == 2:
            stack.pop()
        elif token == 3:
            size, name = struct.unpack_from(">II", blob, at)
            name = blob[strings + name:blob.index(b"\0", strings + name)].decode()
            stack[-1][1][name] = bytes(blob[at + 8:at + 8 + size])
            at += 8 + size + 3 & ~3
        elif token == 9:
            break
        else:
            require(token == 4, "device tree token")
    require(root is not None and not stack, "unbalanced device tree")
    return root


def render(root):
    table, body, names = bytearray(), bytearray(), {}

    def node(item):
        name, properties, children = item
        text = name.encode() + b"\0"
        body.extend(struct.pack(">I", 1) + text + bytes(-len(text) % 4))
        for key, value in properties.items():
            if key not in names:
                names[key] = len(table)
                table.extend(key.encode() + b"\0")
            body.extend(struct.pack(">III", 3, len(value), names[key]) + value + bytes(-len(value) % 4))
        for child in children:
            node(child)
        body.extend(struct.pack(">I", 2))

    node(root)
    body.extend(struct.pack(">I", 9))
    start = 40 + 16  # the header and an empty reserve map
    total = start + len(body) + len(table)
    header = struct.pack(">10I", MAGIC, total, start, start + len(body), 40, 17, 16, 0, len(table), len(body))
    return header + bytes(16) + bytes(body) + bytes(table)


def strings(value):
    return [s.decode("latin1") for s in value.rstrip(b"\0").split(b"\0")]


def cut(root, known):
    """Keep a wanted node with its properties but without other children."""

    def wanted(item):
        names = [item[0].partition("@")[0], *strings(item[1].get("compatible", b""))]
        return any(name and name.encode() in known for name in names)

    def walk(item):
        children = [c for c in map(walk, item[2]) if c]
        if wanted(item):
            item[1].update({key: v for (node, key), v in CHANGES.items() if node == item[0]})
            return [item[0], item[1], children]
        if not children:
            return None
        keep = ("compatible", "reg", "#address-cells", "#size-cells", "phandle", "status", "clock-frequency")
        return [item[0], {k: v for k, v in item[1].items() if k in keep}, children]

    return walk(root)


def charging_tree(tree, folder, modules=MODULES):
    known = set()
    for name in modules:
        known.update((Path(folder) / f"{name}.ko").read_bytes().split(b"\0"))
    root = cut(parse(tree), known)
    require(root is not None, "no charging nodes")
    root[0] = ""
    return render(root)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("tree", type=Path, help="merged device tree of the phone")
    parser.add_argument("modules", type=Path, help="directory with the .ko files")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    blob = charging_tree(args.tree.read_bytes(), args.modules)
    args.output.write_bytes(blob)

    def show(item, depth):
        print("  " * depth + (item[0] or "/"), len(item[1]))
        for child in item[2]:
            show(child, depth + 1)
    show(parse(blob), 0)
    print(len(blob), "bytes")


if __name__ == "__main__":
    main()
