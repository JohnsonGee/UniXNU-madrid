# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Inventory memory declarations in the merged stock FDT. Never allocate from this list."""
import argparse
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from hashlib import sha256
import json
from pathlib import Path
import struct
import sys
import tempfile
import tomllib

import board
from tree import ROOT, Tree, board_tree, compile_dts, registers, require
from unixnu.devicetree import number, physical
from unixnu.util import Error


@dataclass(frozen=True)
class Region:
    """Byte ranges are half open. A request has a size and no base, even with just one possible placement."""
    source: str
    purpose: str
    base: int | None
    size: int
    alignment: int | None = None
    flags: tuple = ()
    users: tuple = ()
    compatible: tuple = ()
    alloc_ranges: tuple = ()
    observed_alignment: int | None = field(init=False, default=None)

    def __post_init__(self):
        require(self.size > 0, f"{self.source}: zero size")
        if self.alignment is not None:
            require(self.alignment > 0 and self.alignment.bit_count() == 1,
                    f"{self.source}: alignment is not a power of two")
        if self.base is not None:
            require(0 <= self.base and self.end <= 1 << 64, f"{self.source}: range overflows")
            require(not self.alignment or not self.base % self.alignment, f"{self.source}: misaligned base")
            both = self.base | self.size
            object.__setattr__(self, "observed_alignment", both & -both)

    @property
    def end(self):
        return None if self.base is None else self.base + self.size


@dataclass
class Inventory:
    memory: list[Region] = field(default_factory=list)  # Includes memory which is entirely reserved.
    fully_reserved: dict[str, tuple] = field(default_factory=dict)
    fixed: list[Region] = field(default_factory=list)
    dynamic: list[Region] = field(default_factory=list)
    iova: list[Region] = field(default_factory=list)
    unknown: dict[str, str] = field(default_factory=dict)
    apps_smmu: Region | None = None


def reservations(blob):
    """The FDT reservation block is outside the node tree. Stop before the first structure token."""
    require(len(blob) >= 40, "truncated FDT header")
    _, total, structure, strings, offset, _, _, _, length, body = struct.unpack_from(">10I", blob)
    require(40 <= offset < structure and structure + body <= strings and strings + length <= total <= len(blob)
            and not offset % 8 and not structure % 4, "invalid FDT block boundaries")
    rows = []
    for pos in range(offset, structure - 15, 16):
        base, size = struct.unpack_from(">QQ", blob, pos)
        if not base and not size:
            return rows
        rows.append(Region(f"/memreserve/[{len(rows)}]", "firmware reservation (owner unspecified)", base, size))
    raise ValueError("unterminated FDT reservation block")


def widths(bus):
    pair = bus.scalar("#address-cells"), bus.scalar("#size-cells")
    require(all(n in (1, 2) for n in pair), f"{bus.name or '/'}: unsupported cell widths")
    return pair


def pairs(node, key):
    """reg and alloc-ranges have the same encoding. A well-formed pair may still be a placeholder."""
    address, size = widths(node.parent)
    stride, cells = address + size, node.cells(key)
    require(cells and not len(cells) % stride, f"{node.name}: malformed {key}")
    for i in range(0, len(cells), stride):
        base, length = number(cells[i:i + address]), number(cells[i + address:i + stride])
        require(base + length <= 1 << (32 * address), f"{node.name}: {key} overflows")
        yield base, length


def quantity(node, key):
    cells = node.cells(key)
    require(len(cells) == node.parent.scalar("#size-cells"), f"{node.name}: invalid {key} width")
    value = number(cells)
    require(value and value <= 1 << (32 * node.parent.scalar("#address-cells")), f"{node.name}: invalid {key}")
    return value


def virtual_ranges(tree, node):
    """iommu-addresses consists of a device phandle and an address/size pair in that device's bus format."""
    cells, i, path = node.cells("iommu-addresses"), 0, tree.path(node)
    require(cells, f"{path}: empty iommu-addresses")
    while i < len(cells):
        target = tree.handles.get(cells[i])
        require(target and target.parent, f"{path}: unknown iommu-addresses target")
        address, size = widths(target.parent)
        start, stop = i + 1, i + 1 + address + size
        require(stop <= len(cells), f"{path}: short iommu-addresses")
        base, length = number(cells[start:start + address]), number(cells[start + address:stop])
        require(base + length <= 1 << (32 * address), f"{path}: IOVA overflows")
        yield tree.path(target), base, length
        i = stop


