# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""List local build inputs, or check the selected folders offline. See docs/firmware-inputs.md."""
import argparse
from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path
import plistlib
import re
import stat
import tomllib
from xml.parsers.expat import ExpatError

ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class Input:
    name: str
    source: str
    use: str
    expected_sha256: str | None
    filename: str | None

    def __post_init__(self):
        if self.expected_sha256 is not None and not re.fullmatch("[0-9a-f]{64}", self.expected_sha256):
            raise ValueError(f"{self.name}: malformed SHA-256")


class Unique(dict):
    """Reject duplicate entries in the file list, charging JSON and Apple plist."""

    def __init__(self, pairs=()):
        super().__init__()
        for name, value in pairs:
            self[name] = value

    def __setitem__(self, key, value):
        if key in self:
            raise ValueError("duplicate input or manifest key")
        super().__setitem__(key, value)


def file_list(path):
    rows = Unique()
    for line in path.read_text("utf8").splitlines():
        if "|" not in line:
            continue
        if not line.startswith("# "):
            raise ValueError("expected a comment in proprietary-files.txt")
        name, source, key, use = (part.strip() for part in line[2:].split("|"))
        if not all((name, source, key, use)):
            raise ValueError("incomplete row in proprietary-files.txt")
        rows[name] = source, key, use
    return rows


def inventory(root=ROOT):
    """Resolve the public list against this board's profile and the two stock manifests."""
    def toml(path):
        return tomllib.loads((root / path).read_text("utf8"))

    profile = toml("board.toml")["board"]["os_profile"]
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", profile):
        raise ValueError("invalid board.os_profile")
    target = toml(f"os-profiles/{profile}/profile.toml")
    if target["os"]["name"] != profile:
        raise ValueError("board and OS profile disagree")
    ipsw = target["ipsw"]
    if not all(type(ipsw[key]) is int for key in ("chip_id", "board_id")):
        raise ValueError("invalid IPSW chip or board ID")
    pins = ipsw.get("sha256", {})
    rows = file_list(root / "proprietary-files.txt")
    tree, modules = "merged-0.dtb", "modules/*.ko"
    if not ipsw["fetch"] or set(rows) != {tree, modules, *ipsw["fetch"]} or len(rows) != 2 + len(ipsw["fetch"]):
        raise ValueError("proprietary-files.txt and ipsw.fetch disagree")

    stock_source, stock_file, stock_use = rows[tree]
    module_source, module_file, module_use = rows[modules]
    if (stock_file, module_file) != ("tools/stock.toml", "data/charging.json"):
        raise ValueError("unknown stock manifest")
    stock = toml(stock_file)
    charging = json.loads((root / module_file).read_bytes(), object_pairs_hook=Unique)
    release = stock["release"]
    if not release or charging["release"] != release or not charging["modules"]:
        raise ValueError("board data and charging policy need the same release and a module list")
    vendor = [Input(tree, f"{release} {stock_source}", stock_use, stock["sha256"], tree)]
    source = f"{release} {module_source} (kernel {charging['kernel']})"
    for name, digest in charging["modules"].items():
        if not re.fullmatch("[a-zA-Z0-9_]+", name):
            raise ValueError("invalid charging module name")
        filename = modules.replace("*", name)
        vendor.append(Input(filename, source, module_use, digest, filename))

    apple = []
    source = f"Apple {ipsw['product']} {ipsw['device_class']} {ipsw['version']} {ipsw['build']} {ipsw['url']}"
    for name in ipsw["fetch"]:
        origin, key, use = rows[name]
        if origin != "ipsw":
            raise ValueError(f"{name}: expected an IPSW component")
        filename = None if key == "-" else key
        apple.append(Input(name, source, use, pins.get(filename), filename))
    files = [item.filename for item in apple if item.filename]
    if len(set(files)) != len(files) or pins.keys() - set(files):
        raise ValueError("duplicate or unused ipsw.sha256 entry")
    return ipsw, {"apple": apple, "stock": vendor}


