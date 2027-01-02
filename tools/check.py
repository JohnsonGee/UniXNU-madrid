#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Run every check of this repository.

usage: check.py [-j JOBS] [NAME ...]

Without names it checks the source rules and the generated board data, builds the board code for the
kernel and runs all tests. With names, such as "supply links", it runs only those test files. Tests that
need the vendor's modules are skipped without MDR_MODULES and MDR_TREE, and those that start the UEFI in
QEMU without MDR_FIRMWARE, see docs/testing.md.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

from build import INCLUDE, PACKAGE, ROOT

NOTICE = ("SPDX-License-Identifier: MPL-2.0", "Copyright (c) 20")
SOURCES = (".c", ".cpp", ".h", ".inc", ".S", ".py", ".dts", ".dtsi", ".toml", ".dsc", ".fdf", ".inf")
BINARIES = (".mbn", ".mdt", ".elf", ".img", ".ko", ".dtb", ".fw", ".bin", ".dmg", ".im4p", ".a", ".o")
# A folder of package/ may include the folders that it is built on. Kits and UniXNU are open to all.
BUILT_ON = {"board": set(), "power": {"board"}, "links": {"board", "power"}, "touch": {"board", "power"},
            "charging": {"board", "power"}, "uefi": set(), "install": {"links"}, "display": {"board"},
            "remote": {"board", "power"},
            "iokit": {"board", "power", "links", "touch", "charging", "display", "remote"}}


def source_rules():
    """Return what is wrong with the files of the repository."""
    wrong = []
    names = subprocess.run(["git", "ls-files", "-co", "--exclude-standard"], cwd=ROOT, capture_output=True, text=True,
                           check=True).stdout.splitlines()
    for name in names:
        path = ROOT / name
        if not path.is_file():
            continue
        if path.suffix in BINARIES or path.stat().st_size > 400000:
            wrong.append(f"{name}: firmware and generated files stay outside")
        elif path.suffix in SOURCES and not all(part in path.read_text("utf8")[:400] for part in NOTICE):
            wrong.append(f"{name}: no license notice")
    for path in sorted(p for p in PACKAGE.rglob("*") if p.suffix in (".c", ".cpp", ".h")):
        folder, where = path.relative_to(PACKAGE).parts[0], path.relative_to(ROOT).as_posix()
        if folder not in BUILT_ON:
            wrong.append(f"{where}: unknown folder")
            continue
        for include in re.findall(r'#include "([^"]+)"', path.read_text("utf8")):
            other = include.split("/")[0]
            if other in BUILT_ON and other not in BUILT_ON[folder] | {folder}:
                wrong.append(f"{where}: {folder} is not built on {other}")
            if not any((base / include).is_file() for base in INCLUDE):
                wrong.append(f"{where}: there is no {include}")
    for name in names:
        # Links between the pages and into the code
        if name.endswith(".md") and (ROOT / name).is_file():
            for target in re.findall(r"\]\((?!https?://|#)([^)#\s]+)", (ROOT / name).read_text("utf8")):
                if not (ROOT / name).parent.joinpath(target).exists():
                    wrong.append(f"{name}: there is no {target}")
    return wrong


def run(command, folder=ROOT):
    begin = time.monotonic()
    done = subprocess.run([sys.executable, *command], cwd=folder, capture_output=True, text=True, errors="replace")
    return done.returncode, done.stdout, done.stderr, time.monotonic() - begin


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("-j", "--jobs", type=int, default=min(6, os.cpu_count() or 1))
    parser.add_argument("names", nargs="*")
    options = parser.parse_args()
    failed = False
    tests = {path.stem.removeprefix("test_"): path for path in sorted((ROOT / "tests").rglob("test_*.py"))}
    if options.names:
        if unknown := set(options.names) - tests.keys():
            parser.error(f"no test for {', '.join(sorted(unknown))}")
        tests = {name: tests[name] for name in options.names}
    else:
        wrong = source_rules()
        print("\n".join([*wrong, f"source rules: {'failed' if wrong else 'ok'}"]), flush=True)
        failed = bool(wrong)
        with tempfile.TemporaryDirectory() as out:
            for name, command in (("board data", ["tools/board.py"]), ("kernel objects", ["tools/build.py", out])):
                code, _, log, seconds = run(command)
                print(f"{name}: {'failed' if code else 'ok'}, {seconds:.0f} s", flush=True)
                if code:
                    failed = True
                    print(log)
    total = skipped = 0
    with ThreadPoolExecutor(options.jobs) as pool:
        for name, (code, _, log, seconds) in zip(tests, pool.map(lambda p: run([p.name], p.parent), tests.values())):
            count, skips = re.search(r"^Ran (\d+) test", log, re.M), re.search(r"skipped=(\d+)", log)
            total += int(count[1]) if count else 0
            skipped += int(skips[1]) if skips else 0
            print(f"test_{name}: {'failed' if code else 'ok'}, {count[1] if count else 0} tests"
                  f"{f', {skips[1]} skipped' if skips else ''}, {seconds:.0f} s", flush=True)
            if code or not count:
                failed = True
                print(log)
    print(f"{total} tests, {skipped} skipped, {'FAILED' if failed else 'all passed'}")
    return failed


if __name__ == "__main__":
    sys.exit(main())