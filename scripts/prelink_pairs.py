#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Prelink with the reviewed pairs of prelink_pairs.json. Takes the arguments of UniXNU's emit_prelink.py.

The pinned kit first pairs the functions and the data of the two kernels by itself. That result stays next to the
output as .map.json, as it does without this script. The table adds what the kit did not find, and corrects it only
where the table names the wrong symbol too. The unchanged emit_prelink.py gets the result with --fileset-map. The
record also gets the pointers into components that were left out, which tools/prelink_check.py compares with the table.
docs/prelink-check.md has the rules for the table.

This cannot be a fixture of the kit: the matcher starts from its fixtures, and with these pairs in them it lost others.
"""
import argparse
from bisect import bisect_right
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
import tempfile

KIT = Path(__file__).resolve().parents[1] / "kits/XnuPrelink"   # in the build tree of UniXNU
TABLE = Path(__file__).with_suffix(".json")
sys.path.insert(0, str(KIT))
from fileset_emit import validate_map
from fileset_match import EXEC_SEGMENTS, MATCHER_VERSION, match_images, matcher_signature
from kc_image import Image


def automatic(original, native, reference, saved):
    """The pairs that the kit finds, or those of an earlier run with the same three files and the same kit."""
    state = {"matcher_version": MATCHER_VERSION, "matcher_signature": matcher_signature(),
             "reference_sha256": sha256(reference).hexdigest()}
    if saved.is_file():
        pairs = json.loads(saved.read_text("utf8"))
        try:
            validate_map(original, native, pairs)
            if all(pairs.get(key) == value for key, value in state.items()):
                return pairs
        except ValueError:
            pass   # of other kernels
    pairs = match_images(original, native, reference_data=reference)
    saved.write_text(json.dumps(pairs, indent=2) + "\n", "utf8")
    return pairs


def own_reviews(inputs):
    """Every address that the kit has a review of: a function, an object or the site of one pointer."""
    records = [json.loads(path.read_text("utf8")) for path in (KIT / "fixtures").glob("fileset-*-symbols.json")]
    return {int(row["site" if group == "sites" else "original"], 16) for record in records
            if record["inputs"] == inputs for group in ("functions", "data", "sites") for row in record.get(group, [])}


def places(image):
    """Return a function that says what is at an address: a function, the name of a data segment, or None."""
    starts = set(image.function_starts())

    def place(address):
        name = next((s["name"] for s in image.segments if s["va"] <= address < s["va"] + s["size"]), None)
        return name if name not in EXEC_SEGMENTS else "function" if address in starts else None
    return place


def review(pairs, table, original, native):
    """Put the pairs of the table into those of the kit. Return a line for every pair of the kit that this corrects.

    Every fault is named at once, and the pairs stay as they are after one.
    """
    if sha256(original).hexdigest() != table["inputs"]["kernelcache_sha256"]:
        raise ValueError("The reviewed pairs are for another kernelcache")
    source, image = Image(original, Image(original).entries[table["inputs"]["entry"]][1]), Image(native)
    old, new, symbols = places(source), places(image), {}
    for address, names in image.symbols().items():
        for name in names:
            symbols.setdefault(name, []).append(address)

    rows = {group: [(int(row["original"], 16), row) for row in table[group]]
            for group in ("functions", "data", "unconfirmed")}
    listed = Counter(address for group in rows.values() for address, _ in group)
    wrong = [f"{address:#x} is listed {count} times" for address, count in listed.items() if count > 1]
    wrong += [f"{address:#x} has a review in the kit already"
              for address in sorted(listed.keys() & own_reviews(table["inputs"]))]

    reviewed = {}
    for group in ("functions", "data"):
        for address, row in rows[group]:
            symbol, here = row["native_symbol"], old(address)
            found = symbols.get(symbol, [])
            if here is None or (here == "function") != (group == "functions"):
                wrong.append(f"{address:#x} is {here or 'nothing'}, but is listed in {group}")
            elif group == "functions" and \
                    sha256(source.read(address, row["original_size"])).hexdigest() != row["original_sha256"]:
                wrong.append(f"{address:#x}: the function has other bytes")
            elif len(found) != 1:
                wrong.append(f"{address:#x}: the native kernel has {len(found)} symbols {symbol}")
            elif here != new(found[0]):
                wrong.append(f"{address:#x} is {here}, but {symbol} is {new(found[0]) or 'nothing'}")
            else:
                reviewed[address] = found[0], row
    owners = {}
    for address, (target, row) in reviewed.items():
        first = reviewed.get(int(row.get("copy_of", "0"), 16))
        if "copy_of" not in row:
            owners.setdefault(target, []).append(address)
        elif first is None or first[0] != target or "copy_of" in first[1]:
            wrong.append(f"{address:#x} is no copy of {row['copy_of']}, which has another counterpart or none")
    wrong += [f"{target:#x} is the counterpart of {' and '.join(map(hex, several))}"
              for target, several in owners.items() if len(several) > 1]

    lines, seen = [], {**pairs["functions"], **pairs["data"]}
    for key, pair in seen.items():
        address, target, name = int(key, 16), int(pair["native"], 16), pair.get("name")
        if address not in reviewed:
            # The pure leaves of the kit are pairs by what they do, so they may share a counterpart.
            if target in owners and pair.get("how") != "pure-leaf":
                wrong.append(f"{address:#x}: the kit took {name}, which the table has for {owners[target][0]:#x}")
        elif target != reviewed[address][0]:
            row = reviewed[address][1]
            if target not in symbols.get(row.get("automatic"), []):
                wrong.append(f"{address:#x}: the kit took {name}, the table has {row['native_symbol']}")
            lines.append(f"{address:#x} changes from {name} to {row['native_symbol']}")
    if wrong:
        raise ValueError("The reviewed pairs do not fit these kernels:\n  " + "\n  ".join(wrong))

    for address, (target, row) in reviewed.items():
        group = "functions" if old(address) == "function" else "data"
        pairs[group][hex(address)] = {"native": hex(target), "name": row["native_symbol"], "how": "reviewed"}
    return lines


def left_out(original, closure):
    """Return the pointers of the components in the closure that lead to another component, as address and target.

    The emitter keeps the old value of such a pointer without a word. Something else may be there by then.
    """
    cache = Image(original)
    extents = sorted((segment["va"], segment["va"] + segment["size"], name)
                     for name, (_, at) in cache.entries.items() for segment in Image(original, at).segments
                     if segment["size"] and segment["name"] != "__LINKEDIT")
    starts = [start for start, _, _ in extents]

    def owner(address):
        start, end, name = extents[bisect_right(starts, address) - 1]
        return name if start <= address < end else None

    return {hex(site): hex(target) for site, (target, *_) in sorted(cache.fixups().items())
            if owner(site) in closure and owner(target) not in {*closure, "com.apple.kernel"}}


def main():
    parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    for name in ("--kernel", "--prelinked", "--output", "--fileset-reference"):
        parser.add_argument(name, type=Path, required=True)
    options, _ = parser.parse_known_args()
    original, native = options.prelinked.read_bytes(), options.kernel.read_bytes()
    saved, record = options.output.with_suffix(".map.json"), options.output.with_suffix(".json")
    pairs = automatic(original, native, options.fileset_reference.read_bytes(), saved)
    table = json.loads(TABLE.read_text("utf8"))
    try:
        lines = review(pairs, table, original, native)
    except ValueError as error:
        sys.exit(str(error))
    count = len(table["functions"]) + len(table["data"])
    print("\n  ".join([f"reviewed pairs: {count}, automatic pairs corrected: {len(lines)}", *lines]), flush=True)
    with tempfile.TemporaryDirectory() as folder:
        final = Path(folder) / "pairs.json"
        final.write_text(json.dumps(pairs), "utf8")
        done = subprocess.run([sys.executable, KIT / "emit_prelink.py", *sys.argv[1:], "--fileset-map", final])
    if record.is_file():   # also after a failure, with the gaps
        report = json.loads(record.read_text("utf8"))
        report.update(map=str(saved.resolve()), reviewed_pairs_sha256=sha256(TABLE.read_bytes()).hexdigest(),
                      reviewed_pairs_corrected=lines, left_out=left_out(original, report["closure"] or ()))
        record.write_text(json.dumps(report, indent=2) + "\n", "utf8")
    return done.returncode


if __name__ == "__main__":
    sys.exit(main())