def local_file(folder, relative):
    """Only regular files below the supplied folder, including on Windows."""
    parts = relative.split("/")
    if not all(re.fullmatch(r"[a-zA-Z0-9_+-][a-zA-Z0-9_.,+-]*", part) and not part.endswith(".") for part in parts):
        raise ValueError("invalid relative path")
    path = folder
    for index, part in enumerate(parts):
        path /= part
        info = path.lstat()
        expected = stat.S_ISREG if index == len(parts) - 1 else stat.S_ISDIR
        if not expected(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("link or unexpected file type")
    return path


def check_file(folder, relative, item):
    try:
        with local_file(folder, relative).open("rb") as stream:
            if not stream.read(1):
                return "empty"
            if item.expected_sha256 is None:
                return "unpinned"
            stream.seek(0)
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
            return "verified" if digest == item.expected_sha256 else "sha256-mismatch"
    except FileNotFoundError:
        return "missing"
    except ValueError:
        return "unsafe-path"
    except OSError:
        return "unreadable"


def customer_installs(entries):
    """Leave out what the manifest itself marks as something else than the installed customer system.

    A research install has its own kernel. Two labels have to say so. The recovery system has its own trust cache
    and is the variant that a customer install names. Anything else stays, and check_apple refuses a conflict.
    """
    def research(info):
        return (info.get("Variant", "").startswith("Research ")
                and info.get("VariantContents", {}).get("InstalledKernelCache") == "Research")

    customer = [entry for entry in entries if not research(entry["Info"])]
    recovery = {entry["Info"].get("RecoveryVariant") for entry in customer} - {None}
    return [entry for entry in customer
            if "RecoveryVariant" in entry["Info"] or entry["Info"].get("Variant") not in recovery]


def identities(folder, ipsw):
    """Use the local BuildManifest only for selection. It cannot supply trusted hashes."""
    def number(value):
        if type(value) is int:
            return value
        return int(value, 0)

    try:
        with local_file(folder, "BuildManifest.plist").open("rb") as stream:
            limit = 32 << 20
            data = stream.read(limit + 1)
        if len(data) > limit:
            return [], "invalid-manifest"
        manifest = plistlib.loads(data, dict_type=Unique)
        if (manifest["ProductVersion"], manifest["ProductBuildVersion"]) != (ipsw["version"], ipsw["build"]):
            return [], "wrong-version"
        products = manifest["SupportedProductTypes"]
        if not isinstance(products, list) or ipsw["product"] not in products:
            return [], "wrong-device"
        matches = [entry for entry in manifest["BuildIdentities"]
                   if entry["Info"]["DeviceClass"].lower() == ipsw["device_class"].lower()
                   and number(entry["ApChipID"]) == ipsw["chip_id"] and number(entry["ApBoardID"]) == ipsw["board_id"]]
        if not matches:
            return [], "wrong-device"
        matches = [entry["Manifest"] for entry in customer_installs(matches)]
        return matches, None if matches else "missing-component"
    except FileNotFoundError:
        return [], "missing-manifest"
    except OSError:
        return [], "unreadable-manifest"
    except (plistlib.InvalidFileException, ExpatError, ValueError, LookupError, TypeError, AttributeError,
            OverflowError, RecursionError):
        return [], "invalid-manifest"


def check_apple(folder, manifests, item):
    try:
        paths = [entry[item.name]["Info"]["Path"] if item.name in entry else None for entry in manifests]
        if all(path is None for path in paths):
            return "missing-component"
        if not all(isinstance(path, str) and path == paths[0] for path in paths):
            return "ambiguous-component"
        relative = paths[0]
        if item.filename and relative.rsplit("/", 1)[-1] != item.filename:
            return "wrong-component"
        return check_file(folder, relative, item)
    except (KeyError, TypeError, IndexError):
        return "invalid-manifest"


def report(ipsw, groups, apple=None, stock=None):
    listing = apple is None and stock is None
    if apple is not None:
        manifests, error = identities(apple, ipsw)
    for group, folder in (("apple", apple), ("stock", stock)):
        if not listing and folder is None:
            continue
        for item in groups[group]:
            if listing:
                status = "not-checked"
            elif group == "apple":
                status = error or check_apple(folder, manifests, item)
            else:
                status = check_file(folder, item.filename, item)
            yield dict(group=group, **asdict(item), status=status)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apple", type=Path, help="extracted IPSW folder with BuildManifest.plist")
    parser.add_argument("--stock", type=Path, help="folder with merged-0.dtb and modules/*.ko")
    parser.add_argument("--json", action="store_true", help="print JSON with public metadata and status only")
    args = parser.parse_args()
    try:
        rows = list(report(*inventory(), args.apple, args.stock))
    except OSError:
        parser.error("cannot read public input configuration")
    except (KeyError, TypeError, AttributeError, ValueError) as error:
        parser.error(f"invalid public input configuration: {error}")
    if args.json:
        print(json.dumps(rows, indent=2))
    else:
        for row in rows:
            name = row["name"]
            if row["group"] == "apple" and row["filename"]:
                name += f" ({row['filename']})"
            print(f"{row['status']}: {name} | {row['source']} | {row['use']} | "
                  f"expected SHA-256: {row['expected_sha256'] or 'unpinned'}")
    return any(row["status"] not in ("not-checked", "verified") for row in rows)


if __name__ == "__main__":
    raise SystemExit(main())
