#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Build QEMU, mtools and dtc from pinned sources and take LLVM 19 from its release, for K5 on a Mac.

usage: boot_tools.py FOLDER

Homebrew has no build of them for Macs with Intel. FOLDER/bin gets everything that tools/firmware.py and
tools/kernel_boot.py look for. The compiler itself is in FOLDER/llvm/bin only, so that it cannot hide the one of Xcode.
A folder that this version of the script filled is only checked. It can be kept, as it holds open source programs and
nothing else. QEMU has just the virt machine without a window, and cannot save pictures.

Needs Xcode, Python, git, ninja and pkg-config. On Linux it builds the same without LLVM, which distributions have.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import time

from setup import checkout

MAC = sys.platform == "darwin"
SOURCES = {
    "qemu-10.0.13": ("https://download.qemu.org/qemu-10.0.13.tar.xz",
                     "4a59b74dac7ead8b162a7c4595dcbbeebe989b90c89cfe6bb4dec5447342f6fa"),
    "glib-2.84.4": ("https://download.gnome.org/sources/glib/2.84/glib-2.84.4.tar.xz",
                    "8a9ea10943c36fc117e253f80c91e477b673525ae45762942858aef57631bb90"),
    "pcre2-10.44": ("https://github.com/PCRE2Project/pcre2/releases/download/pcre2-10.44/pcre2-10.44.tar.bz2",
                    "d34f02e113cf7193a1ebf2770d3ac527088d485d4e047ed10e5d217c6ef5de96"),
    "dtc-1.7.2": ("https://mirrors.edge.kernel.org/pub/software/utils/dtc/dtc-1.7.2.tar.xz",
                  "92d8ca769805ae1f176204230438fe52808f4e1c7944053c9eec0e649b237539"),
    "mtools-4.0.51": ("https://ftp.gnu.org/gnu/mtools/mtools-4.0.51.tar.bz2",
                      "5771e1d400ff754fccb6db31d2c69e6c246ef48c427f1338844747ec85eaa5b0")}
# The commit that glib itself pins. macOS has no gettext, and this stands in for it without translating anything.
INTL = ("https://github.com/frida/proxy-libintl", "33934de09af6a6627eb44e310a8079df009abdbb")
RELEASE = "https://github.com/llvm/llvm-project/releases/download/llvmorg-19.1.7/LLVM-19.1.7-macOS-{}.tar.xz"
LLVM = {"x86_64": (RELEASE.format("X64"), "49405e75fbe7ad6f8139a33f59ec8c5112b75b3027405c7b92d19f4c6f02c78a"),
        "arm64": (RELEASE.format("ARM64"), "d93bf12952d89fe4ec7501c40475718b722407da6a8d651f05c995863468e570")}
# The parts of LLVM that are used. They need no other file of it.
PARTS = ["bin/clang", "bin/clang-19", "bin/lld", "bin/lld-link", "bin/ld.lld", "bin/llvm-ar", "bin/llvm-lib",
         "bin/llvm-rc", "lib/clang/19/include"]
LINKS = ["lld-link", "ld.lld", "llvm-lib", "llvm-rc"]
# With LINKS, all that bin has. tests/test_boot_tools.py compares this with what the steps of K5 start.
VERSIONS = {"bin/qemu-system-aarch64": "version 10.0.13", "bin/mtools": "4.0.51", "bin/mformat": "4.0.51",
            "bin/mcopy": "4.0.51", "bin/dtc": "1.7.2", "bin/fdtput": "1.7.2"}
LLVM_VERSIONS = {"llvm/bin/clang": "version 19.1.7", "bin/lld-link": "19.1.7", "bin/ld.lld": "19.1.7"}
NEEDED = ["curl", "git", "tar", "make", "ninja", "pkg-config", "bison", "flex", "clang", "clang++"]
RECORD, RETRIES = "contents.json", 5


class Failed(Exception):
    pass


def digest(path):
    with open(path, "rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def run(*command, log=None, **options):
    """Run a command of the build. log is a file that tells more when it fails."""
    command = list(map(str, command))
    done = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace",
                          **options)
    if done.returncode:
        wrong = [line[:500] for line in done.stdout.splitlines() if "error" in line.lower()][:20]
        more = log.read_text("utf8", "replace")[-3000:] if log and log.exists() else ""
        raise Failed("\n".join([*wrong, done.stdout[-3000:], more, f"failed: {' '.join(command)[:300]}"]))
    return done.stdout


