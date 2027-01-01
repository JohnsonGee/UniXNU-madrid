# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Write the vendor's charging modules into a copy of the Madrid kernel.

Every build of the kernel has room for them, see charging/linux/LinuxSpace.S. This tool links the modules of a phone
for the addresses of that room and for the functions of package/charging/linux. Run it before the kernel is prelinked.
The result contains code of the vendor, so keep it on the machine of its user.
"""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile

from charging_tree import charging_tree
from linux_modules import TASK, convert
from tree import ROOT, require

STORED = ROOT / "data/charging.json"
HEADER = struct.Struct("<3Q8I")
MAGIC = int.from_bytes(b"LXIMAG1\0", "little")
START = 64  # of the data behind the header
EMPTY = struct.pack("<I", 0xD4209A20)
ABS64 = 257


class Kernel:
    """Symbols and file positions of a 64-bit Mach-O."""

    def __init__(self, raw):
        self.raw = bytearray(raw)
        require(struct.unpack_from("<2I", raw) == (0xFEEDFACF, 0x100000C), "arm64 Mach-O")
        count, = struct.unpack_from("<I", raw, 16)
        self.segments, self.symbols, at = [], {}, 32
        for _ in range(count):
            command, size = struct.unpack_from("<2I", raw, at)
            require(size >= 8 and at + size <= len(raw), "Mach-O command")
            if command == 0x19:
                self.segments.append(struct.unpack_from("<4Q", raw, at + 24))
            elif command == 2:
                table, symbols, strings, length = struct.unpack_from("<4I", raw, at + 8)
                text = raw[strings:strings + length]
                for name, kind, _, _, value in struct.iter_unpack("<IBBHQ", raw[table:table + 16 * symbols]):
                    if kind & 0xE0 == 0 and kind & 0x0E == 0x0E:  # defined in a section and no debugging entry
                        self.symbols[text[name:text.index(b"\0", name)].decode()] = value
            at += size

    def room(self, name):
        """Return the address, the file position and the size between a symbol and its end."""
        start, end = (self.symbols.get(f"_lx_module_{name}{tail}") for tail in ("", "_end"))
        require(start and end and start < end, f"no room for the {name} of modules in this kernel")
        for address, _, offset, stored in self.segments:
            if address <= start and end <= address + stored:
                return start, offset + start - address, end - start
        raise ValueError(f"the room for {name} is not in the file")


def linked(text, code, data, symbols, out):
    """Return the code, the data, the offsets of addresses in the data and the position of the entry points."""
    source, obj, script, image = (out / name for name in ("modules.S", "modules.o", "modules.ld", "modules.elf"))
    source.write_text(text, encoding="utf8", newline="\n")
    subprocess.run(["clang", "--target=aarch64-none-elf", "-c", source, "-o", obj], check=True)
    script.write_text("\n".join(f"{name} = {value:#x};" for name, value in symbols.items()) +
                      f"\nSECTIONS {{ .text {code:#x} : {{ *(.text) }} .data {data + START:#x} : {{ *(.data) *(.bss) }}"
                      " /DISCARD/ : { *(.comment) } }\n", encoding="ascii")
    subprocess.run([shutil.which("ld.lld") or "ld.lld", "-static", "--no-relax", "--emit-relocs", "-z",
                    "max-page-size=4096", "-e", "lx_modules", "-T", script, obj, "-o", image], check=True)
    raw = image.read_bytes()
    table, = struct.unpack_from("<Q", raw, 40)
    count, names = struct.unpack_from("<HH", raw, 60)
    sections = [struct.unpack_from("<IIQQQQIIQQ", raw, table + 64 * i) for i in range(count)]
    strings = sections[names][4]
    named = {raw[strings + s[0]:raw.index(b"\0", strings + s[0])].decode(): s for s in sections}
    require(named[".text"][3] == code and named[".data"][3] == data + START and named[".data"][1] == 1, "module layout")
    body = [raw[s[4]:s[4] + s[5]] for s in (named[".text"], named[".data"])]
    addresses = []
    for at, info, _ in struct.iter_unpack("<QQq", raw[named[".rela.data"][4]:][:named[".rela.data"][5]]):
        require(info & 0xFFFFFFFF == ABS64, "data relocation")
        addresses.append(at - data)
    return *body, sorted(addresses), struct.unpack_from("<Q", raw, 24)[0] - data


def install(raw, modules, tree, known=None):
    kernel = Kernel(raw)
    text, report = convert(modules)
    if known:
        for key in ("kernel", "modules", "imports"):
            require(report[key] == known[key], f"these are not the modules of {known['release']}: {key}")
    wanted = [TASK, "lx_module", *("lx_" + name for name in report["imports"])]
    missing = [name for name in wanted if "_" + name not in kernel.symbols]
    require(not missing, f"the kernel lacks {', '.join(missing)}")
    symbols = {name: kernel.symbols["_" + name] for name in wanted}
    require(not symbols[TASK] % 4096, "alignment of the task")
    code, code_at, code_room = kernel.room("code")
    data, data_at, data_room = kernel.room("data")
    require(kernel.raw[code_at:code_at + code_room] == EMPTY * (code_room // 4) and
            not any(kernel.raw[data_at:data_at + data_room]), "this kernel has modules already")
    with tempfile.TemporaryDirectory() as temp:
        body, content, addresses, entries = linked(text, code, data, symbols, Path(temp))
    content = bytes(START) + content
    content += bytes(-len(content) % 8)
    relocations = len(content)
    table = struct.pack(f"<{len(addresses)}I", *addresses)
    table += bytes(-len(table) % 8)
    blob = charging_tree(tree, modules)
    # charging/ChargerBus.c knows the pin controllers by their numbers in this tree.
    require(not known or sha256(blob).hexdigest() == known["tree_sha256"],
            "this is not the device tree of these modules")
    total = relocations + len(table) + len(blob)
    require(len(body) <= code_room and total <= data_room,
            f"the modules need {len(body)} of {code_room} and {total} of {data_room} bytes")
    header = HEADER.pack(MAGIC, code, data, len(body), relocations, entries, relocations + len(table), len(blob),
                         relocations, len(addresses), 0)
    kernel.raw[code_at:code_at + len(body)] = body
    kernel.raw[data_at:data_at + total] = header + content[len(header):] + table + blob
    report.update(code=[len(body), code_room], data=[total, data_room], addresses=len(addresses),
                  tree_sha256=sha256(blob).hexdigest(), kernel_sha256=sha256(kernel.raw).hexdigest())
    return bytes(kernel.raw), report


def check(raw, known):
    """Confirm that a kernel without modules has the room and every function that they need."""
    kernel = Kernel(raw)
    missing = [name for name in [TASK, "lx_module", *("lx_" + name for name in known["imports"])]
               if "_" + name not in kernel.symbols]
    require(not missing, f"the kernel lacks {', '.join(missing)}")
    return {name: kernel.room(name)[2] for name in ("code", "data")}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("kernel", type=Path, help="Mach-O kernel before prelinking")
    parser.add_argument("--check", action="store_true", help="only confirm that the modules would fit")
    parser.add_argument("--modules", type=Path, help="directory with the .ko files of the phone")
    parser.add_argument("--tree", type=Path, help="merged device tree of the phone")
    parser.add_argument("--output", type=Path, help="the new kernel")
    args = parser.parse_args()
    known = json.loads(STORED.read_text("utf8"))
    if args.check:
        print(json.dumps(check(args.kernel.read_bytes(), known)))
        return
    if not (args.modules and args.tree and args.output):
        parser.error("--modules, --tree and --output are required")
    require(not args.output.exists(), f"{args.output} exists")
    raw, report = install(args.kernel.read_bytes(), args.modules, args.tree.read_bytes(), known)
    pending = args.output.with_name(args.output.name + ".new")
    pending.write_bytes(raw)
    os.replace(pending, args.output)
    print(f"{len(report['modules'])} modules, code {report['code'][0]} of {report['code'][1]}, "
          f"data {report['data'][0]} of {report['data'][1]} bytes")


if __name__ == "__main__":
    main()
