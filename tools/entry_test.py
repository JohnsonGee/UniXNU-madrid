#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Start UniXNU from a kernel of Android in QEMU, without a partition that starts it.

usage: entry_test.py KERNEL [--firmware MADRID_PHONE.fd] [--only NAME]...

KERNEL is a folder with Image and vmlinux.symvers of a kernel that Google built, and with its source in src, prepared as
docs/install.md describes. The program builds package/install/module for that kernel. The machine is the one of
tests/phone_board.py, so memory, its holes and the place of the image are like on the phone. Needs qemu-system-aarch64,
dtc, make and clang, lld and LLVM 19.

Every start of the machine goes one way from a running Android to the restart:

start      Bad images are refused. A good one is loaded, a part of it where the kernel itself is, and started. It has to
           find the state that a boot program leaves, and every byte of it has to be right.
level2     the same when the machine starts in EL2, where the kernel leaves its hypervisor code
protected  the same with the protected KVM of Android, which stays in EL2
firmware   the firmware of the phone is started and starts a small kernel, as after the boot program (--firmware)
short      one byte is missing.        \\
emptied    it was loaded and then given up.
nothing    nothing was loaded.          } All of these have to end in an ordinary restart.
other      the restart has another command.
plain      the restart has no command.
crash      the kernel crashes.          /
awake      a processor cannot be turned off, so UniXNU is not started.