def fetch(url, expected, folder):
    """Download a file and refuse any other content."""
    path = folder / url.rpartition("/")[2]
    run("curl", "-fsSL", "--retry", RETRIES, "--retry-all-errors", "--connect-timeout", "30", "-o", path, url)
    if (found := digest(path)) != expected:
        raise Failed(f"{url} has SHA-256 {found}, the pin is {expected}")
    return path


def build(work, out):
    """Build the programs into out. Everything but the libraries of the system is linked into them."""
    source, made, jobs = work / "source", work / "made", f"-j{os.cpu_count() or 1}"
    library = made / "lib/pkgconfig"
    for folder in (source, library, made / "include", out / "bin", out / "share/qemu"):
        folder.mkdir(parents=True)
    for name, pin in SOURCES.items():
        run("tar", "-xf", fetch(*pin, work), "-C", source)
        if not (source / name).is_dir():
            raise Failed(f"{pin[0]} has no folder {name}")
    qemu, glib, pcre, dtc, mtools = (source / name for name in SOURCES)
    # Nothing that Homebrew installed on this computer may get in.
    plain = {**os.environ, "CC": "clang", "CXX": "clang++", "OBJC": "clang", "PKG_CONFIG_PATH": "",
             "PKG_CONFIG_LIBDIR": str(library)}
    done = time.monotonic()

    def report(name):
        nonlocal done
        print(f"{name}: {time.monotonic() - done:.0f} s", flush=True)
        done = time.monotonic()

    run("./configure", f"--prefix={made}", "--disable-shared", cwd=pcre, env=plain, log=pcre / "config.log")
    run("make", jobs, "install", cwd=pcre, env=plain)
    report(pcre.name)

    # Its warnings are errors and some of them are unknown to clang. fdtput would look for a shared libfdt.
    run("make", jobs, "CC=clang", "WARNINGS=", "NO_PYTHON=1", "NO_YAML=1", "NO_VALGRIND=1",
        "LIBFDT_dep=libfdt/libfdt.a", "dtc", "fdtput", "libfdt/libfdt.a", cwd=dtc, env=plain)
    for name in ("dtc", "fdtput"):
        shutil.copy(dtc / name, out / "bin")
    shutil.copy(dtc / "libfdt/libfdt.a", made / "lib")
    for name in ("fdt.h", "libfdt.h", "libfdt_env.h"):
        shutil.copy(dtc / "libfdt" / name, made / "include")
    report(dtc.name)

    # QEMU needs one library of glib. The others stay out, and with them libffi, which glib still asks for.
    (library / "libffi.pc").write_text("Name: libffi\nDescription: not used here\nVersion: 3.4.8\n", "ascii")
    checkout(glib / "subprojects/proxy-libintl", *INTL)
    wheel, = (qemu / "python/wheels").glob("meson-*.whl")
    run(sys.executable, "-m", "zipfile", "-e", wheel, work / "meson")
    meson = {**plain, "PYTHONPATH": str(work / "meson")}
    run(sys.executable, "-m", "mesonbuild.mesonmain", "setup", "build", "--default-library=static",
        "--buildtype=release", "--wrap-mode=nodownload", "--force-fallback-for=intl", "-Dtests=false", "-Dnls=disabled",
        "-Dintrospection=disabled", "-Ddtrace=disabled", "-Dsystemtap=disabled", "-Dsysprof=disabled",
        "-Dselinux=disabled", "-Dlibmount=disabled", "-Dglib_debug=disabled", cwd=glib, env=meson,
        log=glib / "build/meson-logs/meson-log.txt")
    run("ninja", "-C", "build", "glib/libglib-2.0.a", "gmodule/libgmodule-2.0.a", "subprojects/proxy-libintl/libintl.a",
        cwd=glib, env=meson)
    report(glib.name)

    place = work / "qemu"
    place.mkdir()
    flags = {**plain, "PKG_CONFIG_LIBDIR": os.pathsep.join([str(library), str(glib / "build/meson-uninstalled")])}
    run(qemu / "configure", f"--prefix={out}", f"--python={sys.executable}", "--cc=clang", "--host-cc=clang",
        "--objcc=clang", "--target-list=aarch64-softmmu", "--without-default-features", "--enable-tcg",
        "--enable-fdt=system", "--disable-pixman", "--disable-download", "--disable-docs", "--disable-werror",
        "--disable-install-blobs", f"--extra-cflags=-I{made / 'include'} -I{glib / 'gmodule'}",
        f"--extra-ldflags=-L{made / 'lib'}", cwd=place, env=flags, log=place / "meson-logs/meson-log.txt")
    # On a Mac the other target only adds an icon.
    program = "qemu-system-aarch64" + ("-unsigned" if MAC else "")
    run("ninja", program, cwd=place, env=flags)
    shutil.copy(place / program, out / "bin/qemu-system-aarch64")
    shutil.copy(qemu / "pc-bios/vgabios-ramfb.bin", out / "share/qemu")
    report(qemu.name)

    # Its check for stat64 is wrong on Apple silicon.
    special = {**plain, "LIBS": "-liconv"} if MAC else plain
    if MAC and platform.machine() == "arm64":
        special["ac_cv_func_stat64"] = "no"
    run("./configure", f"--prefix={out}", "--without-x", "--disable-floppyd", cwd=mtools, env=special,
        log=mtools / "config.log")
    run("make", jobs, "mtools", cwd=mtools, env=special)
    shutil.copy(mtools / "mtools", out / "bin")
    for name in ("mformat", "mcopy"):
        (out / "bin" / name).symlink_to("mtools")
    report(mtools.name)


