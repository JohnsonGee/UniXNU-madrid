# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Prelink the kernel of tools/link_kernel.py with the components of V57AP and check the result (K4).

Writes kernel/kernel.macho over the native kernel, of which a copy stays in KEEP. The report of a good prelink goes
to KEEP/report.json, which the start in QEMU (K5) reads. Needs what built the kernel and about one more
build of XNU. If a component calls a function of the kernel that has no counterpart, this fails and lists the gaps.
The output has public names, addresses, sizes and digests only. docs/prelink-check.md has the background.
"""
import argparse
from collections import Counter, defaultdict
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from build import ROOT, UNIXNU, unixnu_options
import hid_bindings as hid
import host
import iokit
import prelink_check
from tree import require
from unixnu import kernel
from unixnu.util import sha256_file

SHIFT = "_unixnu_kernel_stack_shift"   # patches/xnu/kernel-stack-shift.patch
# The image is for QEMU only. Its window has 512 MiB, of which DarwinBoot keeps 32 MiB at the end. The boot arguments
# take one page, and 64 KiB are set aside for the device tree. Nothing else is loaded. The phone has no limit yet.
SPAN = (512 - 32 << 20) - (16 << 10) - (64 << 10), "QEMU virtual board, 512 MiB window without other files"


def save(ctx, keep):
    """Copy the native kernel, which the prelink replaces, and see that the tree still has the same one."""
    data = hid.native_kernel(ctx.work)
    digest = sha256_file(ctx.work / "kernel/kernel.macho")
    require(digest == sha256_file(ctx.tree / ctx.board["kernel"]["prelink"]["kernel"]), "another kernel in the tree")
    keep.mkdir(parents=True, exist_ok=True)
    (keep / "report.json").unlink(missing_ok=True)   # from an earlier run
    for name in ("kernel.macho", "kernel.json"):
        shutil.copyfile(ctx.work / "kernel" / name, keep / name)
    image = hid.load_image(data)
    require(sum(names.count(SHIFT) for names in image.symbols().values()) == 1, f"no unique {SHIFT} in the kernel")
    print(f"K4: native kernel {digest}", flush=True)
    for segment in image.segments:
        print(f"  {segment['name']:<18}{segment['size']:>12}", flush=True)
    return digest


def reference(ctx):
    """Build the RELEASE kernel that the emitter compares both kernels with. It is never started."""
    env = kernel.version_env({}, ctx)
    env = {name: env[name] for name in ("UNIXNU_IOS_VERSION", "UNIXNU_XNU_DARWIN", "UNIXNU_XNU_VERSION",
                                        "UNIXNU_XNU_TARGET")}
    env["XNU_ARM64_16K_PAGES"] = kernel.xnu_env(ctx)["XNU_ARM64_16K_PAGES"]
    script = ctx.tree / "scripts/build-fileset-release-reference.py"
    subprocess.run([sys.executable, script, "--tree", ctx.tree, "--lto"], check=True,
                   env={**os.environ, **host.reference_env(ctx), **env})


def gaps(record):
    """One line for each function or variable that has no counterpart, with the components that use it.

    The record has the addresses of the moved collection. The reviewed pairs of UniXNU and this list have those of
    the original file."""
    require(record.get("missing_address_space") == "output collection", "address space of the gaps")
    slide, clients = int(record["collection_slide"], 16), defaultdict(Counter)
    for component, targets in record["missing"].items():
        for target, count in targets.items():
            clients[int(target, 16) - slide & (1 << 64) - 1][component] = count
    total = Counter({component: sum(targets.values()) for component, targets in record["missing"].items()})
    lines = [f"K4: {len(clients)} addresses without a counterpart, {total.total()} references"]
    lines += [f"  {count:>5}  {name}" for name, count in sorted(total.items())]
    return lines + [f"  {address:#x}  " + ", ".join(f"{name} {count}" for name, count in sorted(users.items()))
                    for address, users in sorted(clients.items())]


def emit(ctx):
    """Only prelink. UniXNU takes the kernelcache out of the archive of the OS profile and checks its digest."""
    failed = ctx.work / "kernel/kernel.failed.json"
    failed.unlink(missing_ok=True)   # from an earlier run
    done = subprocess.run(host.driver("build", "prelink", *unixnu_options()), cwd=UNIXNU)
    if failed.is_file():
        print("\n".join(gaps(json.loads(failed.read_text("utf8")))), flush=True)
    require(not done.returncode, "the prelink failed")
    # UniXNU shows what scripts/prelink_pairs.py prints only after a failure.
    corrected = json.loads(failed.with_name("kernel.json").read_text("utf8")).get("reviewed_pairs_corrected", ())
    print("\n  ".join([f"K4: the reviewed pairs correct {len(corrected)} of the kit", *corrected]), flush=True)


def verify(ctx, native, keep):
    """Read the image back. Without all components, or too large for the board, there is an error and no report."""
    image, spec = ctx.work / "kernel/kernel.macho", ctx.board["kernel"]["prelink"]
    record = json.loads(image.with_suffix(".json").read_text("utf8"))
    pins = {"kernelcache_sha256": spec["kernelcache_sha256"], "native_sha256": native}
    left_out = json.loads((ROOT / "scripts/prelink_pairs.json").read_text("utf8"))["left_out"]
    report = json.dumps(prelink_check.check(image.read_bytes(), record, spec["roots"], SPAN, pins, left_out), indent=2)
    (keep / "report.json").write_text(report + "\n", "utf8")
    print(report)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("keep", type=Path, metavar="KEEP", help="folder for the native kernel and the report")
    keep = parser.parse_args().keep.resolve()
    host.require_kernel()
    require(iokit.git(UNIXNU, "rev-parse", "HEAD") == iokit.CORE_PIN[1], "UniXNU revision")
    ctx = iokit.cli.Context(iokit.cli.parser().parse_args(["status", *unixnu_options()]))
    native = save(ctx, keep)
    reference(ctx)
    emit(ctx)
    verify(ctx, native, keep)


if __name__ == "__main__":
    main()
