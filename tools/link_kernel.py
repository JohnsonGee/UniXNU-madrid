# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Build and check the native Madrid DEVELOPMENT kernel without fetching an IPSW."""
import hashlib
import json
from pathlib import Path
import re
import struct
import subprocess
import sys

from build import ROOT, SOC, TRIPLE, UNIXNU
import iokit
from tree import require

LIBRARIES = ("libmdr.a", "libmdr-charging.a")
OBJECTS = ("MdrPeripherals.o", "MdrBattery.o", "MdrDigitizer.o", "IOHIDBindings.o")


def check_map(text):
    """Find the actual object inputs in Apple's linker map, ignoring dead symbol names."""
    inputs = set()
    in_files = False
    for line in text.splitlines():
        if line.startswith("#"):
            in_files = line.strip() == "# Object files:"
        elif in_files and (match := re.match(r"^\[\s*\d+\]\s+(.+)$", line)):
            name = Path(match[1]).name
            # Both lib.a(member.o) and lib.a[ordinal](member.o) occur in ld maps.
            member = re.fullmatch(r"(.+\.a)(?:\[\d+\])?\(.+\.o\)", name)
            inputs.add(member[1] if member else name)
    missing = set(LIBRARIES + OBJECTS) - inputs
    require(not missing, f"missing Madrid link inputs: {sorted(missing)}")


def check_symbols(objects, defined, undefined):
    iokit.audit(objects)
    needed = {"_mdr_board_matches", "_linux_installed", iokit.hid.CONSTRUCTOR}
    for name in ("MdrPeripherals", "MdrBattery", "MdrDigitizer"):
        needed.add(f"__ZTV{len(name)}{name}")
    needed.update(objects["IOHIDBindings"]["defined"])
    needed.update(s for s in objects["MdrPeripherals"]["undefined"] if "mdr_digitizer_" in s)
    require(not needed - defined, f"missing from kernel: {sorted(needed - defined)}")
    require(not undefined, f"undefined in native kernel: {sorted(undefined)}")
    return sorted(needed)


def verify(work):
    out = work / "tree/build/madrid"
    kernel = work / "kernel/kernel.macho"
    stage = json.loads(kernel.with_suffix(".json").read_text())
    data = kernel.read_bytes()
    magic, cpu, subtype, kind = struct.unpack_from("<4I", data)
    require((magic, cpu, subtype & 255, kind) == (0xfeedfacf, 0x100000c, 2, 2), "expected arm64e MH_EXECUTE")
    digest = hashlib.sha256(data).hexdigest()
    require(stage["mode"] == "native-only" and stage["prelink_skipped"] and
            digest == stage["candidate_sha256"] == stage["native_sha256"], "unexpected native kernel")
    check_map((out / "kernel.map").read_text())
    report = json.loads((out / "iokit.json").read_text())
    require(report["target"] == TRIPLE and report["sources"] == iokit.pins(), "IOKit build inputs")
    nm = iokit.DRIVER["nm"]
    names = check_symbols(report["symbols"], nm(kernel, "-U"), nm(kernel, "-u"))
    print(json.dumps(dict(mode=stage["mode"], sha256=digest, bytes=len(data), target=TRIPLE,
                          inputs=LIBRARIES + OBJECTS, verified_symbols=names), indent=2))


def build():
    args = ["-D", str(ROOT), "--out", str(ROOT / "build/unixnu"), "--local-module", f"soc:sm8975={SOC}"]
    driver = UNIXNU / "unixnu"
    subprocess.run([driver, "defconfig", "madrid_defconfig", *args], cwd=UNIXNU, check=True)
    ctx = iokit.cli.Context(iokit.cli.parser().parse_args(["status", *args]))
    out = ctx.tree / "build/madrid"
    # A previous link map or object manifest must never satisfy a new build.
    for name in ("kernel.map", "iokit.json"):
        (out / name).unlink(missing_ok=True)
    try:
        subprocess.run([driver, "build", "kernel", "--skip-prelink", *args], cwd=UNIXNU, check=True)
    finally:
        if (out / "iokit.json").is_file():
            print((out / "iokit.json").read_text(), flush=True)
    verify(ctx.work)


if __name__ == "__main__":
    if sys.platform != "darwin":
        sys.exit("The native Madrid kernel build requires Xcode on macOS.")
    require(iokit.git(UNIXNU, "rev-parse", "HEAD") == iokit.CORE_PIN[1], "UniXNU revision")
    build()
