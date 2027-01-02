#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Everything that differs between the two machines that build the kernel.

macOS has Xcode and is where a kernel is accepted. Linux has the toolchain of linux_toolchain.py, which UNIXNU_TOOLCHAIN
names, and is for finding faults quickly. UniXNU's own steps for Linux build arm64 for iOS 17, so there this file also
is the driver: it takes the arguments of UniXNU's and runs it with the target of this board. docs/linux-kernel.md has
the details.
"""
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from urllib.request import urlopen

MACOS = sys.platform == "darwin"
# The kernel step of UniXNU sets CROSS_CLANG on Linux and has an xcrun there. Without it, the board code is only
# compiled to see what it needs, which any clang can do.
XCRUN = MACOS or "CROSS_CLANG" in os.environ
# The kernel driver may put Homebrew's LLVM ahead of the active Xcode toolchain.
CLANG = ["xcrun", "--sdk", "iphoneos", "clang"] if XCRUN else ["clang"]
NM = ["xcrun", "nm"] if XCRUN else ["llvm-nm"]
AR = ["xcrun", "ar"] if XCRUN else ["llvm-ar"]
PATCHES = Path(__file__).resolve().parent / "linux"
STAMP = "madrid.json"
DESTRUCTORS = "-disable-atexit-based-global-dtor-lowering"   # leaves them in __mod_term_func
KERNEL_ABI = "-arm64e-kernel-abi"   # the flag in the CPU subtype, from tools/linux/llvm-kernel-abi.patch
# What Apple clang does by itself for an arm64e kernel. The CPU is ARMv8.3 unless a flag names a later one, and a few
# files of XNU ask for that by these names. UniXNU's own environment has only the part about destructors.
FLAGS = ("-fptrauth-function-pointer-type-discrimination -D__ARM_ARCH_8_2__=1 -D__ARM_ARCH_8_3__=1 "
         f"-mllvm {DESTRUCTORS} -mllvm {KERNEL_ABI}")
# LTO generates the code in the linker, which does not get FLAGS. clang can edit its own arguments.
LTO_FLAG = "-Wl,-mllvm,-inline-threshold=100"
LTO_EDIT = f"s/^{LTO_FLAG}$/{LTO_FLAG},-mllvm,{DESTRUCTORS},-mllvm,{KERNEL_ABI}/"

PROFILE_TARGET = "'-target', 'arm64-apple-ios17.0', '-arch', 'arm64'"
# The one file of Apple's IOGraphics that the headers of IOHIDFamily need
GRAPHICS = ("https://raw.githubusercontent.com/apple-oss-distributions/IOGraphics/"
            "76285384ff0ce63965a21b8023bf6d7e447fcc19/IOGraphicsFamily/IOKit/graphics/IOGraphicsTypes.h",
            "e7221e3a52e4e9d880f2ea89880d33fa0fb3df00997276d7e723ea3a698cda46")


def recipe():
    """What the toolchain on Linux was made from. linux_toolchain.py writes it into the finished one."""
    from setup import UNIXNU as CORE_PIN
    return {"unixnu": CORE_PIN[1], **{path.name: sha256(path.read_bytes()).hexdigest()
                                      for path in sorted(PATCHES.glob("*.patch"))}}


def require_kernel():
    """Stop unless this machine can build the kernel."""
    if MACOS:
        return
    if sys.platform != "linux":
        sys.exit("The kernel needs Xcode on macOS or the toolchain of tools/linux_toolchain.py on Linux.")
    stamp = Path(os.environ.get("UNIXNU_TOOLCHAIN", "/opt/unixnu-linux")) / STAMP
    if not os.access(stamp, os.R_OK) or json.loads(stamp.read_text("utf8")) != recipe():
        sys.exit(f"{stamp} is missing or old. Build the toolchain with tools/linux_toolchain.py "
                 "and set UNIXNU_TOOLCHAIN to its folder.")


def driver(*arguments):
    """A command of UniXNU for subprocess."""
    from build import UNIXNU
    return [UNIXNU / "unixnu", *arguments] if MACOS else [sys.executable, Path(__file__).resolve(), *arguments]


def kernel_env(ctx, original=None):
    """What UniXNU's kernel step adds to the environment on Linux, for the target of this board."""
    if MACOS:
        return {}
    from build import TRIPLE
    from unixnu import kernel
    # This script of UniXNU has its target in the text. ld ignores a library for arm64 next to arm64e, and then the
    # profile functions are missing. The build tree has its own copy of the script, which every run makes again.
    script = ctx.tree / "scripts/linux/prepare-xnu.py"
    text = script.read_text("utf8")
    if PROFILE_TARGET in text:
        script.write_text(text.replace(PROFILE_TARGET, f"'-target', '{TRIPLE}', '-arch', 'arm64e'"), "utf8")
    return {**(original or kernel.linux_env)(ctx), "DARWIN_TRIPLE": TRIPLE, "CROSS_EXTRA_FLAGS": FLAGS,
            "UNIXNU_SDK_VERSION": TRIPLE.rpartition("ios")[2]}


