#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Put the pinned versions of UniXNU and of the SoC kits next to this repository.

A directory that exists already is only compared with its pin and never changed.
"""
from pathlib import Path
import subprocess
import sys
import tomllib

ROOT = Path(__file__).resolve().parents[1]
UNIXNU = ("https://github.com/UniXNU/UniXNU", "1fdfbc52d9d3aa72e29ac7ff686a02887d22c1eb")
# The parts of UniXNU that the checks need. ./unixnu fetches the others for a whole build.
MODULES = ["drivers/ArmCpu", "drivers/DarwinBoot", "drivers/QcomGeniSpi", "drivers/NativeIOA2Audio",
           "kits/ArmSmmu4K", "kits/XnuPrelink"]


def git(folder, *args):
    return subprocess.run(["git", "-C", folder, *args], check=True, capture_output=True, text=True).stdout.strip()


def checkout(folder, url, commit, modules=()):
    if folder.exists():
        found = git(folder, "rev-parse", "HEAD")
        print(f"{folder}: {'pinned version' if found == commit else f'is at {found}, the pin is {commit}'}")
        return
    folder.mkdir()
    git(folder, "init", "-q")
    git(folder, "remote", "add", "origin", url)
    git(folder, "fetch", "-q", "--depth", "1", "origin", commit)
    git(folder, "checkout", "-q", "--detach", commit)
    if modules:
        git(folder, "submodule", "update", "-q", "--init", "--depth", "1", *modules)
    print(f"{folder}: {commit}")


def main():
    feeds = tomllib.loads((ROOT / "feeds.toml").read_text("utf8"))
    source, = (entry for entry in feeds["source"] if entry["kind"] == "soc")
    try:
        checkout(ROOT.parent / "UniXNU", *UNIXNU, MODULES)
        checkout(ROOT.parent / "UniXNU-sm8975-common", source["git"], source["commit"])
    except subprocess.CalledProcessError as error:
        sys.exit(f"{' '.join(map(str, error.cmd))}\n{error.stderr}")


if __name__ == "__main__":
    main()
