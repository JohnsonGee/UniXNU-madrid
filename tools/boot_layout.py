# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Check an offline DarwinBoot layout and emit a memory map and a format-2 kernel.macho.adt."""
import argparse
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
import struct
import sys
import tempfile
import tomllib

from build import unixnu_options
from memory_map import Inventory, Region, disjoint, inventory, stock_inventory
from tree import BOARD_DTS, ROOT, compile_dts, require
from unixnu import cli, devicetree
from unixnu.util import Error

# DarwinBoot.c: AllocateWindow, PlaceImage. BootArgs.h gives the size of the structure in its own page.
PAGE, BLOCK, ARGS = 1 << 14, 32 << 20, 0x480
RECORD = 13 << 20                     # MDR_RECORD_BYTES in package/links/FileMap.h
MAX = (1 << 64) - 1
SIDECARS = {"RAMDisk": "data", "TrustCache": "trust", "GpuAddon": "addon", "RootPolicies": "root_policies"}
# Reservations of the phone that exist for the very use this layout has for them. Its boot loader writes the place of
# its picture into the first one. Linux keeps the console of the last start in the second one.
OWNERS = {"framebuffer": lambda row: row.source.startswith("/reserved-memory/splash_region:"),
          "log": lambda row: "ramoops" in row.compatible}
LIMITS = {"RAMDisk": (1, MAX), "TrustCache": (32, 16 << 20), "GpuAddon": (24, 64 << 20),
          "RootPolicies": (32, 128 << 20)}


def fields(row, keys, name):
    require(type(row) is dict, f"{name}: expected a table")
    mismatch = set(row) ^ set(keys.split())
    require(not mismatch, f"{name}: missing or unexpected fields {sorted(mismatch)}")
    if "source" in row:
        require(type(row["source"]) is str and row["source"].strip(), f"{name}: missing source")


def positive(value, name, maximum=MAX):
    require(type(value) is int and 0 < value <= maximum, f"{name}: invalid or missing number")
    return value


def up(value):
    rounded = (value + PAGE - 1) & -PAGE
    require(rounded <= MAX, "page rounding overflows")
    return rounded


def protect(row):
    """Keep the exact extent in the report, but exclude every CPU page it touches."""
    base = row.base & -PAGE
    return Region(row.source, row.purpose, base, up(row.end) - base)


def inside(row, bank):
    return bank.base <= row.base and row.end <= bank.end


def apart(guarded):
    """Nothing may share a page with anything else. Two fixed reservations may: nobody here uses either of them, and
    inventory() has checked that they do not share a byte."""
    fixed = []
    for row in sorted((row for name, row in guarded.items() if name.startswith("fixed[")), key=lambda row: row.base):
        if fixed and row.base < fixed[-1].end:
            fixed[-1] = replace(fixed[-1], size=max(row.end, fixed[-1].end) - fixed[-1].base)
        else:
            fixed.append(row)
    disjoint(fixed + [row for name, row in guarded.items() if not name.startswith("fixed[")])


def extent(row):
    return {"source": row.source, "base": row.base, "size": row.size}


def with_banks(found: Inventory, rows):
    """The boot loader of the phone fills /memory, which is empty in the stock tree. The plan has every entry as it was
    read. Some have no size, and some begin inside a page."""
    require(type(rows) is list and rows, "bank: expected a list of memory banks")
    gaps = [key for key, reason in found.unknown.items() if reason == "empty DRAM placeholder"]
    require(len(gaps) == 1, "bank: the device tree has no single empty placeholder for them")
    banks = []
    for i, row in enumerate(rows):
        name = f"bank[{i}]"
        fields(row, "source base size", name)
        base = positive(row["base"], f"{name}.base")
        if type(row["size"]) is not int or row["size"]:
            banks.append(Region(f"{name} ({row['source']})", "memory read on the phone", base,
                                positive(row["size"], f"{name}.size")))
    unknown = {key: reason for key, reason in found.unknown.items() if key != gaps[0]}
    return replace(found, memory=found.memory + banks, unknown=unknown)


