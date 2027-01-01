# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Compare K2's linked HID thunks with public IOHIDFamily definitions in a local IPSW (K3)."""
import argparse
from hashlib import sha256
from pathlib import Path
import struct
import sys
import tempfile
import tomllib
from types import SimpleNamespace

from build import ROOT, UNIXNU
import firmware_inputs as inputs
import hid_bindings as hid
from unixnu import ipsw

sys.path.insert(0, str(UNIXNU / "kits/XnuPrelink"))
try:
    from kc_image import Image, LC_FILESET_ENTRY, LC_SEGMENT_64, LC_SYMTAB
finally:
    sys.path.pop(0)

FAMILY = "com.apple.iokit.IOHIDFamily"
MH_KEXT_BUNDLE, MH_FILESET = 11, 12
VM_PROT_EXECUTE = 4
INSTRUCTIONS = 0x80000400  # S_ATTR_PURE_INSTRUCTIONS | S_ATTR_SOME_INSTRUCTIONS
N_EXT, N_SECT = 1, 0x0e
NLIST = struct.Struct("<IBBHQ")


class Refused(ValueError):
    """A diagnostic containing only public names."""


def require(ok, reason):
    if not ok:
        raise Refused(reason)


def kernelcache(apple):
    """Supply only the pinned raw member to UniXNU. Never construct a remote or archive reader."""
    target, groups = inputs.inventory()
    require((target["product"], target["version"], target["build"], target["device_class"]) ==
            ("iPhone18,3", "27.0.1", "24A446", "v57ap"), "HID bindings require iOS 27.0.1 (24A446, V57AP)")
    members = [item for item in groups["apple"] if item.name == "KernelCache"]
    require(len(members) == 1 and members[0].expected_sha256, "missing or unpinned KernelCache")
    item = members[0]
    manifests, error = inputs.identities(apple, target)
    require(not error, f"BuildManifest.plist: {error}")
    status = inputs.check_apple(apple, manifests, item)
    require(status == "verified", f"KernelCache: {status}")
    relative = manifests[0]["KernelCache"]["Info"]["Path"]
    raw = inputs.local_file(apple, relative).read_bytes()
    # Check the bytes being handed to the decoder, even if the file changed after F3.
    require(sha256(raw).hexdigest() == item.expected_sha256, "KernelCache SHA-256 changed after verification")
    ctx = SimpleNamespace(board=tomllib.loads((ROOT / "board.toml").read_text("utf8")))
    with tempfile.TemporaryDirectory(prefix="madrid-k3-") as scratch:
        cache = Path(scratch)
        require(not cache.resolve().is_relative_to(ROOT), "select a temporary directory outside the repository")
        source = SimpleNamespace(cache=cache, read={"KernelCache": raw}.__getitem__)
        try:
            return ipsw.kernelcache(ctx, source).read_bytes()
        except (ipsw.Error, OSError, ValueError, IndexError, struct.error):
            raise Refused("KernelCache decompression failed; check the local LZFSE decoder and IM4P") from None


