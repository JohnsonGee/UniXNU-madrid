# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Read back a prelinked kernel collection and the JSON record of its emitter offline (K4).

Exit status: 0 passed, 1 refused, 2 wrong arguments, 3 consistent, but no verdict without --max-span.
"""
import argparse
from hashlib import sha256
from itertools import islice
import json
from pathlib import Path
import re
import struct
import sys
from typing import NamedTuple
from xml.parsers.expat import ExpatError

from build import UNIXNU
from hid_target import LC_FILESET_ENTRY, MH_FILESET, MH_KEXT_BUNDLE, VM_PROT_EXECUTE, Refused, image_at, require
from memory_map import Region, disjoint

sys.path.insert(0, str(UNIXNU / "kits/XnuPrelink"))
try:
    from fileset_emit import prelink_info
finally:
    sys.path.pop(0)

KERNEL, COLLECTION = "com.apple.kernel", "collection"
PAGE, MAX = 1 << 14, (1 << 64) - 1
MH_EXECUTE, LC_UNIXTHREAD, MH_DYLIB_IN_CACHE = 2, 5, 1 << 31
NO_CODE = (0, MAX, (1 << 63) - 1)   # load addresses that rebase_collection() keeps: a component without an executable
# DarwinBoot.c of the pinned UniXNU: KERNEL_LIMIT, MAX_SEGMENTS, WINDOW_SIZE and the span that ParseKernelHeader
# accepts. Everything that this function and ParseKernel refuse is refused here too. tests/test_prelink_check.py
# compares both, condition by condition.
FILE_LIMIT, SEGMENT_LIMIT, WINDOW = 256 << 20, 64, 256 << 20
SPAN_LIMIT = WINDOW - (2 << 20)
PINS = ("kernelcache_sha256", "native_sha256")


class Segment(NamedTuple):
    owner: str
    segment: str
    va: int
    size: int
    fileoff: int
    filesize: int
    protection: int

    @property
    def name(self):
        return f"{self.owner} {self.segment}"

    def memory(self):
        return Region(self.name, "addresses", self.va, self.size)

    def file(self):
        return Region(f"{self.name} (file range)", "file", self.fileoff, self.filesize)

    def extent(self):
        # A JSON number of this size loses its low bits in many readers.
        return dict(name=self.segment, va=hex(self.va), size=self.size, fileoff=self.fileoff, filesize=self.filesize)


def repeated(data):
    """The name that made image_at() stop. It has checked every command up to this one."""
    seen, at = set(), 32
    while True:
        command, length = struct.unpack_from("<II", data, at)
        if command == LC_FILESET_ENTRY:
            start = at + struct.unpack_from("<I", data, at + 24)[0]
            name = data[start:data.index(b"\0", start)]
            if name in seen:
                return name.decode("utf8", "replace")
            seen.add(name)
        at += length


def read(data, at, kind, owner):
    try:
        image = image_at(data, at, kind)
    except Refused as error:
        detail = f" {repeated(data)}" if str(error) == "ambiguous fileset entry" else ""
        raise Refused(f"{owner}: {error}{detail}") from None
    subtype = header(image)[0]
    require(kind == MH_KEXT_BUNDLE or subtype & 0xffffff == 2, f"{owner}: CPU subtype {subtype:#x}, expected arm64e")
    return image


def header(image):
    """CPU subtype with its capability bits, and flags."""
    return struct.unpack_from("<I12xI", image.data, image.at + 8)


def segments(image, owner):
    """Check the extents of each segment on its own, before any of them is compared with another."""
    rows, sections = [], iter(image.sections)
    for item in image.segments:
        command = item["command_offset"]
        protection, count = struct.unpack_from("<2I", image.data, command + 60)
        row = Segment(owner, item["name"], item["va"], item["size"], item["fileoff"], item["filesize"], protection)
        require(row.segment not in {other.segment for other in rows}, f"{row.name}: repeated segment")
        require(row.va + row.size <= MAX and row.fileoff + row.filesize <= MAX, f"{row.name}: range overflows, "
                f"{row.size:#x} bytes at {row.va:#x}, {row.filesize:#x} bytes at {row.fileoff:#x} of the file")
        require(row.filesize <= row.size,
                f"{row.name}: more bytes in the file than in memory, {row.filesize:#x} and {row.size:#x}")
        require(row.fileoff + row.filesize <= len(image.data),
                f"{row.name}: file range ends after the image, {row.fileoff + row.filesize:#x} of {len(image.data):#x}")
        for section in islice(sections, count):
            # The emitter moves the root segments, but keeps the sizes of their sections.
            require(owner == COLLECTION or row.va <= section["va"]
                    and section["va"] + section["size"] <= row.va + row.size,
                    f"{row.name}: section {section['name']} outside its segment")
        rows.append(row)
    if owner in (COLLECTION, KERNEL):
        # With this many, the loader refuses the next segment command, even if that is empty.
        count = sum(row.size > 0 for row in rows[:-1])
        require(count < SEGMENT_LIMIT, f"{owner}: a segment after {count} others, DarwinBoot accepts {SEGMENT_LIMIT}")
        base = min((row.va for row in rows if row.size), default=0)
        require(base <= MAX - WINDOW, f"{owner}: starts at {base:#x}, DarwinBoot accepts {MAX - WINDOW:#x}")
    return rows


def inside(row, roots):
    """The loader copies only the root segments, so both ranges of a component have to follow one of them."""
    for root in roots:
        if root.va <= row.va and row.va + row.size <= root.va + root.size:
            offset = row.va - root.va
            require(not row.filesize or row.fileoff == root.fileoff + offset
                    and offset + row.filesize <= root.filesize, f"{row.name}: file range differs from {root.name}, "
                    f"{row.filesize:#x} bytes at {row.fileoff:#x}, but {max(root.filesize - offset, 0):#x} at "
                    f"{root.fileoff + offset:#x}")
            return root
    raise Refused(f"{row.name}: addresses outside the collection, {row.va:#x} to {row.va + row.size:#x}")


def aligned(row, granule=PAGE):
    require(not row.va % PAGE and not row.size % granule and not row.fileoff % PAGE,
            f"{row.name}: not aligned to pages of 16 KiB, {row.size:#x} bytes at {row.va:#x}, file {row.fileoff:#x}")


def listed(cache):
    """Component entries of __PRELINK_INFO by bundle identifier."""
    found = {}
    try:
        for row in prelink_info(cache)[1]["_PrelinkInfoDictionary"]:
            name = row["CFBundleIdentifier"]
            address = row.get("_PrelinkExecutableLoadAddr", 0) & MAX
            needs = set(row.get("OSBundleLibraries") or {})
            require(type(name) is str and name, "__PRELINK_INFO: invalid bundle identifier")
            require(name not in found, f"{name}: listed twice in __PRELINK_INFO")
            found[name] = None if address in NO_CODE else address, needs
    except Refused:
        raise
    except (StopIteration, ValueError, LookupError, TypeError, AttributeError, RecursionError, ExpatError):
        raise Refused("__PRELINK_INFO: missing or unreadable component list") from None
    return found


def check_stage(record):
    """Only a complete fileset record of the emitter describes a prelinked kernel."""
    require(type(record) is dict, "record: expected a JSON object")
    require(record.get("mode") != "native-only" and not record.get("prelink_skipped"),
            "record: native-only staging (--skip-prelink) is not a prelinked kernel")
    require(record.get("format") == "MH_FILESET", "record: expected the MH_FILESET record of emit_prelink.py")
    require(record.get("allow_missing") is False and record.get("stub_symbol", "") is None,
            "record: experimental output of --allow-missing")
    for kind in ("missing", "stubbed"):
        owners = record.get(kind)
        require(type(owners) is dict, f"record: no list of {kind} references")
        require(not owners, f"record: {kind} kernel references in {', '.join(sorted(owners))}")
    require(record.get("mapping_complete") is True and record.get("candidate_written") is True,
            "record: incomplete prelink")
    require(record.get("page_size") == PAGE, "record: kernel pages are not 16 KiB")


def check_bytes(record, data, pins):
    require(type(record.get("candidate_bytes")) is int and record["candidate_bytes"] == len(data),
            f"record: candidate_bytes differs from the image of {len(data)} bytes")
    digest = sha256(data).hexdigest()
    require(record.get("candidate_sha256") == digest, "record: candidate_sha256 differs from the image")
    inputs = record.get("inputs")
    require(type(inputs) is dict, "record: no inputs")
    for name in PINS:
        value = inputs.get(name)
        require(type(value) is str and re.fullmatch("[0-9a-f]{64}", value), f"record: invalid {name}")
        require(pins.get(name) in (None, value), f"record: {name} is not the expected input")
    return digest, {name: inputs[name] for name in PINS}


def check_components(cache, record, roots):
    """Compare the record, the property list and the fileset entries, and demand the closure of the roots."""
    components = listed(cache)
    closure = record.get("closure")
    require(type(closure) is list and all(type(name) is str for name in closure),
            "record: no component closure, was [kernel.prelink] roots empty?")
    require(len(closure) == len(set(closure)), "record: repeated component in the closure")
    for name in roots:
        if name.startswith("!"):
            require(name[1:] not in components, f"{name[1:]}: excluded, but present")
        else:
            require(name in components, f"{name}: required component missing")
    for name in sorted(components.keys() ^ set(closure)):
        raise Refused(f"{name}: component differs between __PRELINK_INFO and the record")
    for name, (address, needs) in components.items():
        for other in sorted(needs - components.keys()):
            raise Refused(f"{other}: component missing, needed by {name}")
        require(address is None or name in cache.entries, f"{name}: component has no fileset entry")
        # The address in the list is still that of the kernel which the emitter replaced.
        require(name == KERNEL or address == cache.entries.get(name, (None,))[0],
                f"{name}: load address differs from its fileset entry")
    for name in sorted(cache.entries.keys() - components.keys() - {KERNEL}):
        raise Refused(f"{name}: fileset entry missing from __PRELINK_INFO")
    return sorted(components.keys() - cache.entries.keys())


def check_segments(cache):
    """Return the root segments, the segments of each component and the kernel's own header."""
    roots = segments(cache, COLLECTION)
    loaded = [row for row in roots if row.size]
    for row in loaded:
        aligned(row)
    disjoint([row.memory() for row in loaded])
    disjoint([row.file() for row in loaded if row.filesize])
    components, mapped, kernel = {}, [], None
    for name, (address, at) in cache.entries.items():
        require(not at % 8, f"{name}: header is not aligned, {at:#x}")
        image = read(cache.data, at, MH_EXECUTE if name == KERNEL else MH_KEXT_BUNDLE, name)
        if name == KERNEL:
            kernel, (subtype, flags), expected = image, header(image), header(cache)[0]
            require(subtype == expected, f"{name}: CPU subtype {subtype:#x}, but {expected:#x} in the {COLLECTION}")
            require(flags & MH_DYLIB_IN_CACHE, f"{name}: header flags {flags:#x} without {MH_DYLIB_IN_CACHE:#x}")
        rows = components[name] = segments(image, name)
        require(any((row.va, row.fileoff) == (address, at) and row.filesize >= 32 for row in rows),
                f"{name}: fileset entry does not point to its header, no segment has it at {address:#x}, file {at:#x}")
        for row in rows:
            if not row.size:
                continue
            root = inside(row, loaded)
            if name == KERNEL:
                require(not row.protection & ~root.protection,
                        f"{row.name}: protection {row.protection:#x}, but {root.protection:#x} in {root.name}")
                # The header may end at a page of 4 KiB, before the next component in the same read-only segment.
                aligned(row, 1 << 12 if row.segment == "__TEXT" else PAGE)
            if row.segment != "__LINKEDIT":   # shared by all components
                mapped.append(row.memory())
        if name == KERNEL:
            disjoint([row.memory() for row in rows if row.size])
    disjoint(mapped)
    return roots, components, kernel