def dram_of(found: Inventory, window):
    """Every bank that is not reserved as a whole, the one with the window first. Format 2 only has room for one.

    Of a bank that was read on the phone only the whole pages count. XNU hears about its own bank as it is."""
    requests = {r.source for r in found.dynamic}
    missing = [reason for key, reason in found.unknown.items()
               if key not in requests or reason != "dynamic base not assigned"]
    require(not missing, f"unresolved memory inventory: {', '.join(missing)}")
    require(len(requests) == len(found.dynamic), "duplicate dynamic request")
    sources = [r.source for r in found.memory + found.fixed + found.dynamic]
    require(len(sources) == len(set(sources)), "duplicate inventory source")
    banks = [r for r in found.memory if r.source not in found.fully_reserved]
    require(all(r.base is not None and r.end <= MAX and (r.observed_alignment >= PAGE or r.source.startswith("bank["))
                for r in found.memory), "invalid DRAM range")
    disjoint(found.memory + ([found.apps_smmu] if found.apps_smmu else []))
    require(any(inside(window, bank) for bank in banks), "kernel window outside DRAM")
    require(all(bank.observed_alignment >= PAGE for bank in banks if inside(window, bank)),
            "the bank of the kernel window has no whole 16 KiB pages at its ends")
    trimmed = [(bank, up(bank.base), bank.end & -PAGE) for bank in banks]
    banks = [replace(bank, base=base, size=end - base) for bank, base, end in trimmed if base < end]
    return sorted(banks, key=lambda bank: not inside(window, bank))


def reservations(found, bindings):
    """Resolve requests by B2.1 source, never by order, node name, or first fit.

    The boot loader of the phone takes what has no-map out of the memory that it declares. Linux could not use anything
    else that is outside, so then the list of the memory does not belong to this tree."""
    require(type(bindings) is list, "dynamic: expected a list of placements")
    pending = {r.source: r for r in found.dynamic}
    rows = {}
    for i, row in enumerate(found.fixed):
        require(row.base is not None, "fixed reservation has no base")
        near = [bank for bank in found.memory if row.base < bank.end and bank.base < row.end]
        require(near or "no-map" in row.flags, f"{row.source}: fixed range outside known memory")
        require(not near or any(inside(row, bank) for bank in near), f"{row.source}: fixed range partly outside memory")
        rows[f"fixed[{i}]"] = row
    for i, item in enumerate(bindings):
        name = f"dynamic[{i}]"
        fields(item, "request source base size alignment", name)
        key = item["request"]
        require(type(key) is str and key in pending, f"{name}: duplicate or unknown request")
        request = pending.pop(key)
        base = positive(item["base"], name)
        size = positive(item["size"], name)
        alignment = positive(item["alignment"], name)
        require(size == request.size, f"{name}: wrong size")
        require(alignment >= (request.alignment or 1), f"{name}: weaker alignment")
        require(not request.alloc_ranges or any(start <= base and base + size <= start + length
                                               for start, length in request.alloc_ranges),
                f"{name}: outside alloc-ranges")
        rows[name] = Region(f"{key} ({item['source']})", "dynamic", base, size, alignment)
    require(not pending, f"{len(pending)} dynamic requests have no placement")
    return rows


def allocated(item, name, extra=""):
    fields(item, "source base size " + extra, name)
    base, size = (positive(item[k], f"{name}.{k}") for k in ("base", "size"))
    require(not (base | size) % PAGE, f"{name}: expected whole 16 KiB pages")
    return Region(item["source"], name, base, size)


def external(found, layout):
    rows = reservations(found, layout["dynamic"])
    firmware = layout["firmware"]
    require(type(firmware) is list and firmware, "firmware: missing ranges")
    for i, item in enumerate(firmware):
        name = f"firmware[{i}]"
        rows[name] = allocated(item, name)
    rows["log"] = allocated(layout["log"], "log")
    if "record" in layout:
        rows["record"] = allocated(layout["record"], "record")
        require(rows["record"].size == RECORD, "the record of Android has another size")
    fb = layout["framebuffer"]
    rows["framebuffer"] = allocated(fb, "framebuffer", "width height stride format")
    # BootVideo.h: 32-bit GOP dimensions and pixels per scan line. Stride here is in bytes.
    width, height = (positive(fb[k], k, 0xffffffff) for k in ("width", "height"))
    stride = positive(fb["stride"], "stride", 4 * 0xffffffff)
    require(fb["format"] == "BGRX8888" and not stride % 4 and stride >= 4 * width, "framebuffer format or stride")
    require(stride * height <= MAX and stride * height <= fb["size"], "framebuffer exceeds capacity")
    return rows