def take_llvm(archive, out):
    """Unpack what is used of a release of LLVM."""
    name, folder = archive.name.removesuffix(".tar.xz"), out / "llvm"
    folder.mkdir(parents=True)
    run("tar", "-xf", archive, "-C", folder, "--strip-components=1", *(f"{name}/{part}" for part in PARTS))
    (out / "bin").mkdir(exist_ok=True)
    for program in LINKS:
        (out / "bin" / program).symlink_to(f"../llvm/bin/{program}")


def foreign(listing):
    """The libraries in the output of otool -L that do not come with macOS."""
    names = [line.split(" (")[0].strip() for line in listing.splitlines()[1:]]
    return [name for name in names if not name.startswith(("/usr/lib/", "/System/"))]


def check_programs(out):
    """Start every program and print its version. Nothing may need a file that is not in the folder."""
    for name, version in {**VERSIONS, **(LLVM_VERSIONS if MAC else {})}.items():
        line = (run(out / name, "--version").splitlines() or [""])[0]
        if version not in line:
            raise Failed(f"{name} is not {version}: {line}")
        if MAC and (found := foreign(run("otool", "-L", (out / name).resolve()))):
            raise Failed(f"{name} needs {', '.join(found)}")
        print(f"{digest(out / name)}  {name}: {line}")


def contents(folder):
    """What is in the folder, and the script that made it."""
    files = {path.relative_to(folder).as_posix(): os.readlink(path) if path.is_symlink() else digest(path)
             for path in sorted(folder.rglob("*")) if path.is_symlink() or path.is_file()}
    files.pop(RECORD, None)
    return {"script": digest(__file__), "host": [sys.platform, platform.machine()], "files": files}


def complete(folder):
    """Whether this script filled the folder and nobody changed it since."""
    try:
        return json.loads((folder / RECORD).read_text("utf8")) == contents(folder)
    except (OSError, ValueError):
        return False


def prepare(folder):
    if complete(folder):
        print(f"{folder} is complete")
        return check_programs(folder)
    if folder.exists() and any(folder.iterdir()) and not (folder / RECORD).is_file():
        raise Failed(f"{folder} has other files")
    if missing := [name for name in NEEDED if not shutil.which(name)]:
        raise Failed(f"{', '.join(missing)} is not in PATH")
    if MAC and platform.machine() not in LLVM:
        raise Failed(f"there is no LLVM for {platform.machine()}")
    folder.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=f"{folder.name}.", dir=folder.parent) as scratch:
        work = Path(scratch).resolve()
        out = work / "out"
        build(work, out)
        if MAC:
            start = time.monotonic()
            take_llvm(fetch(*LLVM[platform.machine()], work), out)
            print(f"LLVM 19.1.7: {time.monotonic() - start:.0f} s", flush=True)
        check_programs(out)
        (out / RECORD).write_text(json.dumps(contents(out), indent=1) + "\n", "utf8")
        # Only now, so that the folder is never half full.
        shutil.rmtree(folder, ignore_errors=True)
        out.rename(folder)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("folder", type=Path)
    options = parser.parse_args()
    try:
        prepare(options.folder.absolute())
    except (Failed, OSError, subprocess.CalledProcessError) as error:
        sys.exit(f"{error}\n{getattr(error, 'stderr', None) or ''}".strip())


if __name__ == "__main__":
    main()
