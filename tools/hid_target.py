# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Compare IOHIDBindings.S with IOHIDFamily in a local V57AP IPSW, then the thunks of K2's kernel with both (K3).

The release has no symbols. The class is found by the name that it registers, its methods by their slots and by the
declarations that sign the pointers there. See docs/hid-target.md.
"""
import argparse
from functools import cache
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
    from kc_image import Image, LC_FILESET_ENTRY, LC_SEGMENT_64, scan
finally:
    sys.path.pop(0)

# UniXNU links XNU at ARM64_LINK_ADDR of scripts/build-xnu-4k-baseline.sh, and kits/XnuPrelink moves Apple's whole
# fileset from its own base to that one. vm_kernel_slide counts from there, and so does the table in IOHIDBindings.S.
LINK = 0xfffffff007004000
FAMILY = "com.apple.iokit.IOHIDFamily"
CLASS, CLASS_SIZE = "IOHIDDevice", 0xd0   # with the size in the public headers
SLOTS = hid.PATH.with_name("IOHIDDevice.slots")
CONSTRUCTOR, DESTRUCTOR = "__ZN11IOHIDDeviceC2EPK11OSMetaClass", "__ZN11IOHIDDeviceD2Ev"
MH_KEXT_BUNDLE, MH_FILESET = 11, 12
VM_PROT_EXECUTE = 4
INSTRUCTIONS = 0x80000400  # S_ATTR_PURE_INSTRUCTIONS | S_ATTR_SOME_INSTRUCTIONS


class Refused(ValueError):
    """A diagnostic containing only public names."""


def require(ok, reason):
    if not ok:
        raise Refused(reason)


def discriminator(name):
    """The number that arm64e signs a method pointer with: SipHash-2-4 of the mangled name under a fixed key."""
    data, mask = name.encode(), (1 << 64) - 1
    k0, k1 = 0x794a1079ebc9d4b5, 0xd48187421b8bec6f
    a, b, c, d = k0 ^ 0x736f6d6570736575, k1 ^ 0x646f72616e646f6d, k0 ^ 0x6c7967656e657261, k1 ^ 0x7465646279746573

    def turn(value, bits):
        return (value << bits | value >> 64 - bits) & mask

    def mix(rounds):
        nonlocal a, b, c, d
        for _ in range(rounds):
            a, c = a + b & mask, c + d & mask
            b, d, a = turn(b, 13) ^ a, turn(d, 16) ^ c, turn(a, 32)
            c, a = c + b & mask, a + d & mask
            b, d, c = turn(b, 17) ^ c, turn(d, 21) ^ a, turn(c, 32)

    padded = data + bytes(7 - len(data) % 8) + bytes([len(data) & 255])
    for word, in struct.iter_unpack("<Q", padded):
        d ^= word
        mix(2)
        a ^= word
    c ^= 255
    mix(4)
    return (a ^ b ^ c ^ d) % 0xffff + 1


def exactly(*words):
    return [(0xffffffff, word) for word in words]


def address_in(register):
    return [(0x9f00001f, 0x90000000 | register), (0xffc003ff, 0x91000000 | register << 5 | register)]   # adrp, add


BTI = 0xd503245f
CALL = 0xfc000000, 0x94000000
# const OSMetaClass *getMetaClass() const
GETTER = exactly(BTI) + address_in(0) + exactly(0xd65f03c0)
# OSMetaClass(this, name, superclass, size), where the superclass comes from another component
REGISTRATION = address_in(0) + address_in(1) + [(0x9f00001f, 0x90000002), (0xffc003ff, 0xf9400042),
                                                (0xffe0001f, 0x52800003), CALL]
# IOHIDDevice(const OSMetaClass *meta): passes meta on to IOService, then signs and stores its own class table
STORE = (0x91004210, 0xaa0003f1, 0xf2e00011 | discriminator("_ZTV15OSMetaClassBase") << 5, 0xdac10a30, 0xf9000010)
CONSTRUCTOR_CODE = (exactly(BTI, 0xd503237f, 0xa9bf7bfd, 0x910003fd) + [CALL] + address_in(16)
                    + exactly(*STORE, 0xa8c17bfd, 0xd65f0fff))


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
    require((magic, cpu, actual) == (0xfeedfacf, 0x100000c, kind), "wrong ARM64 fileset or kext header: "
            f"magic {magic:#x}, CPU {cpu:#x}, type {actual}, expected {0xfeedfacf:#x}, {0x100000c:#x}, {kind}")
    pos, end = at + 32, at + 32 + size
    require(count <= size // 8 and end <= len(data), "invalid load command count or size: "
            f"{count} commands in {size} bytes, {len(data) - at - 32} bytes left in the file")
    names = set()
    for _ in range(count):
        require(pos + 8 <= end, f"truncated load command: {end - pos} bytes left for 8")
        cmd, length = struct.unpack_from("<II", data, pos)
        require(length >= 8 and length % 8 == 0 and pos + length <= end,
                f"invalid load command size: {length}, {end - pos} bytes left")
        if cmd == LC_FILESET_ENTRY:
            require(kind == MH_FILESET and length >= 32, f"invalid fileset entry: {length} bytes, file type {kind}")
            name_at, = struct.unpack_from("<I", data, pos + 24)
            stop = data.find(b"\0", pos + name_at, pos + length)
            require(name_at >= 32 and stop > pos + name_at,
                    f"invalid fileset name: no text at {name_at} in an entry of {length} bytes")
            name = data[pos + name_at:stop]
            require(name not in names, "ambiguous fileset entry")
            names.add(name)
        elif cmd == LC_SEGMENT_64:
            sections, = struct.unpack_from("<I", data, pos + 64) if length >= 72 else (0,)
            require(length == 72 + 80 * sections,
                    f"invalid segment or section count: {sections} sections in a command of {length} bytes")
        pos += length
    require(pos == end, f"inconsistent load command size: {end - pos} bytes after the last one")
    try:
        return Image(data, at)
    except (ValueError, IndexError, StopIteration, struct.error):
        raise Refused("invalid KernelCache image or missing segments") from None


@cache
def slots():
    """The public class table: the declaration behind every slot and, for 49 of them, the method in the thunks."""
    rows = [line.split() for line in SLOTS.read_text("utf8").splitlines() if line and not line.startswith("#")]
    require(all(len(row) in (1, 2) for row in rows), "invalid class table " + SLOTS.name)
    return tuple((row[0], row[1] if len(row) == 2 else None) for row in rows)


class Family:
    """The code and the signed pointers of IOHIDFamily in a fileset. tools/framebuffer_target.py reads another one."""
    component = FAMILY

    def __init__(self, data):
        data = bytes(data)
        cache = image_at(data, 0, MH_FILESET)
        name = self.component.rpartition(".")[2]
        require(self.component in cache.entries, f"missing fileset entry {self.component}")
        va, at = cache.entries[self.component]
        require(at and sum(off == at for _, off in cache.entries.values()) == 1, f"ambiguous {name} file offset")
        self.base, self.image = cache.base, image_at(data, at, MH_KEXT_BUNDLE)
        require(any(s["va"] == va and s["fileoff"] == at and s["filesize"] >= 32 for s in self.image.segments),
                f"{name} header address mismatch")
        try:
            self.pointers = cache.fixups()
            self.text, self.code = self.section("__TEXT_EXEC", "__text")
            self.const, _ = self.section("__DATA_CONST", "__const")
        except (ValueError, IndexError, StopIteration, struct.error):
            raise Refused(f"invalid sections or pointer chains in {name}") from None
        segment = next(s for s in self.image.segments if s["name"] == "__TEXT_EXEC")
        maximum, initial = struct.unpack_from("<II", data, segment["command_offset"] + 56)
        require(maximum & initial & VM_PROT_EXECUTE and self.text["flags"] & INSTRUCTIONS
                and not self.text["va"] % 4 and not self.text["size"] % 4, f"{name} has no executable code")
        self.words = struct.unpack(f"<{len(self.code) // 4}I", self.code)
        self.slots = slots()

    def section(self, segment, name):
        section, = (s for s in self.image.sections if (s["segment"], s["name"]) == (segment, name))
        return section, self.image.read(section["va"], section["size"])

    def matches(self, address, code):
        at = (address - self.text["va"]) // 4
        return (not address % 4 and 0 <= at <= len(self.words) - len(code)
                and all(self.words[at + n] & mask == value for n, (mask, value) in enumerate(code)))

    def find(self, code):
        mask, value = code[0]
        begin = self.text["va"]
        return [begin + 4 * n for n, word in enumerate(self.words)
                if word & mask == value and self.matches(begin + 4 * n, code)]

    def scan(self, address, count):
        """Calls and the addresses that the next instructions form."""
        at = address - self.text["va"]
        calls, references, _ = scan(self.code[at:at + 4 * count], address)
        return [target for _, target, _ in calls], [target for _, target, _ in references]

    def class_tables(self):
        """Every table that starts with the public slots: IOHIDDevice and the classes derived from it."""
        signed = [(1, 0, discriminator(declaration), 1) for declaration, _ in self.slots]
        end = self.const["va"] + self.const["size"] - 8 * len(signed)
        none = (None,)
        return [site for site in self.pointers if self.const["va"] <= site <= end
                and all(self.pointers.get(site + 8 * n, none)[1:] == row for n, row in enumerate(signed))]

    def slot(self, table, index):
        address = self.pointers[table + 8 * index][0]
        require(not address % 4, "misaligned method in a class table")
        return address

    def metaclass(self, table):
        index = [declaration for declaration, _ in self.slots].index("_ZNK15OSMetaClassBase12getMetaClassEv")
        getter = self.slot(table, index)
        return self.scan(getter, len(GETTER))[1][0] if self.matches(getter, GETTER) else None

    def first_call(self, address):
        inside = self.text["va"] <= address < self.text["va"] + self.text["size"]
        calls = self.scan(address, 8)[0] if inside else []
        return calls[0] if calls else None

    def methods(self):
        """Return the metaclass, and for each method that the component identifies its address and how."""
        named = [at for at in self.find(REGISTRATION)
                 if self.image.cstring(self.scan(at, len(REGISTRATION))[1][1]) == CLASS]
        require(len(named) == 1, f"no unique registration of {CLASS}")
        metaclass = self.scan(named[0], len(REGISTRATION))[1][0]
        size = self.words[(named[0] - self.text["va"]) // 4 + 6] >> 5 & 0xffff
        require(size == CLASS_SIZE, f"{CLASS} has {size:#x} bytes, the public headers {CLASS_SIZE:#x}")
        tables = self.class_tables()
        own = [table for table in tables if self.metaclass(table) == metaclass]
        require(len(own) == 1, f"no unique class table of {CLASS} with the public slots")
        table, = own
        found = {}
        for index, (_, method) in enumerate(self.slots):
            if method:
                address = self.slot(table, index)
                require(self.text["va"] <= address < self.text["va"] + self.text["size"],
                        f"method outside the code of IOHIDFamily: {method}")
                found[method] = address, f"slot {index}"
        # By the C++ ABI the constructor of a derived class first calls the one of its base. The symbol of a class
        # table, which the code adds 16 to, is two words before the first slot.
        code = [self.scan(at, len(CONSTRUCTOR_CODE)) + (at,) for at in self.find(CONSTRUCTOR_CODE)]
        starts = {calls[0] for calls, symbol, _ in code if symbol[0] + 16 in tables and symbol[0] + 16 != table}
        constructors = [at for _, symbol, at in code if symbol[0] + 16 == table]
        if len(constructors) == 1 and starts == set(constructors):
            found[CONSTRUCTOR] = constructors[0], "stores the class table, called by derived constructors"
        # Both destructors of a derived class end with the one of the base. The derived classes here add no code before.
        ends = {self.first_call(self.slot(other, index)) for other in tables if other != table for index in (0, 1)}
        if len(ends) == 1 and None not in ends:
            found[DESTRUCTOR] = ends.pop(), "called by derived destructors"
        return metaclass, found


def identify(data):
    """What the component itself shows: name -> (address after the move, evidence)."""
    family = Family(data)
    metaclass, found = family.methods()
    found[hid.METACLASS] = metaclass, f"registered as {CLASS}"
    return {name: (address + LINK - family.base, evidence) for name, (address, evidence) in found.items()}


def judge(expected, found):
    """One row for each method of IOHIDBindings.S: state, name, address in the release and evidence."""
    methods = [method for _, method in slots() if method]
    require(len(expected) == 51 and sorted(expected) == sorted([*methods, CONSTRUCTOR, DESTRUCTOR]),
            f"IOHIDBindings.S and {SLOTS.name} disagree")
    for name, address in expected.items():
        actual, evidence = found.get(name, (None, "no evidence"))
        state = "unconfirmed" if actual is None else "confirmed" if actual == address else "mismatch"
        yield state, name, actual, evidence


def linked(work, prefix=hid.PREFIX):
    """The kernel of K2, whose link address is the base of the prelinked collection."""
    try:
        data = hid.native_kernel(work)
    except (OSError, ValueError, RecursionError):
        raise Refused("K2: missing or invalid arm64e native-only kernel or staging record (size/SHA-256)") from None
    try:
        image = hid.load_image(data)
        symbols = hid.linked_symbols(image, prefix)
    except (ValueError, LookupError, StopIteration, struct.error):
        raise Refused("K2: malformed kernel or missing or ambiguous linked symbols") from None
    require(image.base == LINK, f"K2: the kernel is not linked at {LINK:#x}")
    return image, symbols


def verify(apple, work=None, log=print):
    """Check the table against the release, and with a K2 kernel also its thunks. Return the number of thunks."""
    kernel = linked(work) if work else None
    if kernel:
        log(f"Native kernel: {len(kernel[0].data)} bytes, SHA-256 {sha256(kernel[0].data).hexdigest()}")
    found = identify(kernelcache(apple))
    rows = list(judge(hid.read(), found))
    for state, name, address, evidence in rows:
        log(f"{state}: {name} {f'{address:#x}' if address else '-'} ({evidence})")
    count = {state: sum(row[0] == state for row in rows) for state in ("confirmed", "unconfirmed", "mismatch")}
    log(f"{FAMILY} iOS 27.0.1 (24A446, V57AP): " + ", ".join(f"{n} {state}" for state, n in count.items()))
    wrong = [f"{state} {name}" for state, name, *_ in rows if state != "confirmed"]
    require(not wrong, "IOHIDBindings.S: " + ", ".join(wrong))
    if not kernel:
        return 0
    bindings = {name: address for name, (address, _) in found.items()}
    try:
        return hid.check(*kernel, bindings)
    except (ValueError, struct.error) as error:
        name = str(error).removeprefix("HID thunk ")
        detail = f": {name}" if name in bindings else ""
        raise Refused(f"K2: missing or mismatched HID thunks{detail}") from None


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--work", type=Path, help="K2 work directory with kernel/kernel.macho and JSON. Without it "
                                                  "only the table is checked, which does not finish K3.")
    parser.add_argument("--apple", type=Path, required=True, help="extracted IPSW with BuildManifest.plist")
    args = parser.parse_args()
    try:
        count = verify(args.apple, args.work)
    except Refused as error:
        sys.exit(f"K3: {error}")
    except (OSError, ValueError, LookupError, TypeError, StopIteration, struct.error):
        sys.exit("K3: invalid input, linked symbols or HID thunk mismatch")
    print(f"K3: {count} linked HID thunks match" if args.work else
          "K3 target side only: no kernel was checked. Pass --work with the kernel of K2 to finish K3.")


if __name__ == "__main__":
    main()
