# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Fetch the two Apple files of tools/hid_target.py into a new folder outside the repository (K3).

The address comes from the OS profile. HTTP range requests read the directory of the archive, BuildManifest.plist and
the KernelCache, never the whole archive. The KernelCache has to match its pinned SHA-256 and is not decompressed here.
See docs/hid-target.md.
"""
import argparse
from pathlib import Path
import shutil
import sys
import zipfile
import zlib

from hid_target import ROOT, Refused, inputs, ipsw, require

BLOCK = 1 << 20     # of one request
LIMIT = 256 << 20   # of one file


def copy(archive, name, folder):
    try:
        entry = archive.getinfo(name)
    except KeyError:
        raise Refused(f"{name} is not in the archive") from None
    require(entry.file_size <= LIMIT, f"{name} is too large")
    path = folder / name
    path.parent.mkdir(parents=True, exist_ok=True)
    with archive.open(entry) as source, path.open("xb") as out:
        shutil.copyfileobj(source, out)
    return path


def fetch(folder, log=print):
    target, groups = inputs.inventory()
    item, = (item for item in groups["apple"] if item.name == "KernelCache")
    require(item.expected_sha256, "unpinned KernelCache")
    require(not folder.resolve().is_relative_to(ROOT), "select a folder outside the repository")
    folder.mkdir(parents=True)
    with ipsw.RangeFile(target["url"], block=BLOCK) as stream, zipfile.ZipFile(stream) as archive:
        copy(archive, "BuildManifest.plist", folder)
        manifests, error = inputs.identities(folder, target)
        require(not error, f"BuildManifest.plist: {error}")
        # The manifest names one file, and its path is safe.
        status = inputs.check_apple(folder, manifests, item)
        require(status == "missing", f"KernelCache: {status}")
        path = copy(archive, manifests[0]["KernelCache"]["Info"]["Path"], folder)
    status = inputs.check_apple(folder, manifests, item)
    if status != "verified":
        path.unlink()
        raise Refused(f"KernelCache: {status}")
    log(f"{item.filename}: {path.stat().st_size} bytes, SHA-256 {item.expected_sha256} as pinned")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("folder", type=Path, help="new folder for --apple of tools/hid_target.py")
    try:
        fetch(parser.parse_args().folder)
    except (Refused, ipsw.Error) as error:
        sys.exit(f"K3: {error}")
    except FileExistsError:
        sys.exit("K3: the folder exists already")
    except (OSError, ValueError, LookupError, TypeError, RuntimeError, EOFError, zipfile.BadZipFile, zlib.error):
        sys.exit("K3: cannot read the archive or write its files")


if __name__ == "__main__":
    main()