def reference_env(ctx):
    """The same for build-fileset-release-reference.py of UniXNU, which has no steps for Linux.

    build-xnu-4k-baseline.sh hands these variables to make there. make takes them from MAKEFLAGS as well."""
    if MACOS:
        return {}
    env = kernel_env(ctx)
    clt, cores = Path(env["CLT_PREFIX"]), os.cpu_count()
    variables = {"TIGHTBEAMC": "tightbeamc-not-supported", "BUILD_DSYM": 0, "SYSCTL_HW_PHYSICALCPU": cores,
                 "SYSCTL_HW_LOGICALCPU": cores, "MEMORY_SIZE": os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE"),
                 "LD_KERNEL_LIBS": ctx.tree / ".cache/fakeroot/usr/local/lib/kernel/libcc_kext.a"}
    return {**env, "PLATFORM": "iPhoneOS", "HOST_CC": str(clt / "bin/xnu-host-cc"),
            "MIGCOM": str(clt / "libexec/migcom"), "MAKEFLAGS": " ".join(f"{k}={v}" for k, v in variables.items()),
            "CCC_OVERRIDE_OPTIONS": f"{env['CCC_OVERRIDE_OPTIONS']} {LTO_EDIT}",
            # The script builds again when a variable with this prefix changes.
            "XNU_MADRID_TOOLCHAIN": sha256(json.dumps(recipe()).encode()).hexdigest()}


def hid_headers(tree, include):
    """Add to include what IOHIDFamily needs from the Kernel.framework of macOS and the kernel build does not install.

    IOHIDDevice.h comes from the sources of IOHIDFamily, as in the SDK: iig makes it from the .iig file there."""
    if MACOS:
        return
    url, digest = GRAPHICS
    (include / "IOKit/graphics").mkdir()
    with urlopen(url, timeout=60) as answer:
        data = answer.read()
    if sha256(data).hexdigest() != digest:
        sys.exit(f"another file at {url}")
    (include / "IOKit/graphics/IOGraphicsTypes.h").write_bytes(data)
    family, folder = tree / "refer/IOHIDFamily", include / "HIDDriverKit"
    folder.mkdir()
    (folder / "IOHIDDeviceTypes.h").symlink_to(family / "IOHIDFamily/IOHIDDeviceTypes.h")
    exported = tree / "build/xnu/ios-obj/EXPORT_HDRS"
    paths = [*(exported / name for name in ("libkern", "iokit", "osfmk", "bsd", "pexpert")),
             tree / ".cache/xnu-work/EXTERNAL_HEADERS", include]
    # The .iig files use the name KERNEL for an attribute, so the kernel headers that test it have to come first.
    first = ("mach/port.h", "IOKit/IOReturn.h", "IOKit/IOTypes.h")
    subprocess.run(["xcrun", "iig", "--def", family / "HIDDriverKit/IOHIDDevice.iig",
                    "--header", folder / "IOHIDDevice.h", "--impl", include / "IOHIDDevice.iig.cpp",
                    "--framework-name", "HIDDriverKit", "--",
                    *(f"-I{path}" for path in paths), "-x", "c++", "-std=gnu++2b", "-D__IIG=1", "-DDRIVERKIT_PRIVATE=1",
                    "-DKERNEL=1", "-isysroot", os.environ["UNIXNU_SDKROOT"],
                    *(word for name in first for word in ("-include", name))], check=True)


def main():
    """UniXNU's driver on Linux."""
    require_kernel()
    from build import UNIXNU
    sys.path.insert(0, str(UNIXNU / "scripts"))
    from unixnu import cli, kernel
    original = kernel.linux_env
    kernel.linux_env = lambda ctx: kernel_env(ctx, original)
    cli.main()


if __name__ == "__main__":
    main()
