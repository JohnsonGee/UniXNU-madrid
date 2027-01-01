# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Turn the vendor's charging modules into AArch64 ELF assembly for the runtime in package/charging/linux.

The input is a directory with the .ko files of the phone. They are GPL code of the vendor, so neither they nor the
output belong into the repository. tools/install_modules.py links the output for the addresses of a kernel. The
instructions stay as they are, with these exceptions:

- Every relocation becomes a symbolic operand for the linker of the target.
- Reads of SP_EL0, which holds the running task in Linux, load the address of lx_task.
- Writes to other system registers, which only copies from user memory need, become a breakpoint.
"""
import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import re
import struct

from tree import require

# Initialized in this order, except that the dependencies of a module come first.
MODULES = (
    "mca_sysfs", "mca_log", "mca_parse_dts", "mca_event", "mca_hwid", "mca_workqueue", "mca_voter",
    "mca_charge_mievent", "mca_strategy_class", "mca_strategy_fg_class", "mca_protocol_class", "mca_protocol_pd_class",
    "mca_protocol_qc_class", "mca_platform_bc12_class", "mca_platform_loadsw_class", "mca_platform_wireless_class",
    "mca_platform_buckchg_class", "mca_platform_cp_class", "mca_platform_fg_ic_ops", "mca_charge_interface",
    "mca_smart_charge", "mca_bmd", "mca_lpd_detect", "mca_pbb", "mca_vbat_ovp_monitor", "mca_adsp_glink",
    "mca_qcom_subpmic_proxy", "qcom_adsp_pd_protocol", "sc8581", "bq27z561", "mca_strategy_fg_comp",
    "mca_charger_thermal", "mca_buckchg_jeita", "mca_strategy_pulsechg", "mca_strategy_buckchg", "mca_pd_auth",
    "mca_strategy_quickchg_comp", "mca_connector_antiburn", "mca_business_battery_comp", "mca_business_charger_comp")
CODE = (".text", ".init.text")
DATA = (".rodata", ".data", ".init.data", ".codetag.alloc_tags")
PAGE, ADD, CALL, POINTER = 275, 277, 283, 257
LOADS = {278: 0, 284: 1, 285: 2, 286: 3, 299: 4}  # LDST8 to LDST128
SP_EL0 = 0xD5384100
TASK, MODULE = "lx_task", "lx_module"


class Module:
    def __init__(self, path):
        b = self.raw = path.read_bytes()
        require(b[:6] == b"\x7fELF\x02\x01" and struct.unpack_from("<HH", b, 16) == (1, 183), f"{path.name} header")
        self.name = path.stem
        offset, = struct.unpack_from("<Q", b, 40)
        count, names = struct.unpack_from("<HH", b, 60)
        self.sections = [struct.unpack_from("<IIQQQQIIQQ", b, offset + 64 * i) for i in range(count)]
        text = self.sections[names][4]
        self.names = [self.string(text + s[0]) for s in self.sections]
        table, = (s for s in self.sections if s[1] == 2)
        text = self.sections[table[6]][4]
        self.symbols = []
        for i in range(table[5] // 24):
            name, info, _, section, value, size = struct.unpack_from("<IBBHQQ", b, table[4] + 24 * i)
            self.symbols.append((self.string(text + name), info & 15, info >> 4, section, value, size))
        self.relocations = {}
        for s in self.sections:
            require(s[1] != 9, f"{path.name} REL section")
            if s[1] == 4:
                rows = self.relocations.setdefault(s[7], {})
                for at in range(s[4], s[4] + s[5], 24):
                    where, info, addend = struct.unpack_from("<QQq", b, at)
                    require(where not in rows, f"{path.name} double relocation")
                    rows[where] = (info >> 32, info & 0xffffffff, addend)

    def string(self, at):
        return self.raw[at:self.raw.index(b"\0", at)].decode()

    def content(self, index):
        _, kind, _, _, offset, size = self.sections[index][:6]
        return bytes(size) if kind == 8 else self.raw[offset:offset + size]

    def index(self, name):
        return self.names.index(name) if name in self.names else None

    def exports(self):
        """Names in __ksymtab_strings, which the module offers to others."""
        i = self.index("__ksymtab_strings")
        return set(filter(None, self.content(i).decode().split("\0"))) if i is not None else set()

    def info(self, key):
        fields = self.content(self.index(".modinfo")).split(b"\0")
        return [f.decode().partition("=")[2] for f in fields if f.startswith(key.encode() + b"=")]


def label(module, section, offset=None):
    base = f"lm_{module.name}_{re.sub('[^a-zA-Z0-9]', '_', module.names[section]).strip('_')}"
    return base if offset is None else f"{base}_{offset:x}"


def load_name(word):
    """Name the plain 64-bit, 32-bit, 16-bit or 8-bit loads and stores that carry a page offset."""
    require(word & 0x3B000000 == 0x39000000 and not word & 0x3FFC00, f"load {word:#x}")
    size, vector, op = word >> 30, word >> 26 & 1, word >> 22 & 3
    if vector:
        scale = 4 if op & 2 else size
        return scale, ("ldr" if op & 1 else "str"), "bhsdq"[scale]
    names = {(0, 0): ("strb", "w"), (0, 1): ("ldrb", "w"), (0, 2): ("ldrsb", "x"), (0, 3): ("ldrsb", "w"),
             (1, 0): ("strh", "w"), (1, 1): ("ldrh", "w"), (1, 2): ("ldrsh", "x"), (1, 3): ("ldrsh", "w"),
             (2, 0): ("str", "w"), (2, 1): ("ldr", "w"), (2, 2): ("ldrsw", "x"),
             (3, 0): ("str", "x"), (3, 1): ("ldr", "x")}
    require((size, op) in names, f"load {word:#x}")
    return (size, *names[size, op])


class Linker:
    def __init__(self, modules):
        self.modules, self.lines = modules, []
        self.providers = {name: m for m in modules for name in m.exports()}
        self.kernel = {}
        self.patched = Counter()
        self.kept = set()

    def target(self, module, relocation):
        """Return the symbol and the offset text of a relocation target."""
        index, _, addend = relocation
        name, kind, binding, section, value, _ = module.symbols[index]
        if section == 0:
            provider = self.providers.get(name)
            if provider:
                # Exported names are global. Look the definition up in the providing module.
                row, = (s for s in provider.symbols if s[0] == name and s[3] and s[2])
                module, section, value = provider, row[3], row[4]
            else:
                if re.fullmatch(r"__this_module", name):
                    name = MODULE
                else:
                    self.kernel.setdefault(name, set()).add(module.name)
                    name = "lx_" + name
                return name, f"+{addend}" if addend else ""
        if module.names[section] == ".gnu.linkonce.this_module":
            return MODULE, f"+{addend}" if addend else ""
        require(section < 0xff00 and module.names[section] in (*CODE, *DATA, ".bss"),
                f"{module.name} refers to {module.names[section] if section < 0xff00 else section}")
        offset = value + addend
        if module.names[section] in CODE:
            require(not offset % 4, "code address")
            return label(module, section, offset), ""
        return label(module, section), f"{offset:+d}" if offset else ""

    def entries(self, module, section):
        """Every address in this code section that something refers to, and every function."""
        found = {s[4] for s in module.symbols if s[1] == 2 and s[3] == section}
        sources = [module, *(m for m in self.modules if m is not module)]
        for source in sources:
            for host, rows in source.relocations.items():
                if source.names[host] not in (*CODE, *DATA):
                    continue
                for index, _, addend in rows.values():
                    name, _, _, where, value, _ = source.symbols[index]
                    if source is module and where == section:
                        found.add(value + addend)
                    elif where == 0 and self.providers.get(name) is module:
                        row, = (s for s in module.symbols if s[0] == name and s[3] and s[2])
                        if row[3] == section:
                            found.add(row[4] + addend)
        return found

    def code(self, module, section):
        lines, data = self.lines, module.content(section)
        rows = module.relocations.get(section, {})
        spans = sorted((s[4], s[4] + s[5]) for s in module.symbols if s[1] == 2 and s[3] == section and s[5])
        inside = bytearray(len(data) // 4)
        for lo, hi in spans:
            inside[lo // 4:hi // 4] = b"\1" * (hi // 4 - lo // 4)
        entries = self.entries(module, section)
        names = {s[4]: s[0] for s in module.symbols if s[1] == 2 and s[3] == section}
        lines += ['.section .text,"ax"', ".p2align 4"]
        for at in range(0, len(data), 4):
            word, = struct.unpack_from("<I", data, at)
            if at in entries:
                lines.append(label(module, section, at) + ":" + (f" // {names[at]}" if at in names else ""))
            row = rows.get(at)
            if row:
                target, kind = self.target(module, row), row[1]
                if kind == PAGE:
                    require(word & 0x9FFFFFE0 == 0x90000000, "ADRP")
                    lines.append(f"adrp x{word & 31}, {target[0]}{target[1]}")
                elif kind == ADD:
                    require(word & 0xFFFFFC00 == 0x91000000, "ADD")
                    first, second = word & 31, word >> 5 & 31
                    require(first != 31 and second != 31, "ADD with SP")
                    lines.append(f"add x{first}, x{second}, :lo12:{target[0]}{target[1]}")
                elif kind == CALL:
                    require(word == 0x94000000 and not target[1], "BL")
                    lines.append(f"bl {target[0]}")
                elif kind in LOADS:
                    scale, name, size = load_name(word)
                    require(scale == LOADS[kind], "load size")
                    first, second = word & 31, word >> 5 & 31
                    value = "zr" if first == 31 and size in "wx" else str(first)
                    base = "sp" if second == 31 else f"x{second}"
                    lines.append(f"{name} {size}{value}, [{base}, :lo12:{target[0]}{target[1]}]")
                else:
                    require(False, f"{module.name} code relocation {kind}")
            elif inside[at // 4] and word & 0xFFFFFFE0 == SP_EL0:
                lines.append(f"adrp x{word & 31}, {TASK}")
                self.patched["task"] += 1
            elif inside[at // 4] and word & 0xFFF00000 == 0xD5100000:
                lines.append("brk #0x4d00")
                self.patched["system register"] += 1
            else:
                lines.append(f".long {word:#010x}")
        require(not rows or max(rows) < len(data), "relocation outside of the code")

    def data(self, module, section):
        lines, data = self.lines, module.content(section)
        rows = module.relocations.get(section, {})
        align = max(module.sections[section][8], 8)
        lines += [".data", f".p2align {align.bit_length() - 1}", label(module, section) + ":"]
        at = 0
        for where in [*sorted(rows), len(data)]:
            require(at <= where, "overlapping data relocations")
            while at < where:
                chunk = data[at:min(where, at + 32)]
                lines.append(".byte " + ",".join(map(str, chunk)) if any(chunk) else f".space {len(chunk)}")
                at += len(chunk)
            if where < len(data):
                require(rows[where][1] == POINTER, f"{module.name} data relocation {rows[where][1]}")
                target = self.target(module, rows[where])
                lines.append(f".quad {target[0]}{target[1]}")
                at += 8
        # Keep an address of the end inside of this section.
        lines.append(".space 8")

    def run(self):
        lines = self.lines
        for module in self.modules:
            for name in (*CODE, *DATA):
                i = module.index(name)
                if i is not None and module.sections[i][5]:
                    (self.code if name in CODE else self.data)(module, i)
            i = module.index(".bss")
            if i is not None and module.sections[i][5]:
                align, size = max(module.sections[i][8], 8).bit_length() - 1, module.sections[i][5]
                lines += [".bss", f".p2align {align}", label(module, i) + ":", f".space {size + 8}"]
        lines += [".data", ".p2align 3", ".globl lx_modules", "lx_modules:"]
        for module in self.modules:
            for s in module.symbols:
                if s[0] == "init_module" and s[3]:
                    lines.append(f".quad {label(module, s[3], s[4])}")
        lines.append(".quad 0")
        return "\n".join(lines) + "\n"


def ordered(modules):
    """Put the dependencies inside this set first."""
    known, out, busy = {m.name: m for m in modules}, [], set()

    def visit(module):
        if module in out:
            return
        require(module.name not in busy, "circular module dependency")
        busy.add(module.name)
        for name in sorted({d for field in module.info("depends") for d in field.split(",")} & known.keys()):
            visit(known[name])
        out.append(module)

    for module in modules:
        visit(module)
    return out


def convert(folder, modules=MODULES):
    loaded = ordered([Module(Path(folder) / f"{name}.ko") for name in modules])
    version = {m.info("vermagic")[0].split()[0] for m in loaded}
    require(len(version) == 1, "modules of different kernels")
    linker = Linker(loaded)
    text = linker.run()
    report = {"kernel": version.pop(), "patched": dict(linker.patched),
              "modules": {m.name: sha256(m.raw).hexdigest() for m in loaded},
              "code_bytes": sum(m.sections[i][5] for m in loaded for i, n in enumerate(m.names) if n in CODE),
              "imports": sorted(linker.kernel)}
    return text, report


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("modules", type=Path, help="directory with the .ko files")
    parser.add_argument("output", type=Path, help="assembly file")
    args = parser.parse_args()
    text, report = convert(args.modules)
    args.output.write_text(text, encoding="utf8", newline="\n")
    args.output.with_suffix(".json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf8", newline="\n")
    print(f"{len(report['modules'])} modules, {report['code_bytes']} bytes of code, {len(report['imports'])} imports, "
          f"patched {report['patched']}")


if __name__ == "__main__":
    main()
