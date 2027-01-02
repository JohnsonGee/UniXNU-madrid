# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Made-up native kernel and kernel collection, prelinked by the pinned emitter of UniXNU.

No address, name or byte comes from an Apple file. Only the two link bases are those that the emitter expects.
"""
from hashlib import sha256
import json
from pathlib import Path
import plistlib
from struct import pack
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from build import UNIXNU

KIT = UNIXNU / "kits/XnuPrelink"
sys.path.insert(0, str(KIT))
try:
    from fileset_match import MATCHER_VERSION, matcher_signature
    from kc_image import Image
finally:
    sys.path.pop(0)

P = 0x4000
CACHE, NATIVE = 0xfffffe0007004000, 0xfffffff007004000
ALPHA, BETA, GAMMA, KPI = (f"org.example.{name}" for name in ("alpha", "beta.", "gamma", "kpi.."))
OLD_FUNCTION, NEW_FUNCTION = CACHE + 15 * P, NATIVE + 4 * P + 0x10   # one more function follows 16 bytes later
OLD_DATA = CACHE + 24 * P
SITE, TARGET = CACHE + 23 * P + 0x20, CACHE + 13 * P + 0x2040   # a pointer of alpha into beta
# Of the native kernel: number of the section and address
SYMBOLS = {"_function": (3, NEW_FUNCTION), "_second": (3, NEW_FUNCTION + 0x10), "_inside": (3, NEW_FUNCTION + 4),
           "_constant": (1, NATIVE + P), "_data": (4, NATIVE + 8 * P)}


def segment(name, base, offset, size, prot=1, sections=(), stored=None):
    """One LC_SEGMENT_64. Sections are (name, offset in the segment, size, flags)."""
    stored = size if stored is None else stored
    body = b"".join(pack("<16s16s2Q8I", label.encode(), name.encode(), base + offset + at, length, offset + at, 2, 0, 0,
                         flags, 0, 0, 0) for label, at, length, flags in sections)
    return pack("<2I16s4Q4I", 0x19, 72 + len(body), name.encode(), base + offset, size, offset if stored else 0, stored,
                prot, prot, len(sections), 0) + body


def header(kind, commands):
    body = b"".join(commands)
    return pack("<8I", 0xfeedfacf, 0x100000c, 0xc0000002, kind, len(commands), len(body), 0, 0) + body


def uleb(value):
    data = bytearray()
    while value >= 0x80:
        data.append(value & 0x7f | 0x80)
        value >>= 7
    return bytes((*data, value))


def thread(pc):
    return pack("<4I", 5, 288, 6, 68) + bytes(256) + pack("<2Q", pc, 0)


def entry(name, offset):
    text = name.encode() + b"\0"
    text += bytes(-len(text) % 8)
    return pack("<2I2Q2I", 0x80000035, 32 + len(text), CACHE + offset, offset, 32, 0) + text


def put(image, *parts):
    for at, blob in parts:
        image[at:at + len(blob)] = blob


def native_kernel():
    image = bytearray(11 * P)
    rows = [("__TEXT", 0, 2 * P, 1, [("__const", P, 0x200, 0), ("__fips_hmacs", P + 0x200, 32, 0)]),
            ("__DATA_CONST", 2 * P, P, 3), ("__LASTDATA_CONST", 3 * P, P, 3),
            ("__TEXT_EXEC", 4 * P, P, 5, [("__text", 0, 0x100, 0x80000400)]), ("__KLD", 5 * P, P, 5),
            ("__LAST", 6 * P, 0, 5), ("__KLDDATA", 6 * P, P, 3), ("__BOOTDATA", 7 * P, P, 3),
            ("__DATA", 8 * P, P, 3, [("__data", 0, 0x100, 0)]), ("__PRELINK_DATA", 9 * P, 0, 3),
            ("__LINKINFO", 9 * P, P, 1), ("__LINKEDIT", 10 * P, P, 1)]
    commands = [segment(row[0], NATIVE, *row[1:]) for row in rows]
    names = b"\0" + b"".join(name.encode() + b"\0" for name in SYMBOLS)
    symbols = b"".join(pack("<I2BHQ", names.index(name.encode() + b"\0"), 0xf, section, 0, address)
                       for name, (section, address) in SYMBOLS.items())
    # Split-segment information without a single relocation, function starts and symbols
    commands += [thread(NATIVE + 4 * P), pack("<4I", 0x1e, 16, 10 * P, 8), pack("<4I", 0x26, 16, 10 * P + 8, 8),
                 pack("<6I", 2, 24, 10 * P + 16, len(SYMBOLS), 10 * P + 0x400, len(names))]
    put(image, (0, header(2, commands)), (4 * P, b"\x1f\x20\x03\xd5" * 64), (10 * P, b"\x7f"),
        (10 * P + 8, uleb(NEW_FUNCTION - NATIVE) + uleb(0x10)), (10 * P + 16, symbols), (10 * P + 0x400, names))
    return bytes(image)


def collection():
    """Root segments in the order of a kernelcache, with two components that are kept and one that is not."""
    image = bytearray(27 * P)
    roots = [("__TEXT", 0, P, 1), ("__PRELINK_TEXT", P, 7 * P, 1), ("__DATA_CONST", 8 * P, 5 * P, 3),
             # The emitter shortens this segment, but not its section.
             ("__TEXT_EXEC", 13 * P, 9 * P, 5, [("__text", 0, 9 * P, 0x80000400)]), ("__PRELINK_INFO", 22 * P, P, 3),
             ("__DATA", 23 * P, 3 * P, 3), ("__LINKEDIT", 26 * P, P, 1)]
    link = segment("__LINKEDIT", CACHE, 26 * P, P)
    # The components share pages, as they do in a real collection.
    kexts = [(ALPHA, P, 11 * P, 13 * P, 23 * P), (GAMMA, P + 0x1000, 11 * P + 0x1000, 13 * P + 0x1000, 23 * P + 0x1000),
             (BETA, P + 0x2000, 11 * P + 0x2000, 13 * P + 0x2000, 23 * P + 0x2000)]
    for _, text, const, code, data in kexts:
        put(image, (text, header(11, [
            segment("__TEXT", CACHE, text, 0x1000), segment("__DATA_CONST", CACHE, const, 0x1000, 3),
            segment("__TEXT_EXEC", CACHE, code, 0x1000, 5, [("__text", 0, 0x100, 0x80000400)]),
            segment("__DATA", CACHE, data, 0x1000, 3, [("__data", 0, 0x1000, 0)]), link])))
    old = [segment("__TEXT", CACHE, 2 * P, P), segment("__DATA_CONST", CACHE, 8 * P, 3 * P, 3),
           segment("__TEXT_EXEC", CACHE, 14 * P, 8 * P, 5), segment("__DATA", CACHE, 24 * P, 2 * P, 3), link,
           pack("<4I", 0x26, 16, 26 * P + 64, 8)]
    libraries = {ALPHA: {GAMMA: "1", KPI: "1"}, GAMMA: {KPI: "1"}, BETA: {KPI: "1"}}
    info = [{"CFBundleIdentifier": name, "OSBundleLibraries": libraries[name],
             "_PrelinkExecutableLoadAddr": CACHE + text - (1 << 64)} for name, text, *_ in kexts]
    info.append({"CFBundleIdentifier": KPI, "_PrelinkExecutableLoadAddr": (1 << 63) - 1})
    commands = [segment(name, CACHE, *row) for name, *row in roots]
    commands += [entry("com.apple.kernel", 2 * P), *(entry(name, text) for name, text, *_ in kexts),
                 thread(CACHE + 14 * P), pack("<4I", 0x80000034, 16, 26 * P, 64)]
    call = 0x94000000 | (OLD_FUNCTION - CACHE - 13 * P) // 4   # alpha calls a function of the old kernel
    put(image, (0, header(12, commands)), (2 * P, header(2, old)), (13 * P, pack("<I", call)),
        (22 * P, plistlib.dumps({"_PrelinkInfoDictionary": info}) + b"\0"),
        # One chain in __DATA, with one pointer
        (SITE - CACHE, pack("<Q", TARGET - CACHE)),
        (26 * P, pack("<9I", 0, 28, 28, 28, 0, 1, 0, 1, 8) + pack("<I2HQI2H", 24, P, 8, 23 * P, 0, 1, SITE % P)),
        (26 * P + 64, uleb(OLD_FUNCTION - CACHE - 2 * P) + uleb(0x10)))
    return bytes(image)


def prelink(folder, *options, matched=True):
    """Run emit_prelink.py as UniXNU does. Return its exit status. Kernel and record are left in the folder."""
    native, cache, pairs, output = (folder / name for name in ("native", "cache", "pairs.json", "kernel.macho"))
    native.write_bytes(native_kernel())
    cache.write_bytes(collection())
    functions = {hex(OLD_FUNCTION): {"native": hex(NEW_FUNCTION)}} if matched else {}
    pairs.write_text(json.dumps({
        "inputs": {"kernelcache_sha256": sha256(cache.read_bytes()).hexdigest(),
                   "native_sha256": sha256(native.read_bytes()).hexdigest(), "entry": "com.apple.kernel"},
        "matcher_version": MATCHER_VERSION, "matcher_signature": matcher_signature(),
        "functions": functions, "data": {}}), "utf8")
    return subprocess.run([sys.executable, "-B", KIT / "emit_prelink.py", "--kernel", native, "--prelinked", cache,
                           "--slide=0", "--root", ALPHA, "--fileset-map", pairs, "--page-size", str(P), *options,
                           "--output", output], capture_output=True, text=True)