def kernel_window(item):
    fields(item, "source base size virtual_base window_size", "kernel")
    base, size, virtual, window = (positive(item[k], f"kernel.{k}")
                                   for k in ("base", "size", "virtual_base", "window_size"))
    require(not base % PAGE and base % BLOCK == virtual % BLOCK, "kernel: physical/virtual alignment")
    require(size <= (256 - 2) << 20, "kernel: loaded span exceeds DarwinBoot limit")
    require((256 << 20) <= window <= (16 << 30) and not window % (2 << 20), "invalid DarwinBoot window size")
    require(max(base, virtual) + window <= MAX, "kernel window overflows")
    return Region("DarwinBoot window", "XNU", base, window)


def read_adt(data):
    """Decode the actual little-endian ADT, including names and four-byte property padding."""
    require(0 < len(data) <= 16 << 20, "ADT size exceeds DarwinBoot limit or is zero")
    paths = {}
    cursor = 0

    def take(length):
        nonlocal cursor
        require(cursor + length <= len(data), "truncated ADT")
        start = cursor
        cursor += length
        return data[start:cursor]

    def visit(parent, depth):
        require(depth <= 64, "ADT nesting limit")
        count, children = struct.unpack("<II", take(8))
        props = {}
        for _ in range(count):
            raw, length = struct.unpack("<32sI", take(36))
            key, nul, tail = raw.partition(b"\0")
            require(key and nul and not any(tail), "invalid ADT key")
            key = key.decode("ascii")
            require(key not in props, f"duplicate ADT property {key}")
            props[key] = take(length)
            require(not any(take(-length % 4)), "invalid ADT padding")
        name, nul, tail = props.get("name", b"").partition(b"\0")
        require(name and nul and not tail and b"/" not in name, "invalid ADT node name")
        if depth == 0:
            require(name == b"device-tree", "invalid ADT root")
        path = parent.rstrip("/") + "/" + name.decode("ascii") if depth else "/"
        require(path not in paths, f"duplicate ADT node {path}")
        paths[path] = props
        for _ in range(children):
            visit(path, depth + 1)

    visit("", 0)
    require(cursor == len(data), "trailing ADT bytes")
    return paths


def encode_adt(nodes):
    """The opposite of read_adt. Returns only what reads back as the same nodes."""
    def encode(path):
        name = path.rpartition("/")[2] or "device-tree"
        below = [child for child in nodes if child != "/" and (child.rpartition("/")[0] or "/") == path]
        return devicetree.node(name, [(key, value) for key, value in nodes[path].items() if key != "name"],
                               [encode(child) for child in below])

    data = encode("/")
    require(read_adt(data) == nodes, "ADT differs after encoding")
    return data


def add_handles(nodes):
    """Give every node with a phandle the same AAPL,phandle, and find the controller of every interrupt.

    UniXNU writes phandle only and looks for references in the hardware tree. IODeviceTreeSupport.cpp of XNU knows only
    AAPL,phandle in the Apple tree. It reads a null pointer if a controller is missing, and does not return if the node
    is no controller. Takes and returns what read_adt gives."""
    nodes = {path: dict(row) for path, row in nodes.items()}
    owners = {}
    for path, row in nodes.items():
        if "phandle" in row:
            require(row.setdefault("AAPL,phandle", row["phandle"]) == row["phandle"],
                    f"{path}: AAPL,phandle differs from phandle")
        if "AAPL,phandle" in row:
            handle = row["AAPL,phandle"]
            require(len(handle) == 4 and any(handle), f"{path}: invalid phandle")
            require(handle not in owners, f"{path}: its phandle is also {owners.get(handle)}")
            owners[handle] = path
    for path, row in nodes.items():
        if "interrupts" in row or "interrupt-parent" in row:
            parent = owners.get(row.get("interrupt-parent"))
            require(parent, f"{path}: its interrupt parent is not in the Apple tree")
            require("interrupt-controller" in nodes[parent], f"{path}: {parent} is no interrupt controller")
        if "interrupts" in row:
            width = 4 * int.from_bytes(nodes[parent].get("#interrupt-cells", b""), "little")
            require(width and row["interrupts"] and not len(row["interrupts"]) % width, f"{path}: interrupt cells")
    return nodes