def number(text):
    return int(text, 16)


def check_placement(cache, record, kernel):
    """Compare the addresses that the emitter recorded with the load commands of the image."""
    try:
        stats = record["statistics"]
        base, link = number(record["collection_base"]), number(record["native_link_address"])
        entry = number(stats["native_base"]), number(stats["native_fileoff"])
        placed = {name: (number(row["new"]), number(row["size"])) for name, row in stats["segment_layout"].items()}
    except (LookupError, TypeError, ValueError, AttributeError):
        raise Refused("record: missing or invalid addresses") from None
    require(base == link == cache.base, "record: collection base differs from the image")
    require(entry == cache.entries[KERNEL], f"record: {KERNEL} is at another place in the image")
    for name in sorted(placed.keys() ^ {row.segment for row in kernel}):
        raise Refused(f"{KERNEL} {name}: segment differs between the record and the image")
    for row in kernel:
        address, size = placed[row.segment]
        # The emitter puts its own tables after the native __LINKEDIT.
        require(row.va == address and (row.size == size or row.segment == "__LINKEDIT" and row.size > size),
                f"{row.name}: address or size differs from the record")


def check_left_out(cache, record, roots, reviewed):
    """Compare the pointers into components that were left out with the reviewed ones, both with original addresses.

    Only the original file says whose address a pointer has, so scripts/prelink_pairs.py puts them into the record. The
    emitter does not change them. In the image they may lead to another component, to the kernel or to nothing.
    """
    found = record.get("left_out")
    if found is None:
        require(not any(name.startswith("!") for name in roots),
                "record: does not say which pointers lead to an excluded component")
        found = {}
    try:
        found = {number(site): number(target) for site, target in found.items()}
        slide = number(record["collection_slide"]) if found else 0
    except (LookupError, TypeError, ValueError, AttributeError):
        raise Refused("record: invalid pointers to components that were left out") from None
    for site, target in sorted(found.items() - reviewed.items()):
        raise Refused(f"{site:#x}: points to {target:#x} in a component that was left out, and nobody reviewed that")
    for site, target in sorted(reviewed.items() - found.items()):
        raise Refused(f"{site:#x}: the reviewed pointer to {target:#x} is not in the record")
    try:
        pointers = cache.fixups() if found else {}
    except (ValueError, IndexError, struct.error):
        raise Refused(f"{COLLECTION}: unreadable pointers") from None
    for site, target in found.items():
        require(pointers.get(site + slide & MAX, (None,))[0] == target + slide & MAX,
                f"{site:#x}: the image has another pointer than the record")
    return [dict(site=hex(site), target=hex(target)) for site, target in sorted(found.items())]


