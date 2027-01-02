# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Build and check the native Madrid DEVELOPMENT kernel without fetching an IPSW."""
import hashlib
import json
from pathlib import Path
import re
import subprocess

from build import TRIPLE, UNIXNU, unixnu_options
import framebuffer_bindings as framebuffer
import hid_bindings as hid
import host
import iokit
from tree import require

LIBRARIES = ("libmdr.a", "libmdr-charging.a")
OBJECTS = ("MdrPeripherals.o", "MdrBattery.o", "MdrDigitizer.o", "MdrBlockDevice.o", "MdrVirtualStorage.o",
           "MdrDataTest.o", "IOHIDBindings.o", "MdrFramebuffer.o", "MdrVirtualDisplay.o", "FramebufferBindings.o")


def check_map(lines):
    """Scan just the object list. Apple's symbol descriptions can contain arbitrary bytes."""
    inputs = set()
    in_files = False
    for line in lines:
        if line.startswith(b"#"):
            if in_files:
                break
            in_files = line.strip() == b"# Object files:"
        elif in_files and (match := re.fullmatch(rb"\[\s*\d+\]\s+(.+)", line.rstrip(b"\r\n"))):
            name = match[1].decode("utf8", "surrogateescape")
            # Both lib.a(member.o) and lib.a[ordinal](member.o) occur in ld maps.
            member = re.fullmatch(r"(.+\.a)(?:\[\d+\])?\(.+\.o\)", name)
            inputs.add(Path(member[1] if member else name).name)
    missing = set(LIBRARIES + OBJECTS) - inputs
    require(not missing, f"missing Madrid link inputs: {sorted(missing)}")


def kernel_names(kernel, mode):
    # Preserve unfamiliar bytes: dropping them could turn a different name into an expected symbol.
    raw = subprocess.check_output([*host.NM, "-j", mode, kernel])
    return {line.decode("utf8", "surrogateescape") for line in raw.splitlines()}


def check_symbols(objects, defined, undefined):
    iokit.audit(objects)
    needed = {"_mdr_board_matches", "_linux_installed", hid.CONSTRUCTOR, iokit.BLOCK_CONSTRUCTOR,
              framebuffer.CONSTRUCTOR, "__ZTV20IOBlockStorageDevice"}
    for name in iokit.CLASSES:
        needed.add(f"__ZTV{len(name)}{name}")
    needed.update(objects["IOHIDBindings"]["defined"], objects["FramebufferBindings"]["defined"])
    needed.update(s for s in objects["MdrPeripherals"]["undefined"] if "mdr_digitizer_" in s)
    require(not needed - defined, f"missing from kernel: {sorted(needed - defined)}")
    require(not undefined, f"undefined in native kernel: {sorted(undefined)}")
    return sorted(needed)


def verify(work):
    out = work / "tree/build/madrid"
    kernel = work / "kernel/kernel.macho"
    data = hid.native_kernel(work)
    digest = hashlib.sha256(data).hexdigest()
    print(f"Staged arm64e MH_EXECUTE: {len(data)} bytes, SHA-256 {digest}", flush=True)
    with (out / "kernel.map").open("rb") as stream:
        check_map(stream)
    print("Link map: " + ", ".join(LIBRARIES + OBJECTS), flush=True)
    report = json.loads((out / "iokit.json").read_text())
    require(report["target"] == TRIPLE and report["sources"] == iokit.pins(), "IOKit build inputs")
    names = check_symbols(report["symbols"], kernel_names(kernel, "-U"), kernel_names(kernel, "-u"))
    print(f"Verified {len(names)} Madrid symbols, none undefined in kernel", flush=True)
    # This verifies what our own linker emitted. K3 separately needs the target IOHIDFamily.
    image = hid.load_image(data)
    checked = hid.check_methods(image, hid.linked_symbols(image), hid.read())
    print(json.dumps(dict(mode="native-only", sha256=digest, bytes=len(data), target=TRIPLE,
                          inputs=LIBRARIES + OBJECTS, verified_symbols=names,
                          thunks_matching_source_table=checked), indent=2))


def build():
    args = unixnu_options()
    subprocess.run(host.driver("defconfig", "madrid_defconfig", *args), cwd=UNIXNU, check=True)
    ctx = iokit.cli.Context(iokit.cli.parser().parse_args(["status", *args]))
    out = ctx.tree / "build/madrid"
    # A previous link map or object manifest must never satisfy a new build.
    for name in ("kernel.map", "iokit.json"):
        (out / name).unlink(missing_ok=True)
    try:
        subprocess.run(host.driver("build", "kernel", "--skip-prelink", *args), cwd=UNIXNU, check=True)
    finally:
        if (out / "iokit.json").is_file():
            print((out / "iokit.json").read_text(), flush=True)
    verify(ctx.work)


if __name__ == "__main__":
    host.require_kernel()
    require(iokit.git(UNIXNU, "rev-parse", "HEAD") == iokit.CORE_PIN[1], "UniXNU revision")
    build()
