#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Build the UEFI for QEMU and the one for the phone from package/uefi, with UniXNU and DarwinBoot inside.

usage: firmware.py [OUTPUT] [--setup] [--twice]

Writes MADRID_QEMU.fd and MADRID_PHONE.fd to OUTPUT, which is build/uefi by default. --setup fetches the pinned EDK II
next to this repository first. --twice builds again in another folder and fails if an image differs or names a folder
of this computer. Needs clang, lld and LLVM 19, make, a C++ compiler and the header uuid/uuid.h. Known to work on Linux, and on
macOS 26 for Intel with the programs of tools/boot_tools.py. Both gave the same image for QEMU. Neither image connects
to a phone: tools/phone_image.py makes a boot image from the second one.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

from build import ROOT, UNIXNU, sibling
from setup import checkout, git

# The release that the pinned Mu_Basecore of UniXNU is based on. Only EDK II itself has a platform for QEMU.
EDK2 = ("https://github.com/tianocore/edk2", "2970e5699ba6267f3384ffab20f96647578aebc8")
MODULES = ["BaseTools/Source/C/BrotliCompress/brotli", "MdeModulePkg/Library/BrotliCustomDecompressLib/brotli",
           "MdePkg/Library/BaseFdtLib/libfdt", "MdePkg/Library/MipiSysTLib/mipisyst"]
FOLDER = sibling("EDK2_DIR", "edk2")
IMAGES = {"MadridQemu": "MADRID_QEMU.fd", "MadridPhone": "MADRID_PHONE.fd"}
TOOLS = ("clang", "lld-link", "llvm-lib", "llvm-rc")


class Failed(Exception):
    pass


def compiler(out):
    """Link the tools of one LLVM into a folder, because EDK II looks for all of them in one place. The clang that
    belongs to llvm-lib is taken: the first one in PATH can be that of Xcode."""
    found = {name: shutil.which(name) for name in TOOLS[1:]}
    if missing := [name for name, path in found.items() if not path]:
        raise Failed(f"{', '.join(missing)} is not in PATH")
    found["clang"] = Path(found["llvm-lib"]).resolve().parent / "clang"
    if not found["clang"].exists():
        raise Failed(f"{found['clang']} is missing")
    folder = out / "llvm"
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    for name, path in found.items():
        (folder / name).symlink_to(path)
    releases = {name: re.search(r"\d+\.\d+\.\d+", version(folder / name)) for name in ("clang", "lld-link")}
    if len({release and release[0] for release in releases.values()}) != 1:
        raise Failed(f"clang and lld-link are not of one release: {[version(folder / name) for name in releases]}")
    return folder


def version(program):
    return (subprocess.run([program, "--version"], capture_output=True, text=True).stdout.splitlines() or [""])[0]


def sources():
    """Check what the build reads, and return its folders in the order in which EDK II looks for a package."""
    for folder, commit in ((FOLDER, EDK2[1]), (UNIXNU, None)):
        if not (folder / ".git").exists():
            raise Failed(f"{folder} is missing, run tools/setup.py and tools/firmware.py --setup")
        if commit and git(folder, "rev-parse", "HEAD") != commit:
            raise Failed(f"{folder} is not at the pinned {commit}")
    loader = UNIXNU / "drivers/DarwinBoot"
    if not (loader / "DarwinBootPkg").is_dir():
        raise Failed(f"run: git -C {UNIXNU} submodule update --init --depth 1 drivers/DarwinBoot")
    return [FOLDER, UNIXNU / "package", loader, ROOT / "package/uefi"]