def entry_point(image, rows, owner):
    threads = [(at, length) for command, at, length in image.commands if command == LC_UNIXTHREAD]
    require(len(threads) == 1, f"{owner}: no single entry point, {len(threads)} LC_UNIXTHREAD")
    (at, length), = threads
    found = length, *(struct.unpack_from("<2I", image.data, at + 8) if length >= 16 else ())
    require(found == (288, 6, 68),
            f"{owner}: LC_UNIXTHREAD has length, flavor and count {found}, expected {(288, 6, 68)}")
    address, = struct.unpack_from("<Q", image.data, at + 272)
    require(not address % 4, f"{owner}: entry point {address:#x} is not aligned to 4 bytes")
    require(any(row.protection & VM_PROT_EXECUTE and row.va <= address < row.va + row.filesize for row in rows),
            f"{owner}: entry point {address:#x} outside executable code")
    return address


def room(used, limit, source):
    return dict(used=used, limit=limit, remaining=limit - used, source=source)


def check_space(cache, rows, budget):
    """Two limits come from the loader. What this board can give to the kernel has to be supplied with its source."""
    loaded = sorted((row for row in rows if row.size), key=lambda row: row.va)
    base, last = loaded[0].va, loaded[-1]
    require(base == cache.base, f"{loaded[0].name}: at {base:#x}, below the collection header at {cache.base:#x}")
    span, size = last.va + last.size - base, len(cache.data)
    space = {"file": room(size, FILE_LIMIT, "DarwinBoot.c KERNEL_LIMIT"),
             "loader_span": room(span, SPAN_LIMIT, "DarwinBoot.c ParseKernelHeader")}
    if budget:
        space["board_span"] = room(span, *budget)
    for name, item in space.items():
        require(item["remaining"] >= 0,
                f"{last.name}: {name} of {item['used']} bytes exceeds {item['limit']} ({item['source']})")
    return base, span, space


