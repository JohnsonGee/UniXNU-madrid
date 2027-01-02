#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Build the portable board code for the kernel and check what it depends on.

usage: build.py [OUTPUT]

Writes libmdr.a and libmdr-charging.a to OUTPUT, which is build/ by default. The second one holds the
services for the vendor's charging modules. The IOKit classes in package/iokit need the headers of XNU
and are not part of either.
"""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import subprocess
import sys

from host import AR, CLANG, NM

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "package"
TRIPLE = "arm64e-apple-ios27.0"
KERNEL_FLAGS = ["-target", TRIPLE, "-Oz", "-mkernel", "-DMDR_KERNEL=1", "-ffreestanding", "-mgeneral-regs-only",
                "-fno-common"]
WARNINGS = ["-Wall", "-Wextra", "-Werror"]


def sibling(variable, name):
    return Path(os.environ.get(variable) or ROOT.parent / name).resolve()


# tools/setup.py puts the pinned versions of both next to this repository.
UNIXNU = sibling("UNIXNU_DIR", "UniXNU")
SOC = sibling("SOC_DIR", "UniXNU-sm8975-common")
KITS = SOC / "kits"
SMMU, SPI = UNIXNU / "kits/ArmSmmu4K", UNIXNU / "drivers/QcomGeniSpi"
INCLUDE = [PACKAGE, KITS, SMMU, SPI]


def unixnu_options(out=None):
    """The device, the output and the local SoC repository, for every command of UniXNU. The bootstrap of
    the IOKit objects and the kernel link have to work in the same tree. UNIXNU_OUT puts that somewhere else."""
    out = out or os.environ.get("UNIXNU_OUT") or ROOT / "build/unixnu"
    return ["-D", str(ROOT), "--out", str(out), "--local-module", f"soc:sm8975={SOC}"]


BOARD = [PACKAGE / f"{name}.c" for name in (
    "board/Board", "power/Supply", "power/PowerState", "power/SmmuOwner",
    "links/ChipBus", "links/RadioPort", "links/UsbPort", "links/StorageQueue", "links/StoragePort",
    "links/PartitionTable", "links/StorageDisk", "links/VirtualUfs", "links/HashTree", "links/FileMap",
    "links/BootRecord", "links/Sha256", "links/CameraCapture", "links/DataTest", "links/Haptic",
    "touch/Goodix", "touch/TouchStream", "touch/TouchDma", "touch/TouchPower", "touch/TouchService",
    "display/Frames", "charging/ChargerBus", "charging/SoccpLink", "remote/AdspService",
    "remote/AudioService", "remote/SensorFiles", "remote/SensorReports", "remote/SensorService")]
# What the board code calls in the SoC kits
ART = [KITS / f"{name}.c" for name in (
    "ArtCore/Image", "ArtCore/Scm", "ArtCore/Tlmm", "ArtPower/Bandwidth", "ArtPower/Clock", "ArtPower/Qup",
    "ArtPower/Rpmh", "ArtPower/Rsc", "ArtPower/Spmi", "ArtLinks/I2c", "ArtLinks/Pcie", "ArtLinks/Ufs", "ArtLinks/Usb",
    "ArtCamera/Csid", "ArtCamera/Csiphy", "ArtCamera/Tpg", "ArtRemote/Adsp", "ArtRemote/Aoss", "ArtRemote/Files",
    "ArtRemote/Folder", "ArtRemote/Glink", "ArtRemote/Ipcc", "ArtRemote/Message", "ArtRemote/Pipe", "ArtRemote/Qmi",
    "ArtRemote/Qrtr", "ArtRemote/Rpc", "ArtRemote/Smem", "ArtRemote/Smp2p", "ArtAudio/Audio", "ArtAudio/Gpr",
    "ArtAudio/Graph", "ArtSensor/Fields", "ArtSensor/Sensor")]
# The runtime of the charging modules and the policy on top of it. tools/install_modules.py adds the modules.
LINUX = [PACKAGE / f"charging/linux/Linux{name}" for name in ("Print.c", "Runtime.c", "Device.c", "Entry.S", "Space.S")]
CHARGING = [*LINUX, PACKAGE / "charging/ChargePolicy.c"]
# What the charging services call in iokit/Battery.cpp
PORT = {*(f"_linux_port_{name}" for name in (
    "adc alloc changed clock delay free gpio irq log self stop thread time wait wake").split()),
    "_mdr_charge_glink", "_mdr_charge_i2c"}
# Linux neither makes nor accepts signed function pointers.
LINUX_FLAGS = [*KERNEL_FLAGS, "-fno-ptrauth-calls"]
GENERIC = [SPI / "GeniSpi.c", *(SMMU / f"ArmSmmu4K{name}.c" for name in ("", "Context", "Program", "Streams"))]
# The compiler may ask for these, and XNU has them.
PROVIDED = {"_memcpy", "_memset", "_memmove", "_memcmp", "_bzero", "___memcpy_chk", "___memset_chk",
            "___stack_chk_fail", "___stack_chk_guard"}


def compile_all(sources, flags, out, include=INCLUDE):
    """Compile each source on its own and return the objects."""

    def one(source):
        target = Path(out) / f"{source.parent.name}-{source.stem}.o"
        options = [*flags, "-std=c11", *WARNINGS, *(f"-I{path}" for path in include)]
        if source.suffix == ".cpp":
            options[len(flags)] = "-std=c++17"
            options += ["-fno-exceptions", "-fno-rtti"]
        elif source.suffix == ".S":
            options = [flag for flag in flags if flag.startswith("--target=")] or flags[:2]
        subprocess.run([*CLANG, *options, "-c", source, "-o", target], check=True)
        return target
    with ThreadPoolExecutor(min(8, os.cpu_count() or 1)) as pool:
        return list(pool.map(one, sources))


def symbols(objects):
    """Names that the objects define and names that they only use."""
    listing = subprocess.run([*NM, "-g", *objects], capture_output=True, text=True, check=True).stdout
    defined, used = [], set()
    for line in listing.splitlines():
        words = line.split()
        if len(words) < 2 or line.endswith(":"):
            continue
        if words[-2] == "U":
            used.add(words[-1])
        else:
            defined.append(words[-1])
    return defined, used - set(defined)


def archive(name, sources, flags, out, provided=PROVIDED):
    """Build a library that needs nothing but the given names."""
    objects = compile_all(sources, flags, out)
    defined, missing = symbols(objects)
    twice = sorted({name for name in defined if defined.count(name) > 1})
    if twice or missing - provided:
        sys.exit(f"{name}: defined twice: {twice}, missing: {sorted(missing - provided)}")
    library = out / name
    library.unlink(missing_ok=True)
    subprocess.run([*AR, "rcs", library, *objects], check=True)
    print(f"{library}: {len(objects)} objects, {library.stat().st_size} bytes")


def main():
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "build"
    out.mkdir(parents=True, exist_ok=True)
    archive("libmdr.a", [*BOARD, *ART, *GENERIC], KERNEL_FLAGS, out)
    archive("libmdr-charging.a", CHARGING, LINUX_FLAGS, out, PROVIDED | PORT)


if __name__ == "__main__":
    main()
