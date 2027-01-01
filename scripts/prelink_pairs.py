#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Prelink with the reviewed pairs of prelink_pairs.json. Takes the arguments of UniXNU's emit_prelink.py.

The pinned kit first pairs the functions and the data of the two kernels by itself. That result stays next to the
output as .map.json, as it does without this script. Then each pair of the table takes the place of the automatic one,
and the unchanged emit_prelink.py gets the result with --fileset-map. docs/prelink-check.md has the rules for the table.

This cannot be a fixture of the kit: the matcher starts from its fixtures, and with these pairs in them it lost others.
"""
import argparse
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


def places(image):
    """Return a function that says what is at an address: a function, the name of a data segment, or None."""
    starts = set(image.function_starts())

    def place(address):
        name = next((s["name"] for s in image.segments if s["va"] <= address < s["va"] + s["size"]), None)
        return name if name not in EXEC_SEGMENTS else "function" if address in starts else None
    return place


def review(pairs, table, original, native):
    """Put the pairs of the table into those of the kit. Return a line for every automatic pair that this changes."""
    if sha256(original).hexdigest() != table["kernelcache_sha256"]:
        raise ValueError("The reviewed pairs are for another kernelcache")
    old = places(Image(original, Image(original).entries["com.apple.kernel"][1]))
    image = Image(native)
    new, symbols = places(image), {}
    for address, names in image.symbols().items():
        for name in names:
            symbols.setdefault(name, []).append(address)

    wrong, reviewed = [], {}
    rows = [(int(row["original"], 16), row) for row in table["pairs"]]
    listed = Counter([address for address, _ in rows] + [int(row["original"], 16) for row in table["unconfirmed"]])
    wrong += [f"{address:#x} is listed {count} times" for address, count in listed.items() if count > 1]
    for address, row in rows:
        found = symbols.get(row["symbol"], [])
        if len(found) != 1:
            wrong.append(f"{address:#x}: the native kernel has {len(found)} symbols {row['symbol']}")
        elif old(address) is None or old(address) != new(found[0]):
            wrong.append(f"{address:#x} is {old(address) or 'nothing'}, but {row['symbol']} is {new(found[0]) or 'nothing'}")
        else:
            reviewed[address] = found[0], row["symbol"]
    shared = Counter(target for target, _ in reviewed.values())
    wrong += [f"{address:#x}: {symbol} is the counterpart of another address too"
              for address, (target, symbol) in reviewed.items() if shared[target] > 1]
    if wrong:
        raise ValueError("The reviewed pairs do not fit these kernels:\n  " + "\n  ".join(wrong))

    lines = []
    for group in ("functions", "data"):
        for key, pair in list(pairs[group].items()):
            address, target = int(key, 16), int(pair["native"], 16)
            # A counterpart that belongs to a reviewed address was wrong here. Without a pair, the prelink stops if a
            # component uses the address. The pure leaves of the kit are pairs by what they do, so they may share one.
            if address not in reviewed and target in shared and pair.get("how") != "pure-leaf":
                lines.append(f"{address:#x} loses {pair.get('name')}")
                del pairs[group][key]
            elif address in reviewed and target != reviewed[address][0]:
                lines.append(f"{address:#x} changes from {pair.get('name')} to {reviewed[address][1]}")
    for address, (target, symbol) in reviewed.items():
        group = "functions" if old(address) == "function" else "data"
        pairs[group][hex(address)] = {"native": hex(target), "name": symbol, "how": "reviewed"}
    return lines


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
    print("\n  ".join([f"reviewed pairs: {len(table['pairs'])}, automatic pairs changed: {len(lines)}", *lines]),
          flush=True)
    with tempfile.TemporaryDirectory() as folder:
        final = Path(folder) / "pairs.json"
        final.write_text(json.dumps(pairs), "utf8")
        done = subprocess.run([sys.executable, KIT / "emit_prelink.py", *sys.argv[1:], "--fileset-map", final])
    if record.is_file():   # also after a failure, with the gaps
        report = json.loads(record.read_text("utf8"))
        report.update(map=str(saved.resolve()), reviewed_pairs_sha256=sha256(TABLE.read_bytes()).hexdigest())
        record.write_text(json.dumps(report, indent=2) + "\n", "utf8")
    return done.returncode


if __name__ == "__main__":
    sys.exit(main())