def check(data, record, roots, budget=None, pins=None, left_out=()):
    """Return the report. BUDGET is the limit of the loaded span and its source. Without it there is no verdict.

    LEFT_OUT has the rows of scripts/prelink_pairs.json about pointers into components that are not in the image."""
    check_stage(record)
    pins = pins or {}
    digest, inputs = check_bytes(record, data, pins)
    cache = read(data, 0, MH_FILESET, COLLECTION)
    require(KERNEL in cache.entries, f"{KERNEL}: required component missing")
    # Ranges first: a truncated file is then reported by the segment that it cuts.
    rows, components, kernel = check_segments(cache)
    codeless = check_components(cache, record, roots)
    check_placement(cache, record, components[KERNEL])
    dangling = check_left_out(cache, record, roots, {number(row["site"]): number(row["target"]) for row in left_out})
    entry = entry_point(kernel, components[KERNEL], KERNEL)
    start = entry_point(cache, rows, COLLECTION)
    require(start == entry, f"{COLLECTION}: starts at another address than {KERNEL}, {start:#x} and {entry:#x}")
    base, span, space = check_space(cache, rows, budget)
    return {"result": "passed" if budget else "no-verdict", "format": "MH_FILESET", "page_size": PAGE,
            "sha256": digest, "bytes": len(data), "inputs": inputs,
            "matched_inputs": [name for name in PINS if pins.get(name)],
            "virtual_base": hex(base), "span": span, "entry": hex(entry), "space": space,
            "segments": [row.extent() for row in rows],
            "components": [dict(id=name, va=hex(cache.entries[name][0]), fileoff=cache.entries[name][1],
                                segments=[row.extent() for row in components[name]]) for name in sorted(components)],
            "codeless_components": codeless, "left_out": dangling}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("image", type=Path, help="prelinked kernel.macho")
    parser.add_argument("--record", type=Path, help="record of the emitter, by default IMAGE with the suffix .json")
    parser.add_argument("--root", action="append", required=True, metavar="BUNDLE",
                        help="required component, as in [kernel.prelink] roots. !BUNDLE has to be absent")
    parser.add_argument("--max-span", nargs=2, metavar=("BYTES", "SOURCE"),
                        help="bytes that the board leaves for the loaded kernel, and where that number comes from")
    for name in PINS:
        parser.add_argument("--" + name.replace("_", "-"), metavar="HEX", help="expected input of the emitter")
    parser.add_argument("--pairs", type=Path, metavar="JSON",
                        help="scripts/prelink_pairs.json, if the image may point to components that were left out")
    args = parser.parse_args()
    budget = None
    if args.max_span:
        try:
            budget = int(args.max_span[0], 0), args.max_span[1].strip()
        except ValueError:
            parser.error("--max-span: invalid number")
        if budget[0] <= 0 or not budget[1]:
            parser.error("--max-span needs a positive number and its source")
    try:
        data = args.image.read_bytes()
        record = json.loads((args.record or args.image.with_suffix(".json")).read_text("utf8"))
        left_out = json.loads(args.pairs.read_text("utf8"))["left_out"] if args.pairs else ()
    except (OSError, ValueError, KeyError, RecursionError):
        sys.exit("K4: cannot read the image, its JSON record or the reviewed pairs")
    try:
        report = check(data, record, args.root, budget, {name: getattr(args, name) for name in PINS}, left_out)
    except ValueError as error:
        sys.exit(f"K4: {error}")
    print(json.dumps(report, indent=2))
    left = min(item["remaining"] for name, item in report["space"].items() if name != "file")
    print(f"K4: {report['result']}, {len(report['components'])} components with code, {report['span']} bytes loaded, "
          f"{left} left" + ("" if budget else ". Give --max-span for a verdict"), file=sys.stderr)
    return 0 if budget else 3


if __name__ == "__main__":
    sys.exit(main())