def with_record(nodes, base, size):
    """Tell XNU where Android leaves its record, see package/iokit/Record.h. Such an XNU starts from the file of Android
    or not at all."""
    require("mdr-record" not in nodes["/chosen"], "the Apple tree has /chosen/mdr-record already")
    return {**nodes, "/chosen": {**nodes["/chosen"], "mdr-record": struct.pack("<2Q", base, size)}}


def with_log(nodes, base, size):
    """Tell XNU where its log in memory is, see patches/xnu/ram-log.patch."""
    require("ram-log" not in nodes["/chosen"], "the Apple tree has /chosen/ram-log already")
    return {**nodes, "/chosen": {**nodes["/chosen"], "ram-log": struct.pack("<2Q", base, size)}}


def generate_adt(dram, window, layout):
    """Use the same resolved profiles and encoder as UniXNU's format-2 payload step, in a temporary directory.

    This is the tree as UniXNU makes it. XNU cannot start with it before add_handles."""
    with tempfile.TemporaryDirectory() as folder:
        # Ignore the machine's private build settings, including any platform identifier.
        local = Path(folder) / "empty.toml"
        local.write_text("[build]\n", "ascii")
        args = ["status", *unixnu_options(folder), "--config", str(local)]
        ctx = cli.Context(cli.parser().parse_args(args))
        config = ctx.board
        require(ctx.schema_version == 2 and config["arch"]["page_size"] == PAGE, "unexpected board format/page size")
        require(config["device_tree"]["source"] == "device:dts/madrid.dts", "unexpected device tree")
        payload = config.setdefault("payload", {})
        options = payload.setdefault("adt", {})
        require(not any(options.get(k) for k in ("owned_memory_excluded_ranges", "owned_memory_outside_ranges",
                                                 "owned_memory_floor", "packed_data_ramdisk")),
                "need an ordinary contiguous DarwinBoot window and unpacked inputs")
        require(int(str(options.setdefault("owned_memory_size", window.size)), 0) == window.size,
                "profile requests another window size")
        chosen = config.setdefault("adt", {}).setdefault("chosen", {}).setdefault("string", {})
        require(chosen.setdefault("osenvironment", layout["environment"]) == layout["environment"],
                "profile requests another OS environment")
        dts = Path(folder) / "layout.dts"
        cells = " ".join(f"{n:#x}" for n in struct.unpack(">4I", struct.pack(">QQ", dram.base, dram.size)))
        dts.write_text(f'/include/ "{BOARD_DTS.as_posix()}"\n'
                       f'/ {{ memory@{dram.base:x} {{ device_type = "memory"; reg = <{cells}>; }}; }};\n', "utf8")
        dtb = dts.with_suffix(".dtb")
        dtb.write_bytes(compile_dts(dts))
        inputs = {arg: name in layout["sidecars"] for name, arg in SIDECARS.items()}
        data = devicetree.generate(dtb, config, **inputs)
    nodes = read_adt(data)
    require({"/cpus/cpu0", "/arm-io", "/defaults", "/options"} <= nodes.keys(), "incomplete platform ADT")
    chosen = nodes.get("/chosen", {})
    require(chosen.get("osenvironment") == layout["environment"].encode() + b"\0", "unexpected ADT environment")
    for key, value in (("dram-base", dram.base), ("dram-size", dram.size), ("darwinboot-memory-size", window.size)):
        require(chosen.get(key) == struct.pack("<Q", value), f"ADT differs at /chosen/{key}")
    mapping = {"name": b"memory-map\0", **{k: bytes(16) for k in layout["sidecars"]}}
    require(nodes.get("/chosen/memory-map") == mapping, "ADT memory-map placeholders differ")
    return data


def image(kernel, tree_bytes, sidecars):
    """The order of PlaceImage, with actual lengths. RAMDisk here is its expanded size."""
    rows = {"kernel": Region(kernel["source"], "kernel", kernel["base"], kernel["size"])}
    start = up(rows["kernel"].end)
    rows["boot_args"] = Region("DarwinBoot BootArgs.h", "boot_args", start, ARGS)
    rows["device_tree"] = Region("kernel.macho.adt", "device_tree", start + PAGE, tree_bytes)
    next_base = up(rows["device_tree"].end)
    for name in SIDECARS:
        if name in sidecars:
            # The unpacked RAMDisk mapping includes the trailing partial page.
            length = up(sidecars[name]) if name == "RAMDisk" else sidecars[name]
            rows[name] = Region("payload " + name, name, next_base, length)
            next_base = up(next_base + length)
    return rows, next_base