def purpose(node):
    """Keep the evidence for an attribution. A name alone is only a hint."""
    uses = {"qcom,cmd-db": "AOP command database", "qcom,smem": "shared memory between processors",
            "ramoops": "persistent crash log", "shared-dma-pool": "shared DMA pool"}
    for name in node.strings("compatible"):
        if name in uses:
            return f"{uses[name]} ({name})"
    names = {"splash": "boot display", "llcc": "last-level cache", "adsp": "audio DSP",
             "cdsp": "compute DSP", "mpss": "modem", "aop": "always-on processor", "tz": "TrustZone",
             "xbl": "boot loader", "uefi": "UEFI firmware", "hyp": "hypervisor", "dump": "diagnostics"}
    hint = node.name.partition("@")[0].replace("_", " ")
    hint = names.get(hint.split(" ")[0], hint)
    return f"reserved for {hint} (name only)"


def reserved_bus(tree):
    parent = tree["/reserved-memory"]
    require(widths(parent) == widths(tree["/"]) and parent.properties.get("ranges") == b"",
            "/reserved-memory: need root cell widths and empty ranges")
    return parent


def reserved(tree, result):
    parent = tree.nodes.get("/reserved-memory")
    if not parent or not parent.enabled():
        result.unknown["/reserved-memory"] = "no active reserved-memory description"
        return
    users = defaultdict(list)
    for path, node in tree.nodes.items():
        for handle in node.cells("memory-region"):
            require(handle in tree.handles, f"{path}: unknown memory-region")
            users[handle].append(path)
    for node in reserved_bus(tree).children:
        if not node.enabled():
            continue
        path, props = tree.path(node), node.properties
        require(not node.children, f"{path}: nested reservations are unsupported")
        flags = tuple(k for k in ("no-map", "reusable", "linux,cma-default", "linux,dma-default") if k in props)
        require(all(not props[k] for k in flags) and not {"no-map", "reusable"} <= set(flags), f"{path}: flags")
        consumers = tuple(users.get(node.scalar("phandle"), ())) if "phandle" in props else ()
        alignment = quantity(node, "alignment") if "alignment" in props else None
        if "iommu-addresses" in props:
            for i, (device, base, length) in enumerate(virtual_ranges(tree, node)):
                result.iova.append(Region(f"{path}:iommu-addresses[{i}]", "I/O virtual range", base, length,
                                          users=(device,)))
        info = dict(purpose=purpose(node), alignment=alignment, flags=flags, users=consumers,
                    compatible=tuple(node.strings("compatible")))
        if "reg" in props:  # DTSpec: reg takes precedence over size.
            for i, (base, length) in enumerate(pairs(node, "reg")):
                result.fixed.append(Region(f"{path}:reg[{i}]", base=base, size=length, **info))
        elif "size" in props:
            length = quantity(node, "size")
            windows = tuple(pairs(node, "alloc-ranges")) if "alloc-ranges" in props else ()
            step = alignment or 1
            if windows:
                require(all(size for _, size in windows) and
                        any((-base % step) + length <= size for base, size in windows),
                        f"{path}: no fit in alloc-ranges")
            request = Region(f"{path}:size", base=None, size=length, alloc_ranges=windows, **info)
            result.dynamic.append(request)
            result.unknown[request.source] = "dynamic base not assigned"
        elif "iommu-addresses" not in props:
            result.unknown[path] = "reservation without reg or size"


def banks(tree, result):
    # Fixed ranges have already passed disjoint(). A bank may be covered by several adjacent reservations.
    placeholders = False
    for node in tree["/"].children:
        if not node.enabled() or node.strings("device_type") != ["memory"]:
            continue
        path = tree.path(node)
        if "reg" not in node.properties:
            placeholders = True
            result.unknown[path] = "memory without reg"
            continue
        for i, (base, size) in enumerate(pairs(node, "reg")):
            source = f"{path}:reg[{i}]"
            if (base, size) == (0, 0):
                placeholders = True
                result.unknown[source] = "empty DRAM placeholder"
                continue
            bank = Region(source, "declared system memory", base, size)
            result.memory.append(bank)
            owners = [r for r in result.fixed if r.base < bank.end and r.end > base]
            if sum(min(r.end, bank.end) - max(r.base, base) for r in owners) == size:
                result.fully_reserved[source] = tuple(r.source for r in owners)
    if not placeholders and len(result.memory) == len(result.fully_reserved):
        result.unknown["/memory"] = "no DRAM bank outside reservations"


def smmu(tree):
    """Use the APPS controller only. The GPU has a different SMMU with a similar compatible string."""
    nodes = [n for n in tree.nodes.values() if n.name.partition("@")[0] == "apps-smmu"]
    if not nodes:
        return None
    require(len(nodes) == 1, "multiple APPS SMMUs")
    node, = nodes
    require(node.parent is tree["/soc"] and "qcom,qsmmu-v500" in node.strings("compatible")
            and node.scalar("#iommu-cells") == 2, "unexpected APPS SMMU")
    parts = list(pairs(node, "reg"))
    require(len(parts) == 1, "APPS SMMU needs one register window")
    base, size = parts[0]
    return Region(tree.path(node) + ":reg[0]", "APPS SMMU registers", physical(node.parent, base, size), size)


