# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Link the kernel's own MdrDigitizer to the IOHIDDevice class of the stock IOHIDFamily.

The kernel is linked before the fileset, so IOHIDBindings.S holds the address of every method in this
release, as NativeIOA2Audio does for IOAudio2Family. The names get a prefix, so that they are not taken for
the methods themselves. check() compares the thunks of a linked kernel with the class in the fileset.
"""
import hashlib
import json
from pathlib import Path
import re
from struct import unpack
import sys

from tree import ROOT, UNIXNU, require

PATH = ROOT / "package/iokit/abi/ios27-24A446-v57ap/IOHIDBindings.S"
CONSTRUCTOR = "__GLOBAL__sub_I_MdrDigitizer.cpp"
METACLASS = "__ZN11IOHIDDevice10gMetaClassE"   # data, which the kernel looks up by its name
PREFIX = "_MdrLate"
NAME = r"__ZNK?11IOHIDDevice\w+"
METHOD = re.compile(r"(?<!\w)" + NAME)
ROW = re.compile(rf"HID_THUNK {PREFIX}({NAME}), (0xf{{7}}[0-9a-f]{{9}})")
HEADER = """\
// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Jump thunks into the stock com.apple.iokit.IOHIDFamily of iOS 27.0.1 (24A446, V57AP).
// Each target is vm_kernel_slide plus the unslid address. tools/hid_bindings.py compares
// them with the class in the fileset.
.macro HID_THUNK name, address
.p2align 2
.globl \\name
\\name:
    bti c
    adrp x16, _vm_kernel_slide@PAGE
    ldr x16, [x16, _vm_kernel_slide@PAGEOFF]
    movz x17, #((\\address) & 0xffff)
    movk x17, #((\\address >> 16) & 0xffff), lsl #16
    movk x17, #((\\address >> 32) & 0xffff), lsl #32
    movk x17, #((\\address >> 48) & 0xffff), lsl #48
    add x16, x16, x17
    br x16
.endm

.text
"""


def render(bindings):
    """Write the table for the addresses in the fileset."""
    methods = {name: address for name, address in bindings.items() if name != METACLASS}
    text = HEADER + "".join(f"HID_THUNK {PREFIX}{name}, {address:#x}\n" for name, address in sorted(methods.items()))
    require(len(methods) == len(bindings) - 1 and read(text) == methods, "HID binding names or addresses")
    return text


def read(text=None):
    text = PATH.read_text("utf8") if text is None else text
    require(text.startswith(HEADER), "HID thunk code")
    rows = text[len(HEADER):].splitlines()
    found = [ROW.fullmatch(row) for row in rows]
    require(rows and all(found) and rows == sorted(set(rows)), "HID binding table")
    table = {match[1]: int(match[2], 16) for match in found}
    require(len(table) == len(rows) and METACLASS not in table and not any(a & 3 for a in table.values()),
            "HID binding table")
    return table


def redirect(text, table):
    """Send the calls of the compiled digitizer to the thunks. The pointers in its class table keep the
    diversifiers of the original names."""
    used = set(METHOD.findall(text))
    require(used == set(table), f"HID methods without a thunk {sorted(used ^ set(table))}")
    return METHOD.sub(PREFIX + r"\g<0>", text)


# CPU_SUBTYPE_ARM64E with a version of the signed pointers, which is version 0 of the kernel. V57AP has it too, and
# DarwinBoot takes only a fileset in which both have the same.
KERNEL_ABI = 0xc0000002


def native_kernel(work):
    """Read exactly the unprelinked arm64e executable staged by UniXNU for K2."""
    path = work / "kernel/kernel.macho"
    stage = json.loads(path.with_suffix(".json").read_text("utf8"))
    data = path.read_bytes()
    require(len(data) >= 32, "truncated native kernel header")
    magic, cpu, subtype, kind = unpack("<4I", data[:16])
    require((magic, cpu, subtype, kind) == (0xfeedfacf, 0x100000c, KERNEL_ABI, 2),
            f"expected arm64e MH_EXECUTE with the ABI of the kernel, not {cpu:#x}, {subtype:#x}, type {kind}")
    digest = hashlib.sha256(data).hexdigest()
    require(isinstance(stage, dict) and stage.get("mode") == "native-only" and stage.get("format") == "MH_EXECUTE"
            and stage.get("prelink_skipped") is True and stage.get("kernelcache_kexts_added") is False
            and stage.get("candidate_bytes") == len(data)
            and digest == stage.get("candidate_sha256") == stage.get("native_sha256"), "unexpected native kernel")
    return data


def load_image(data):
    """Read a Mach-O file using the same reader as the pinned prelinker."""
    sys.path.insert(0, str(UNIXNU / "kits/XnuPrelink"))
    try:
        from kc_image import Image
    finally:
        sys.path.pop(0)
    return Image(data)


def linked_symbols(image, prefix=PREFIX):
    """Only the Madrid thunks and the kernel slide have to be unique."""
    symbols = {}
    for address, names in image.symbols().items():
        for name in names:
            if name.startswith(prefix) or name == "_vm_kernel_slide":
                require(symbols.setdefault(name, address) == address, f"ambiguous kernel symbol {name}")
    require("_vm_kernel_slide" in symbols, "no kernel slide symbol")
    return symbols


def check_methods(image, symbols, methods, prefix=PREFIX):
    """Check the linked instructions and relocations against a method table."""
    installed = {name.removeprefix(prefix): address for name, address in symbols.items() if name.startswith(prefix)}
    require(installed and installed.keys() == methods.keys() and METACLASS not in installed, "HID thunks in the kernel")
    for name, start in installed.items():
        raw = image.read(start, 36)
        require(len(raw) == 36 and not start % 4, "invalid HID thunk extent " + name)
        code = unpack("<9I", raw)
        page = ((code[1] >> 5 & 0x7ffff) << 2) | (code[1] >> 29 & 3)
        page -= (page & 0x100000) << 1
        slide = (start + 4 & ~4095) + page * 4096 + (code[2] >> 10 & 4095) * 8
        target = sum((word >> 5 & 0xffff) << 16 * i for i, word in enumerate(code[3:7]))
        moves = tuple(word & ~(0xffff << 5) for word in code[3:7])
        require(code[0] == 0xd503245f and code[1] & 0x9f00001f == 0x90000010 and code[2] & 0xffc003ff == 0xf9400210
                and moves == (0xd2800011, 0xf2a00011, 0xf2c00011, 0xf2e00011) and code[7:] == (0x8b110210, 0xd61f0200)
                and slide == symbols.get("_vm_kernel_slide") and target == methods[name], "HID thunk " + name)
    return len(installed)


def check(image, symbols, bindings):
    """Compare the linked kernel with independently supplied IOHIDFamily definitions."""
    require(METACLASS in bindings, "missing IOHIDDevice metaclass")
    return check_methods(image, symbols, {name: value for name, value in bindings.items() if name != METACLASS})


def late_class(text, tree, constructor):
    """Assembly of a class that is registered once its extension is loaded."""
    sys.path.insert(0, str(Path(tree) / "drivers/NativeIOA2Audio/scripts"))
    from patch_ioa2_asm import patch_assembly
    return patch_assembly(text, constructor, {})[0]


def late_object(text, tree):
    """The same for the digitizer, which also calls the methods of its superclass there."""
    return redirect(late_class(text, tree, CONSTRUCTOR), read())