def build(out):
    """Build in this folder and return the images."""
    folders, tools = sources(), FOLDER / "BaseTools"
    run = {"cwd": out, "stdout": subprocess.PIPE, "stderr": subprocess.STDOUT, "text": True, "errors": "replace"}
    jobs = str(os.cpu_count() or 1)
    out.mkdir(parents=True, exist_ok=True)
    if not (tools / "Source/C/bin/GenFw").exists():
        # These run only on this computer. EDK II turns warnings into errors, and Xcode's clang is newer than it.
        relaxed = ["EXTRA_OPTFLAGS=-Wno-error"] if sys.platform == "darwin" else []
        if (done := subprocess.run(["make", "-C", tools / "Source/C", "-j", jobs, *relaxed], **run)).returncode:
            raise Failed(f"{done.stdout[-3000:]}\nthe tools of EDK II do not build")
    shutil.rmtree(out / "Build", ignore_errors=True)
    environment = {
        **os.environ, "WORKSPACE": str(out), "EDK_TOOLS_PATH": str(tools),
        "PACKAGES_PATH": os.pathsep.join(map(str, folders)), "CLANG_BIN": f"{compiler(out)}/",
        "PATH": os.pathsep.join([str(tools / "BinWrappers/PosixLike"), os.environ["PATH"]]),
        "PYTHON_COMMAND": sys.executable, "PYTHONDONTWRITEBYTECODE": "1",
        # The date in the first line of the log. The pin of UniXNU is the same for everybody.
        "SOURCE_DATE_EPOCH": git(UNIXNU, "log", "-1", "--format=%ct")}

    def one(platform):
        """The build keeps a database next to its configuration, so each firmware has its own."""
        conf = out / "Conf" / platform
        conf.mkdir(parents=True, exist_ok=True)
        for name in ("build_rule", "target", "tools_def"):
            shutil.copyfile(tools / f"Conf/{name}.template", conf / f"{name}.txt")
        done = subprocess.run(["build", "-p", f"MadridPkg/{platform}.dsc", "-a", "AARCH64", "-b", "DEBUG",
                               "-t", "CLANGPDB", "-n", jobs], env={**environment, "CONF_PATH": str(conf)}, **run)
        log = out / f"{platform}.log"
        log.write_text(done.stdout, "utf8")
        made = out / f"Build/{platform}/DEBUG_CLANGPDB/FV" / IMAGES[platform]
        if done.returncode or not made.exists():
            wrong = [line for line in done.stdout.splitlines() if "error" in line and " -Werror" not in line]
            raise Failed("\n".join([*(wrong or done.stdout.splitlines())[-20:], f"see {log}"]))
        shutil.copyfile(made, out / made.name)
        return out / made.name

    with ThreadPoolExecutor(len(IMAGES)) as pool:
        return list(pool.map(one, IMAGES))


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def named_folders(out):
    """Modules that tell where they were built. The images are compressed, so this looks at their parts."""
    folders = [str(folder).encode() for folder in (out, *sources())]
    return [path.name for path in sorted((out / "Build").glob("*/DEBUG_CLANGPDB/AARCH64/*.efi"))
            if any(folder in path.read_bytes() for folder in folders)]


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("output", nargs="?", type=Path, default=ROOT / "build/uefi")
    parser.add_argument("--setup", action="store_true")
    parser.add_argument("--twice", action="store_true")
    options = parser.parse_args()
    out = options.output.resolve()
    try:
        if options.setup:
            checkout(FOLDER, *EDK2, MODULES)
        images = build(out)
        if options.twice:
            if found := named_folders(out):
                raise Failed(f"{', '.join(found)} contain the path of a folder")
            with tempfile.TemporaryDirectory(prefix="another-folder-") as folder:
                if [*map(digest, build(Path(folder).resolve() / "uefi"))] != [*map(digest, images)]:
                    raise Failed("a second build in another folder gave other images")
            print("a second build in another folder gave the same images")
    except (Failed, subprocess.CalledProcessError, OSError) as error:
        sys.exit(f"{error}\n{getattr(error, 'stderr', None) or ''}".strip())
    print(version(out / "llvm/clang"), *(f"{digest(image)}  {image}" for image in images), sep="\n")


if __name__ == "__main__":
    main()