def image_at(data, at, kind):
    """Bound the load commands before Image walks them. Its entries dictionary folds duplicate names."""
    require(0 <= at <= len(data) - 32, "missing Mach-O header in KernelCache")
    magic, cpu, _, actual, count, size = struct.unpack_from("<6I", data, at)
    require((magic, cpu, actual) == (0xfeedfacf, 0x100000c, kind), "wrong ARM64 fileset or kext header")
    pos, end = at + 32, at + 32 + size
    require(count <= size // 8 and end <= len(data), "invalid load command count or size")
    names = set()
    for _ in range(count):
        require(pos + 8 <= end, "truncated load command")
        cmd, length = struct.unpack_from("<II", data, pos)
        require(length >= 8 and length % 8 == 0 and pos + length <= end, "invalid load command size")
        if cmd == LC_FILESET_ENTRY:
            require(kind == MH_FILESET and length >= 32, "invalid fileset entry")
            name_at, = struct.unpack_from("<I", data, pos + 24)
            stop = data.find(b"\0", pos + name_at, pos + length)
            require(name_at >= 32 and stop > pos + name_at, "invalid fileset name")
            name = data[pos + name_at:stop]
            require(name not in names, "ambiguous fileset entry")
            names.add(name)
        elif cmd == LC_SEGMENT_64:
            require(length >= 72 and length == 72 + 80 * struct.unpack_from("<I", data, pos + 64)[0],
                    "invalid segment or section count")
        elif cmd == LC_SYMTAB:
            require(length == 24, "invalid LC_SYMTAB")
        pos += length
    require(pos == end, "inconsistent load command size")
    try:
        return Image(data, at)
    except (ValueError, IndexError, StopIteration, struct.error):
        raise Refused("invalid KernelCache image or missing segments") from None


def check_section(image, owners, index, address, name):
    require(1 <= index <= len(owners), f"invalid section for {name}")
    segment, section = owners[index - 1], image.sections[index - 1]
    method = name != hid.METACLASS
    end = address + (4 if method else 1)
    require(address and section["segment"] == segment["name"] != "__LINKEDIT"
            and segment["va"] <= section["va"] <= address
            and end <= section["va"] + section["size"] <= segment["va"] + segment["size"] <= 1 << 64,
            f"definition outside its section: {name}")
    if not method:
        require(not section["flags"] & INSTRUCTIONS, "IOHIDDevice metaclass in an instruction section")
        return
    maximum, initial = struct.unpack_from("<II", image.data, segment["command_offset"] + 56)
    require(maximum & initial & VM_PROT_EXECUTE and section["flags"] & INSTRUCTIONS and not address % 4
            and (section["flags"] & 255) not in (1, 12, 18)  # zero-fill sections
            and end <= segment["va"] + segment["filesize"]
            and segment["fileoff"] + segment["filesize"] <= len(image.data),
            f"method outside file-backed executable code: {name}")


def definitions(data):
    """Read only N_EXT | N_SECT definitions from the target kext's own LC_SYMTAB."""
    data = bytes(data)
    expected = hid.read()
    require(len(expected) == 51, "expected 51 HID methods in IOHIDBindings.S")
    cache = image_at(data, 0, MH_FILESET)
    require(FAMILY in cache.entries, f"missing fileset entry {FAMILY}")
    va, at = cache.entries[FAMILY]
    require(at and sum(off == at for _, off in cache.entries.values()) == 1, "ambiguous IOHIDFamily file offset")
    family = image_at(data, at, MH_KEXT_BUNDLE)
    require(any(s["va"] == va and s["fileoff"] == at and s["filesize"] >= 32 for s in family.segments),
            "IOHIDFamily header address mismatch")
    tables = [offset for cmd, offset, _ in family.commands if cmd == LC_SYMTAB]
    require(len(tables) == 1, "IOHIDFamily public symbol table missing or ambiguous")
    symoff, count, strings, size = struct.unpack_from("<4I", data, tables[0] + 8)
    limit = symoff + count * NLIST.size
    require(count and size and limit <= len(data) and strings + size <= len(data)
            and (limit <= strings or strings + size <= symoff), "invalid or empty IOHIDFamily symbol table")
    owners = []
    for segment in family.segments:
        sections, = struct.unpack_from("<I", data, segment["command_offset"] + 64)
        owners.extend([segment] * sections)
    wanted = {name.encode(): name for name in (*expected, hid.METACLASS)}
    found = {}
    # external_definitions also accepts local symbols and coalesces duplicates at one address.
    for index, flags, section, _, address in NLIST.iter_unpack(memoryview(data)[symoff:limit]):
        if flags != (N_EXT | N_SECT):
            continue
        stop = data.find(b"\0", strings + index, strings + size)
        require(index < size and stop >= 0, "invalid IOHIDFamily symbol string")
        name = wanted.get(data[strings + index:stop])
        if name is None:
            continue
        require(name not in found, f"ambiguous IOHIDFamily definition: {name}")
        check_section(family, owners, section, address, name)
        found[name] = address
    for name in wanted.values():
        require(name in found, f"missing public IOHIDFamily definition: {name}")
        if name != hid.METACLASS:
            require(found[name] == expected[name], f"IOHIDFamily address mismatch: {name}")
    return found


def verify(work, apple):
    try:
        data = hid.native_kernel(work)
    except (OSError, ValueError, RecursionError):
        raise Refused("K2: missing or invalid arm64e native-only kernel or staging record (size/SHA-256)") from None
    try:
        image = hid.load_image(data)
        symbols = hid.linked_symbols(image)
    except (ValueError, LookupError, StopIteration, struct.error):
        raise Refused("K2: malformed kernel or missing or ambiguous linked symbols") from None
    bindings = definitions(kernelcache(apple))
    try:
        return hid.check(image, symbols, bindings)
    except (ValueError, struct.error) as error:
        name = str(error).removeprefix("HID thunk ")
        detail = f": {name}" if name in bindings else ""
        raise Refused(f"K2: missing or mismatched HID thunks{detail}") from None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", type=Path, required=True, help="K2 work directory with kernel/kernel.macho and JSON")
    parser.add_argument("--apple", type=Path, required=True, help="extracted IPSW with BuildManifest.plist")
    args = parser.parse_args()
    try:
        count = verify(args.work, args.apple)
    except Refused as error:
        sys.exit(f"K3: {error}")
    except (OSError, ValueError, LookupError, TypeError, StopIteration, struct.error):
        sys.exit("K3: invalid input, linked symbols or HID thunk mismatch")
    print(f"K3: {FAMILY} iOS 27.0.1 (24A446, V57AP): {count} linked HID thunks match; gMetaClass is defined")


if __name__ == "__main__":
    main()