def disjoint(rows):
    ordered = sorted(rows, key=lambda row: row.base)
    for left, right in zip(ordered, ordered[1:]):
        require(left.end <= right.base,
                f"{left.source} overlaps {right.source}: ends at {left.end:#x}, the other starts at {right.base:#x}")


def inventory(blob):
    """Parse a v17 FDT independently of the installed board. RAM can contain reservations; neither can contain MMIO."""
    try:
        result = Inventory(fixed=reservations(blob))
        tree = Tree(blob)
        widths(tree["/"])
        reserved(tree, result)
        result.apps_smmu = smmu(tree)
        mmio = [result.apps_smmu] if result.apps_smmu else []
        disjoint(result.fixed + mmio)
        banks(tree, result)
        disjoint(result.memory + mmio)
        return result
    except (Error, struct.error, RecursionError) as error:
        raise ValueError(f"invalid FDT: {error}") from None


def soc_tree():
    """Compile the common description on its own, before the board can override it."""
    with tempfile.TemporaryDirectory() as folder:
        source = Path(folder) / "soc.dts"
        source.write_text('/dts-v1/;\n/include/ "sm8975.dtsi"\n', "ascii")
        return Tree(compile_dts(source))


def check_board(stock, device, soc, generated):
    """Compare physical ranges, including every reserved area that the board tree names."""
    window = stock.apps_smmu
    require(window and window == smmu(soc) == smmu(device), "APPS SMMU differs between stock, SoC and device")
    rows = board.tables(device)
    require(board.render(rows).encode() == generated, "BoardData.inc differs from the device tree")
    # MdrWindowId in package/power/PowerState.h
    windows = [tuple(int(v, 16) for v in pair) for pair in rows["POWER_WINDOWS"]]
    require(windows[4] == (window.base, window.size), "MDR_SMMU_WINDOW differs from stock")
    shared = reserved_bus(device).children
    for slot, compatible in ((9, "qcom,cmd-db"), (10, "qcom,smem")):
        matches = [n for n in shared if compatible in n.strings("compatible")]
        require(len(matches) == 1, f"device needs one {compatible}")
        require(registers(matches[0]) == [windows[slot]], f"the window of {compatible} differs from the device tree")
    for node in shared:
        source, kinds = device.path(node) + ":reg[0]", node.strings("compatible")
        found = [r for r in stock.fixed if r.source == source or set(kinds) & set(r.compatible)]
        require(len(found) == 1 and found[0].source == source and registers(node) == [(found[0].base, found[0].size)],
                f"{kinds[0] if kinds else node.name} differs from stock")


def stock_inventory(blob):
    selection = tomllib.loads((ROOT / "tools/stock.toml").read_text("utf8"))
    require(sha256(blob).hexdigest() == selection["sha256"], f"expected the merged FDT of {selection['release']}")
    found = inventory(blob)
    check_board(found, board_tree(), soc_tree(), board.OUTPUT.read_bytes())
    return found


def summary(found):
    page = tomllib.loads((ROOT / "board.toml").read_text("utf8"))["arch"]["page_size"]
    window = found.apps_smmu
    return {"memory_ranges": len(found.memory), "declared_memory_bytes": sum(r.size for r in found.memory),
            "fully_reserved_memory_ranges": len(found.fully_reserved),
            "fixed": len(found.fixed), "fixed_bytes": sum(r.size for r in found.fixed),
            "fixed_with_partial_pages": sum(r.observed_alignment < page for r in found.fixed),
            "dynamic": len(found.dynamic), "requested_bytes": sum(r.size for r in found.dynamic),
            "dynamic_without_alignment": sum(r.alignment is None for r in found.dynamic),
            "iova": len(found.iova), "unknown": dict(Counter(found.unknown.values())),
            "apps_smmu": {"base": window.base, "size": window.size} if window else None}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tree", type=Path, help="merged DTB matching tools/stock.toml")
    parser.add_argument("--details", action="store_true", help="include individual ranges and paths; keep private")
    args = parser.parse_args()
    try:
        found = stock_inventory(args.tree.read_bytes())
        report = {"summary": summary(found)}
        if args.details:
            report["inventory"] = asdict(found)
        print(json.dumps(report, indent=2))
    except (OSError, ValueError, Error) as error:
        sys.exit(str(error))


if __name__ == "__main__":
    main()
