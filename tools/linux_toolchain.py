#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Build the toolchain for the arm64e kernel on Linux in a folder of the user.

usage: linux_toolchain.py PREFIX [-j JOBS] [--check]

UniXNU's scripts/linux/setup-toolchain.py makes one for its arm64 kernel of iOS 17. This runs the same steps with the
same pins and changes five things: clang takes the headers of xnu-12377 and marks its objects as kernel code, iig signs
its handlers, and clang and ld64 come with LTO for the reference kernel. It needs no root, but the packages and the three programs in /usr/bin of that script.
docs/linux-kernel.md has the details.
"""
import argparse
import json
import os
from pathlib import Path
import runpy
import shutil
import struct
import subprocess
import sys
import tempfile

from build import TRIPLE, UNIXNU
from hid_bindings import KERNEL_ABI
from host import FLAGS, LTO_EDIT, LTO_FLAG, PATCHES, STAMP, recipe
from tree import require

SETUP = runpy.run_path(str(UNIXNU / "scripts/linux/setup-toolchain.py"))
plain_run = SETUP["run"]
# A member as in ipc_port.h, a call through a typed function pointer and a static object with a destructor
PROBE = """#include <ptrauth.h>
struct port { int *__ptrauth(ptrauth_key_process_independent_data, 1, 7, "authenticates-null-values") next; };
extern "C" int *next(port *p) { return p->next; }
extern "C" int call(int (*f)(int)) { return f(1) + 1; }
struct Object { Object(); ~Object(); int field; } object;
"""


def run(command, **options):
    """What the steps of UniXNU call, with the differences of this toolchain."""
    command = [str(part) for part in command]
    after = None
    if command[-1].endswith("llvm-xnu-builtin-type.patch"):
        after = ["git", "-C", command[2], "apply", PATCHES / "clang-ptrauth-null-values.patch",
                 PATCHES / "llvm-kernel-abi.patch"]
    elif command[-1].endswith("iig-port-darwin-target.patch"):
        after = [*command[:-1], PATCHES / "iig-member-handlers.patch"]
    elif command[-1] == "install-clang-resource-headers":
        command += ["install-LTO", "install-llvm-config", "install-llvm-headers"]
    elif "--disable-lto-support" in command:
        llvm = Path(command[1].removeprefix("--prefix=")).parents[1] / "llvm"
        at = command.index("--disable-lto-support")
        command[at:at + 1] = ["--enable-lto-support", f"--with-llvm-config={llvm / 'bin/llvm-config'}",
                              "--disable-xar-support"]
    out = plain_run(command, **options)
    if after:
        plain_run(after)
    return out


def install(prefix, jobs):
    for name in SETUP["USR_BIN_SHIMS"]:
        require((Path("/usr/bin") / name).is_file(), f"no /usr/bin/{name}, which setup-toolchain.py of UniXNU installs")
    host = SETUP["host_tools"]()
    clt, xctoolchain = prefix / "CommandLineTools/usr", prefix / "XcodeDefault.xctoolchain/usr"
    include = clt.parent / "SDKs/MacOSX.sdk/usr/include"
    (clt / "bin").mkdir(parents=True, exist_ok=True)
    for name in SETUP["CLT_SHIMS"]:
        shutil.copyfile(UNIXNU / "scripts/linux" / name, clt / "bin" / name)
        (clt / "bin" / name).chmod(0o755)
    # LLVM takes several GB, too much for a /tmp in memory.
    with tempfile.TemporaryDirectory(prefix="work-", dir=prefix) as folder:
        work = Path(folder)
        # The steps look names up in the module that defined them. SETUP is a copy of that.
        SETUP["llvm"].__globals__["run"] = run
        # A clang that is there already is kept, so that a run can go on after a failure. Not one from other patches.
        made_from = prefix / "llvm" / STAMP
        if not made_from.is_file() or json.loads(made_from.read_text()) != recipe():
            shutil.rmtree(prefix / "llvm", ignore_errors=True)
        SETUP["llvm"](prefix, work, jobs, host)
        made_from.write_text(json.dumps(recipe()))
        # clang hands this name to the linker, which loads it only for LTO.
        name = prefix / "llvm/lib/libLTO.dylib"
        name.unlink(missing_ok=True)
        name.symlink_to("libLTO.so")
        SETUP["cctools"](clt, include, work, jobs, host)
        SETUP["mig"](clt, include, work, host)
        SETUP["iig"](xctoolchain, work, host)
        SETUP["host_cc"](clt, include, host)
        SETUP["lzfse"](prefix, work)


def check_abi(path):
    """Every object and every output of the linker has to be arm64e with the ABI of the kernel."""
    header = path.read_bytes()[:12]
    require(header == struct.pack("<3I", 0xfeedfacf, 0x100000c, KERNEL_ABI), f"{path.name}: {header.hex()} is no kernel code")


def check(prefix):
    """Compile, run LTO and link for the target of this board, as the makefiles of XNU do."""
    clang, tools = prefix / "llvm/bin/clang", prefix / "CommandLineTools/usr/bin"
    with tempfile.TemporaryDirectory() as folder:
        source, code, text, other, assembled, generated, whole = (
            Path(folder) / name for name in ("a.cpp", "a.o", "a.s", "other.o", "asm.o", "lto.o", "whole.o"))
        source.write_text(PROBE)
        flags = [clang, "-target", TRIPLE, "-mkernel", "-O2", *FLAGS.split()]
        subprocess.run([*flags, "-S", source, "-o", text], check=True)
        body = text.read_text().split("_next:")[1].split("_call:")
        # Null has a signature too, so there is no branch around the check of it.
        require("autda" in body[0] and "cbz" not in body[0], "clang skips null in an authenticated member")
        require("blraa\t" in body[1], "clang calls a typed function pointer without its type")
        subprocess.run([*flags, "-flto", "-c", source, "-o", code], check=True)
        # The makefiles tell bitcode from machine code by these bytes.
        require(code.read_bytes()[:4] == b"\xde\xc0\x17\x0b", "no bitcode in a wrapper")
        # With nothing but bitcode the linker would not generate code.
        subprocess.run([*flags, "-c", "-x", "c", os.devnull, "-o", other], check=True)
        subprocess.run([*flags, "-c", "-x", "assembler-with-cpp", os.devnull, "-o", assembled], check=True)
        subprocess.run([clang, "-target", TRIPLE, "-nostdlib", "-r", f"--ld-path={tools / 'ld'}", other, assembled, code,
                        LTO_FLAG, f"-Wl,-object_path_lto,{generated}", "-o", whole], check=True,
                       env={**os.environ, "CCC_OVERRIDE_OPTIONS": "# " + LTO_EDIT})
        for path in (other, assembled, generated, whole):
            check_abi(path)
        names = subprocess.run([tools / "nm", "-u", "-j", generated], capture_output=True, text=True, check=True).stdout
        require("__ZN6ObjectD1Ev" in names and "___cxa_atexit" not in names, "LTO registers destructors at run time")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("prefix", type=Path)
    parser.add_argument("-j", "--jobs", type=int, default=min(12, os.cpu_count() or 4))
    parser.add_argument("--check", action="store_true", help="only test a finished toolchain")
    options = parser.parse_args()
    if sys.platform != "linux":
        sys.exit("macOS builds the kernel with Xcode.")
    prefix = options.prefix.expanduser().resolve()
    if not options.check:
        prefix.mkdir(parents=True, exist_ok=True)
        (prefix / STAMP).unlink(missing_ok=True)
        install(prefix, options.jobs)
    check(prefix)
    if not options.check:
        shutil.copyfile(prefix / "llvm" / STAMP, prefix / STAMP)
    print(f"toolchain ready in {prefix}")


if __name__ == "__main__":
    main()