def build(found: Inventory, layout):
    """Return the checked map and ADT together. An uncertain layout yields neither."""
    fields(layout, "kind source environment kernel framebuffer firmware log dynamic sidecars"
           + " bank" * ("bank" in layout) + " record" * ("record" in layout), "layout")
    if "bank" in layout:
        found = with_banks(found, layout["bank"])
    require(layout["kind"] in ("synthetic", "handoff"), "unknown layout kind")
    require(layout["environment"] in ("main", "recoveryos", "ramdisk"), "unknown OS environment")
    sidecars = layout["sidecars"]
    require(type(sidecars) is dict and sidecars.keys() <= SIDECARS.keys(), "unknown sidecar")
    for name, size in sidecars.items():
        least, most = LIMITS[name]
        require(positive(size, name, most) >= least, f"{name}: too short")
    kernel = layout["kernel"]
    window = kernel_window(kernel)
    banks = dram_of(found, window)
    dram = banks[0]
    rows = external(found, layout)
    guarded = {}
    for name, row in rows.items():
        guard = protect(row)
        if name in OWNERS and any(OWNERS[name](other) and inside(row, other) for other in found.fixed):
            continue   # The reservation itself is in the list and keeps everything else away.
        if not name.startswith("fixed["):
            require(any(inside(guard, bank) for bank in banks), f"{name}: outside DRAM")
        guarded[name] = replace(guard, source=name)
    apart({**guarded, "window": window})
    nodes = add_handles(read_adt(generate_adt(dram, window, layout)))
    nodes = with_log(nodes, rows["log"].base, rows["log"].size)
    if "record" in rows:
        nodes = with_record(nodes, rows["record"].base, rows["record"].size)
    data = encode_adt(nodes)
    placed, top = image(kernel, len(data), sidecars)
    require(top <= window.end - BLOCK, "image leaves less than one block in the kernel window")
    rows.update(placed)
    guarded.update({name: replace(protect(row), source=name) for name, row in placed.items()})
    apart(guarded)
    ranges = {name: {**extent(row), "protected_base": guard.base, "protected_size": guard.size}
              for name, row in rows.items() for guard in [protect(row)]}
    return {"kind": layout["kind"], "source": layout["source"], "dram": extent(dram),
            "banks": [extent(bank) for bank in banks], "window": extent(window),
            "ranges": ranges, "top_of_kernel_data": top, "window_remaining": window.end - top,
            "framebuffer": layout["framebuffer"], "kernel_virtual": kernel["virtual_base"],
            "device_tree_virtual": kernel["virtual_base"] + placed["device_tree"].base - window.base,
            "adt_sha256": sha256(data).hexdigest()}, data


def write(tree, plan, output, synthetic=False):
    output = output.resolve()
    require(not output.is_relative_to(ROOT) and not output.exists(), "choose a new directory outside the repository")
    layout = tomllib.loads(plan.read_text("utf8"))
    require(layout.get("kind") == ("synthetic" if synthetic else "handoff"), "layout kind and --synthetic disagree")
    found = (inventory if synthetic else stock_inventory)(tree.read_bytes())
    report, data = build(found, layout)
    # Publish the pair only after all checks, without overwriting an earlier run.
    with tempfile.TemporaryDirectory(dir=output.parent) as folder:
        stage = Path(folder) / "layout"
        stage.mkdir()
        (stage / "kernel.macho.adt").write_bytes(data)
        (stage / "layout.json").write_text(json.dumps(report, indent=2) + "\n", "utf8")
        stage.rename(output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tree", type=Path, help="merged stock FDT or explicitly synthetic memory FDT")
    parser.add_argument("plan", type=Path, help="layout TOML")
    parser.add_argument("output", type=Path, help="new private directory outside this repository")
    parser.add_argument("--synthetic", action="store_true", help="only for made-up FDTs and synthetic layouts")
    args = parser.parse_args()
    try:
        write(args.tree, args.plan, args.output, args.synthetic)
        print(f"{'synthetic' if args.synthetic else 'handoff'}: layout.json and kernel.macho.adt")
    except (OSError, ValueError, Error) as error:
        sys.exit(str(error))


if __name__ == "__main__":
    main()