Exit status: 0 everything passed, 1 something did not, 2 wrong call.
"""
import argparse
import os
from pathlib import Path
import random
import shutil
import struct
import subprocess
import sys
import tempfile

from build import PACKAGE
from qemu import Stopped
from tree import ROOT

sys.path.append(str(ROOT / "tests"))
import phone_board as phone
import phone_image

MIB, PAGE = 1 << 20, 4096
KERNEL, INITRD = 0xa0000000, 0x108000000                # where Android is, in the made-up memory of the machine
STACK = 0xa8000000
RECORD, RECORD_BYTES = 0xe0000000, 13 * MIB             # MDR_RECORD_BYTES
TREE_BYTES = 2 * MIB
MODULE = "unixnu.ko"
RESTARTS = ("short", "emptied", "nothing", "other", "plain", "crash")
NO_SYMBOL = ("vfs_", "filp_", "kernel_write", "submit_bio", "blk", "bdev", "scsi_", "ufshcd", "ioremap")


class Failed(Exception):
    pass


def run(*command, **options):
    done = subprocess.run([str(word) for word in command], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                          **options)
    if done.returncode:
        raise Failed(f"{' '.join(str(word) for word in command)}\n{done.stdout[-3000:]}")
    return done.stdout


def build(kernel, folder):
    """The module, the program of the machine and the small image. Returns the bytes of each."""
    source = folder / "package/install"
    shutil.copytree(PACKAGE / "install/module", source / "module")
    shutil.copy(PACKAGE / "install/Entry.h", source)
    shutil.copy(kernel / "vmlinux.symvers", kernel / "src/Module.symvers")
    make = "make", "-C", kernel / "src", "LLVM=1", "ARCH=arm64"
    run(*make, f"M={source / 'module'}", "modules")
    module = source / "module" / MODULE
    # It has no way to a file or to a disk.
    for line in run("llvm-nm", "-u", module).split():
        if line.startswith(NO_SYMBOL):
            raise Failed(f"the module uses {line}")
    run("llvm-strip", "--strip-debug", module)
    run(*make, "headers")
    flags = "clang", "-O2", "-Wall", "-Wextra", "-Werror", "-ffreestanding", "-fno-stack-protector", "-fuse-ld=lld"
    run(*flags, "--target=aarch64-linux-gnu", "-static", "-nostdlib", "-include",
        kernel / "src/tools/include/nolibc/nolibc.h", "-isystem", kernel / "src/usr/include",
        ROOT / "tests/entry_guest.c", "-o", folder / "init")
    return module.read_bytes(), (folder / "init").read_bytes()


def payload(folder, call):
    """An image that says how it was started. call is the instruction for the firmware of the machine."""
    out, script = folder / f"payload-{call}", folder / "payload.ld"
    script.write_text(f"SECTIONS {{ . = {phone.LOAD:#x}; .text : {{ *(.start) *(.text*) *(.rodata*) *(.data*) }} }}", "utf8")
    run("clang", "--target=aarch64-none-elf", "-O2", "-Wall", "-Wextra", "-Werror", "-ffreestanding", "-nostdlib",
        "-mgeneral-regs-only", "-mstrict-align", "-fno-stack-protector", "-fuse-ld=lld", "-static",
        f"-Wl,-T,{script},-e,_start,--oformat=binary", f'-DSTACK="{STACK:#x}"', f"-DSTACK_AT={STACK:#x}ull",
        f'-DPSCI="{call}"', ROOT / "tests/entry_payload.c", "-o", out)
    return out.read_bytes()


def stream(start, segments, tree=0, record=0):
    """What is written into the device (install/Entry.h)"""
    rows = [(place, len(data)) for place, data in segments]
    return phone_image.entry_header(start, rows, tree, record) + b"".join(data for _, data in segments)


def refused():
    """Streams that may not be taken, with the error that each has to give"""
    page, at = bytes(PAGE), phone.LOAD
    good = stream(at, [(at, page)])
    return {
        "magic": (22, good.replace(b"MDRENTR1", b"MDRENTR2")),
        "rest": (22, good[:36] + b"\1" + good[37:]),
        "none": (22, stream(at, [])),
        "many": (22, good[:32] + struct.pack("<I", 17) + good[36:]),
        "place": (22, stream(at, [(at + 1, page)])),
        "bytes": (22, stream(at, [(at, page[:-1])])),
        "twice": (22, stream(at, [(at, page * 4), (at + 3 * PAGE, page)])),
        "start": (22, stream(at + PAGE, [(at, page)])),
        "odd": (22, stream(at + 2, [(at, page)])),
        "tree": (22, stream(at, [(at, page)], tree=at + PAGE)),
        "large": (22, phone_image.entry_header(at, [(at, 513 * MIB)])),
        "hole": (14, stream(at, [(0x80000000, page)])),              # memory of the hypervisor
        "device": (14, stream(0x9000000, [(0x9000000, page)])),      # the serial port
        "long": (27, good + b"1")}


def archive(files):
    """A first file system in the newc form, with the nodes that only root could make here. A value of a number is the
    device, and None a folder."""
    out = b""
    for number, (name, data) in enumerate([*files.items(), ("TRAILER!!!", b"")], 1):
        mode = 0o40755 if data is None else 0o20600 if isinstance(data, tuple) else 0o100755
        major, minor = data if isinstance(data, tuple) else (0, 0)
        data = data if isinstance(data, bytes) else b""
        fields = number, mode, 0, 0, 1, 0, len(data), 0, 0, major, minor, len(name) + 1, 0
        out += b"070701" + b"".join(b"%08X" % field for field in fields) + name.encode() + b"\0"
        out = out.ljust(-(-len(out) // 4) * 4, b"\0") + data
        out = out.ljust(-(-len(out) // 4) * 4, b"\0")
    return out


class Android(phone.Phone):
    """The machine of the phone, with a kernel of Android where the boot program would put it"""

    def __init__(self, image, files, part, level=1, words="", awake=False):
        initrd = archive({"dev": None, "dev/console": (5, 1), "proc": None, "sys": None, "load": None, **files})
        call = "hvc" if level == 1 else "smc"
        cores = "".join(f'cpu@{n} {{ device_type = "cpu"; compatible = "arm,armv8"; reg = <0 {n}>; '
                        'enable-method = "psci"; };' for n in range(4))
        text = phone.source(extra=f"""
            cpus {{ #address-cells = <2>; #size-cells = <0>; {cores} }};
            clock: clock {{ compatible = "fixed-clock"; #clock-cells = <0>; clock-frequency = <24000000>; }};
            serial@9000000 {{ compatible = "arm,pl011", "arm,primecell"; reg = <0 0x9000000 0 0x1000>;
                interrupts = <0 1 4>; clocks = <&clock>, <&clock>; clock-names = "uartclk", "apb_pclk"; }};""")
        for old, new in (('bootargs = "made.up=1";', f'bootargs = "console=ttyAMA0 earlycon=pl011,0x9000000 panic=1 loglevel=4 '
                          f'part={part} {words}"; linux,initrd-start = <1 {INITRD - (1 << 32):#x}>; '
                          f'linux,initrd-end = <1 {INITRD - (1 << 32) + len(initrd):#x}>;'),
                         ('method = "smc"', f'method = "{call}"'),
                         # In EL1 this machine has nobody who answers smc.
                         ('"qcom,scm"', '"none"'),
                         # The first version of PSCI has no fixed numbers, and this tree does not tell how to turn off.
                         *([('"arm,psci-1.0"', '"arm,psci"; cpu_on = <0xc4000003>')] if awake else [])):
            assert old in text
            text = text.replace(old, new)
        self.text = phone.compile_tree(text)
        # The code that computes signatures of pointers is slow in QEMU.
        super().__init__(image, self.text, cpu="max,pauth-impdef=on", load=KERNEL, level=level, secure=False)
        self.parts.append((initrd, INITRD))
        self.base += ["-smp", "4"]

    ours = True                                         # Android has the serial port, and the firmware only the memory.

    def log(self, whole=True):
        return super(phone.Phone, self).log(whole) if self.ours else super().log(whole)


def expect(log, *lines):
    for line in lines:
        if line not in log:
            raise Failed(f"no line with: {line}\n{log[-4000:]}")


def android(options, parts, load, files={}, **more):
    """The machine, and what it loads: load makes that from the device tree of this machine."""
    module, init, _ = parts

    def machine(tree):
        good = load(tree)
        return good, Android(options.image, {"init": init, MODULE: module, "load/good": good, **files}, "start", **more)

    # The tree says how long the first file system is, and that has the tree in it.
    return machine(machine(bytes(TREE_BYTES))[1].text.ljust(TREE_BYTES, b"\0"))


def check_memory(machine, good):
    """Every byte has to be where the header says."""
    at, count = phone_image.ENTRY.size + phone_image.SEGMENTS * phone_image.SEGMENT.size, good[32]
    for place, size in phone_image.SEGMENT.iter_unpack(good[phone_image.ENTRY.size:][:16 * count]):
        if machine.memory(place, size) != good[at:at + size]:
            raise Failed(f"the memory at {place:#x} is not what was loaded")
        at += size


def start(options, parts, level=1, words=""):
    code, noise = payload(parts[2], "hvc" if level == 1 else "smc"), random.Random(1).randbytes
    bad = refused() if level == 1 else {}
    segments = [(phone.LOAD, code + noise(64 * MIB - len(code))), (RECORD, noise(RECORD_BYTES))]
    if "protected" not in words:                        # There, the kernel has a part that still works.
        segments.append((KERNEL, noise(40 * MIB)))
    good, machine = android(options, parts, lambda tree: stream(phone.LOAD, [*segments, (phone.TREE, tree)], phone.TREE,
                                                                RECORD), {f"load/no-{name}": data for name, (_, data) in bad.items()},
                            level=level, words=words)
    with machine:
        machine.wait("payload: done|Restarting system$", seconds=options.timeout)
        log = machine.log()
        expect(log, "guest: gave 0", "guest: second program 16", *(
            f"guest: no-{name} {error}" for name, (error, _) in bad.items()), "unixnu: starting",
            "payload: el 1 ", " daif f processor 0", f"payload: tree {phone.TREE:x} record {RECORD:x} rest 0",
            "payload: turned on 1 answer 0")
        control = int(log.split("payload: el 1 sctlr ")[1].split()[0], 16)
        if control & (1 | 1 << 2 | 1 << 12):
            raise Failed(f"the MMU or a cache is on: {control:#x}")
        check_memory(machine, good)


def start_firmware(options, parts):
    """From Android through the firmware of the phone to the small kernel of tests/handoff"""
    os.environ["MDR_FIRMWARE"] = str(options.firmware)
    from test_phone_firmware import Phone as Test
    Test.setUpClass()
    image = phone_image.entry(Test.taking, Test.report)
    good, machine = android(options, parts, lambda tree: image + tree + Test.record())
    with machine:
        machine.wait("unixnu: starting", seconds=options.timeout)
        machine.ours = False
        machine.wait("B1: (PASS|FAIL|REJECT)", seconds=options.timeout)
        log = machine.log()
        expect(log, f"MADRID: image 0x{phone.LOAD:X}", f"MADRID: record of Android 0x{phone.RECORD:X}, kept for XNU",
               "UNIXNU: boot: entry", "B1: PASS")
        # The firmware leaves what Android handed over where it is.
        place, size = phone_image.SEGMENT.unpack_from(good, phone_image.ENTRY.size + 32)
        if machine.memory(place, size) != good[-size:]:
            raise Failed("the record of Android was written over")


def restart(options, parts, part):
    module, init, _ = parts
    good = stream(phone.LOAD, [(phone.LOAD, payload(parts[2], "hvc").ljust(MIB, b"\0"))])
    awake = part == "awake"
    with Android(options.image, {"init": init, MODULE: module, "load/good": good}, part, awake=awake) as machine:
        if awake:
            # This version of PSCI has no restart either, so the machine stays as it is.
            machine.wait("unixnu: not started", seconds=options.timeout)
        elif (reason := machine.end(options.timeout)) != "guest-reset":
            raise Failed(f"the machine ended with {reason}\n{machine.log()[-3000:]}")
        log = machine.log()
        expect(log, "guest: ready 0", *([] if part == "nothing" else ["guest: gave 0"]))
        if "payload:" in log or "unixnu: starting" in log:
            raise Failed(f"UniXNU was started\n{log[-3000:]}")
        if (part == "crash") != ("Kernel panic" in log):
            raise Failed(f"a crash, or none\n{log[-3000:]}")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("kernel", type=Path)
    parser.add_argument("--firmware", type=Path)
    parser.add_argument("--only", action="append")
    parser.add_argument("--timeout", type=int, default=240)
    options = parser.parse_args()
    options.kernel = options.kernel.resolve()
    options.image = (options.kernel / "Image").read_bytes()
    checks = {"start": lambda parts: start(options, parts),
              "level2": lambda parts: start(options, parts, 2, "kvm-arm.mode=nvhe"),
              "protected": lambda parts: start(options, parts, 2, "kvm-arm.mode=protected"),
              **{part: lambda parts, part=part: restart(options, parts, part) for part in (*RESTARTS, "awake")}}
    if options.firmware:
        checks["firmware"] = lambda parts: start_firmware(options, parts)
    bad = 0
    try:
        with tempfile.TemporaryDirectory() as name:
            parts = (*build(options.kernel, Path(name)), Path(name))
            for check, test in checks.items():
                if options.only and check not in options.only:
                    continue
                try:
                    test(parts)
                    print(f"passed: {check}", flush=True)
                except (Failed, Stopped) as error:
                    bad += 1
                    print(f"failed: {check}: {error}", flush=True)
    except (Failed, OSError) as error:
        sys.exit(str(error))
    return bool(bad)


if __name__ == "__main__":
    sys.exit(main())
