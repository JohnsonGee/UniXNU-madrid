#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Start a prelinked kernel in QEMU and decide whether it got to MdrPeripherals (K5), mounted its root (S4.1) or started
launchd (S4).

usage: kernel_boot.py KERNEL --report FILE [--firmware FILE] [--seconds N] [--settle N] [--args LINE]
                      [--disk FILE --root UUID [--roots FILE --data FILE] [--trust-cache FILE]]

FILE is what tools/prelink_check.py printed about KERNEL. The kernel gets the virtual board of docs/virtual-board.md.
The tool prints the log of the serial port without identifiers and then its verdict. It copies the kernel only to a
temporary folder. Needs qemu-system-aarch64, mtools and dtc.

With --disk and --root the kernel has to mount that volume, too. docs/system-volume.md says how to make the disk. XNU
then refuses a volume that is not authenticated, so this panic is the expected end. With --roots and --data both volumes
of iOS have to be authenticated, and launchd has to go through its boot tasks with a volume for data from
tools/data_volume.py, which the machine writes to (S5). Then it has to start the first services and go on. No panic is
expected there.

Exit status: 0 passed, 1 the boot failed, 2 wrong arguments, 3 nothing was started, 4 the time was over.
"""
import argparse
from dataclasses import asdict
from hashlib import sha256
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
from uuid import UUID

import boot_layout
from board import windows
from boot_log import LARGEST, boots, clean, cut, redact
from data_volume import identity
from memory_map import Region, disjoint
from qemu import CRASH, FIRMWARE, MEMORY_MIB, Machine, Stopped, complete, volume
from tree import BOARD_DTS, ROOT, board_tree, require
from unixnu.devicetree import node
from unixnu.util import Error

PASSED, FAILED, _, NOT_STARTED, LATE = range(5)
VIRT = ROOT / "tests/virtual_board/virt.dts"
GIC, MIB = 3, 1 << 20
MEMORY = 0x40000000, MEMORY_MIB * MIB
# What XNU gets. DarwinBoot takes the lowest free place, which is behind the volume that QEMU puts at INITRD.
WINDOW, INITRD = 512 * MIB, 0x48000000
# The log in memory, where the phone has it
LOG = 0x82e60000, MIB
# DarwinBoot keeps the last 32 MiB of the window free and starts the kernel in a block of this size.
BLOCK = 32 * MIB
# Room for the device tree behind the kernel and boot_args. The rest is for the kernel: prelink_check.py --max-span.
TREE = 64 << 10
MAX_SPAN = WINDOW - BLOCK - boot_layout.PAGE - TREE
# A DEVELOPMENT kernel panics when interrupts are off for 625 us or preemption for 6.25 ms of real time. QEMU translates
# the code and shares the processor with other programs, so the board gets all limits of this kind a hundredfold.
# They stay in force, and a kernel that hangs still panics.
ARGUMENTS = "-v serial=3 debug=0x14e ml-timeout-global-scale=100"
# ArmCpu lets one processor interrupt another with the interrupts from 1004 on. The GIC of QEMU ends at 287, so the
# others would go on while one of them records all stacks, which ends in a panic. This selects SGI 0 instead.
SIGNALS = "armcpu-spi-ipi=0"
# How long to go on after the line of the driver. AMFI panics after 30 seconds if it misses something. This board has no
# disk, for which a kernel of iOS waits 60 seconds and then panics as well.
SETTLE = 45
# These panic without a property in /chosen. The system profile has the first two, board.toml has the last.
NEEDED = {"com.apple.driver.AppleMobileFileIntegrity": "amfi-only-platform-code",
          "com.apple.security.AppleImage4": "crypto-hash-method",
          "com.apple.kernel": "kernel-ctrr-to-be-enabled"}
DRIVER = "MdrPeripherals: no touch controller is confirmed"
DAMAGE = re.compile(r"\w+ corruption detected .*|\S+ does not match its tree.*")
PLACED = re.compile(r"DARWINBOOT: ARM64 va=0x([0-9A-Fa-f]+) pa=0x([0-9A-Fa-f]+) .*owned=0x([0-9A-Fa-f]+)")
# What has to come one after the other until the root is mounted, each with the reason if it is missing. Later lines
# have to agree with the names of earlier ones. XNU mounts a root read-only, and the disk refuses writes.
MOUNTED = (
    ("no disk was published", r"MdrVirtualStorage: published \S+, .* read-only$"),
    ("no volume was selected", r"Got boot device = IOService:/.*/MdrBlockDevice/.*/AppleAPFSContainer/"),
    ("the volume got no device", r"BSD root: (?P<disk>disk\d+s\d+), major (?P<major>\d+), minor (?P<minor>\d+)\b"),
    ("the volume was not mounted", r"handle_mount:\d+: %(disk)s vol-uuid: %(root)s "),
    ("the mount did not finish", r" %(disk)s mount-complete volume "))
# And then until launchd is through its boot tasks. It is on the root, its libraries are on SystemOS. Before XNU loads
# it, it makes sure that these two are mounted read-only and the volume for data is not.
STARTED = (
    ("the volume was not authenticated", r"MdrBlockDevice: the volume on device %(major)s,%(minor)s is authenticated$"),
    ("SystemOS was not mounted", r"handle_mount:\d+: (?!%(disk)s )(?P<system>disk\d+s\d+) vol-uuid: (?!%(data)s )"),
    ("the mount of SystemOS did not finish", r" %(system)s mount-complete volume "),
    ("SystemOS was not authenticated",
     r"MdrBlockDevice: the volume on device (?!%(major)s,%(minor)s )\d+,\d+ is authenticated$"),
    ("the volume for data was not mounted",
     r"handle_mount:\d+: (?!%(disk)s |%(system)s )(?P<writable>disk\d+s\d+) vol-uuid: %(data)s "),
    ("the mount of the volume for data did not finish", r" %(writable)s mount-complete volume "),
    ("XNU did not load launchd", r"load_init_program: attempting to load /sbin/launchd$"),
    ("launchd wrote nothing", r"com\.apple\.xpc\.launchd\|.*: Darwin Bootstrapper Version \d"),
    ("launchd did not get to its last boot task",
     r"com\.apple\.xpc\.launchd\|.* \(init-exclavekit\) .*: Doing boot task$"),
    ("launchd did not finish the early boot", r"com\.apple\.xpc\.launchd\|.*: Early boot complete\."),
    # Every service begins as xpcproxy. XNU tells once per process that it has its own part of the shared libraries.
    ("launchd started no service", r"xpcproxy\[\d+\] triggered unnest of range "))
# The panic that has to follow if nothing is authenticated
UNSEALED = re.compile(r"rootvp not authenticated after mounting")
# How UniXNU names the volume that becomes the root, as IOFindBSDRoot of XNU reads it
MATCHING = ("<dict><key>IOProviderClass</key><string>IOMedia</string><key>IOPropertyMatch</key><dict><key>UUID</key>"
            "<string>{}</string></dict></dict>\0")
CONFIG = """version = 1
[boot]
timeout = 1
default = "xnu"
[kits]
autoload = false
[[entry]]
id = "xnu"
title = "XNU"
type = "xnu"
path = "Payloads/kernel.macho"
args = "{args}"
"""


def generate(source, memory, window=WINDOW):
    """The kernel.macho.adt that UniXNU makes. DarwinBoot chooses the address of the window."""
    saved, boot_layout.BOARD_DTS = boot_layout.BOARD_DTS, source
    try:
        return boot_layout.generate_adt(Region("QEMU", "memory", *memory), Region("QEMU", "XNU", 0, window),
                                        {"environment": "main", "sidecars": {}})
    finally:
        boot_layout.BOARD_DTS = saved


def processors(text, count):
    """The text of a device tree with so many processors like the first one"""
    first = re.search(r"^ *cpu@0 \{.*?\};\n", text, re.M | re.S)
    require(first, "the device tree has no cpu@0")
    more = (first[0].replace("cpu@0", f"cpu@{number}").replace("reg = <0>", f"reg = <{number}>")
            for number in range(1, count))
    return text[:first.end()] + "".join(more) + text[first.end():]


def encode(nodes, path="/"):
    """The opposite of boot_layout.read_adt."""
    above = path.rstrip("/")
    return node(path.rpartition("/")[2] or "device-tree",
                [(key, value) for key, value in nodes[path].items() if key != "name"],
                [encode(nodes, below) for below in nodes if below != "/" and below.rpartition("/")[0] == above])


def adt(source=VIRT, window=WINDOW, volume=None, trees={}, trust=False, cpus=1):
    """The kernel.macho.adt of the virtual board, with what UniXNU does not write.

    XNU finds a node only by AAPL,phandle. Without it an interrupt has no controller, which ends in a null pointer
    in IODTGetICellCounts. The log goes to the serial port that /defaults/serial-device names. And AMFI waits for
    ApplePMGRNub, which only hardware of Apple has. It panics after about 30 seconds unless this is a virtual machine.
    """
    memory = MEMORY[0], machine_memory(window) * MIB
    with tempfile.TemporaryDirectory(prefix="k5.") as folder:
        board = Path(folder) / source.name
        board.write_text(processors(source.read_text("utf8"), cpus), "utf8")
        nodes = boot_layout.read_adt(generate(board, memory, window))
    for properties in nodes.values():
        if "phandle" in properties:
            properties["AAPL,phandle"] = properties["phandle"]
    nodes["/defaults"]["serial-device"] = nodes["/arm-io/uart0"]["phandle"]
    nodes["/defaults"]["vmm-present"] = (1).to_bytes(4, "little")
    nodes = boot_layout.with_log(nodes, *LOG)
    if volume:
        nodes["/chosen"]["root-matching"] = MATCHING.format(str(volume).upper()).encode()
    for name, value in trees.items():
        require(name not in nodes["/chosen"] and len(name) < 32, f"{name} cannot be a property of /chosen")
        nodes["/chosen"][name] = value
    if trust:   # DarwinBoot fills in the place
        nodes["/chosen/memory-map"]["TrustCache"] = bytes(16)
    return encode(nodes)


def timebase(tree):
    """The ticks per second of the timer that an Apple device tree names."""
    return int.from_bytes(boot_layout.read_adt(tree)["/cpus/cpu0"]["timebase-frequency"], "little")


def cpu(tree, cpus=1):
    """The CPU of QEMU for this tree. "max" has addresses of 52 bits, and a DEVELOPMENT kernel asserts that there are
    none (vm_sanitize.c). It also panics when preemption is off for 120000 ticks, which are 5 ms at 24 MHz. At the 1 GHz
    that this CPU has by itself they are 0.12 ms, too short for the first line of the log. With several processors the
    speed counts, and most of the time would go into the algorithm that signs pointers, so they get a short one."""
    return f"cortex-a710,cntfrq={timebase(tree)}" + (",pauth-impdef=on" if cpus > 1 else "")


def check_clock(machine, tree):
    """XNU measures time with the value of the tree, so the running CPU must have the same."""
    name = machine.ask("query-cpus-fast")[0]["qom-path"]
    found = machine.ask("qom-get", path=name, property="cntfrq")
    require(found == timebase(tree), f"the CPU has {found} Hz, the device tree {timebase(tree)} Hz")


def check_phone():
    """The published tree of the phone must not get anything of this board."""
    nodes = boot_layout.read_adt(generate(BOARD_DTS, (1 << 32, 1 << 30)))
    require(not {"serial-device", "vmm-present"} & nodes["/defaults"].keys(), "the tree of the phone has our /defaults")
    require([path for path in nodes if path.startswith("/arm-io/")] == ["/arm-io/intc"],
            "the tree of the phone has a device switched on")


def check_report(data, report, tree):
    """Only the image that prelink_check.py passed may start. Returns the size that it has in memory and its address."""
    require(type(report) is dict and report.get("result") == "passed", "the report has no result \"passed\"")
    require(report.get("sha256") == sha256(data).hexdigest(), "the report is about another kernel")
    try:
        span, base = int(report["span"]), int(report["virtual_base"], 16)
        names = {row["id"] for row in report["components"]}
    except (LookupError, TypeError, ValueError):
        raise ValueError("the report lacks span, virtual_base or components") from None
    chosen = boot_layout.read_adt(tree)["/chosen"]
    for name, key in NEEDED.items():
        require(name not in names or key in chosen, f"{name} panics without /chosen/{key}")
    return span, base


def check_kernel(data, report, tree):
    """The same, and it has to fit into the virtual board."""
    span, base = check_report(data, report, tree)
    require(0 < span <= MAX_SPAN, f"the kernel needs {span} bytes, this board has {MAX_SPAN}")
    require(len(tree) <= TREE, "the device tree is too large")
    return base


def private():
    """The windows of MdrPeripherals that are memory in QEMU. XNU must not own them."""
    rows = [Region("a window of MdrPeripherals", "driver", *(int(value, 16) for value in row))
            for row in windows(board_tree())]
    return [row for row in rows if MEMORY[0] <= row.base < sum(MEMORY)]


def reserved():
    """Where no memory of XNU may be"""
    return [Region("the log in memory", "log", *LOG), *private()]


def machine_memory(window):
    """MiB for the machine. A window above the usual size does not fit below reserved(), so it starts behind them."""
    return MEMORY_MIB + (window // MIB if window > WINDOW else 0)


def check_window(base, size, window=WINDOW):
    require(size == window, f"XNU got {size:#x} bytes")
    disjoint([Region("the memory of XNU", "window", base, size), *reserved()])


def mebibytes(size):
    """The size of a FAT volume for so many bytes."""
    return (size + size // 64) // MIB + 8


def latest(size, base):
    """Where the window starts at the latest: behind the volume and the device tree that QEMU puts there."""
    end = INITRD + size + 4 * MIB
    return (end + BLOCK - 1) // BLOCK * BLOCK + base % BLOCK


def absent(lines, steps, **known):
    """The reason of the first step that is missing, or None."""
    rest = iter(lines)
    for reason, pattern in steps:
        found = next(filter(None, (re.search(pattern % known, line, re.I) for line in rest)), None)
        if not found:
            return reason
        known |= found.groupdict()
    return None


def judge(lines, base, root=None, data=None, window=WINDOW):
    """The exit status and its reason. Before the time is over, LATE means that nothing is decided yet.

    root is the UUID of the volume that has to become the root. data is the one of the volume for data. With both,
    launchd has to start its services, and no panic is expected."""
    found = boots(lines)
    if not found:
        return LATE, "the firmware wrote nothing"
    boot = found[0]
    driver = boot.kernel and any(DRIVER in line for line in lines)
    missing = absent(lines, MOUNTED + (STARTED if data else ()), root=root, data=data) if root else None
    if root and (damage := next(filter(None, map(DAMAGE.search, lines)), None)):
        # APFS can go on with an older state of the volume.
        return FAILED, damage[0]
    if boot.failure and not (root and not data and driver and not missing and UNSEALED.search(boot.failure)):
        return FAILED, f"{boot.failure} (after the stage {boot.stage}{missing and ', ' + missing or ''})"
    if len(found) > 1:
        return FAILED, f"it started again after the stage {boot.stage}"
    if not boot.kernel and (crash := next(filter(None, map(CRASH.search, lines)), None)):
        return FAILED, f"{crash[0]} (after the stage {boot.stage})"
    if place := next(filter(None, map(PLACED.search, lines)), None):
        va, pa, size = (int(value, 16) for value in place.groups())
        try:
            require(va == base, f"DarwinBoot loaded a kernel for {va:#x}")
            check_window(pa, size, window)
        except ValueError as error:
            return FAILED, str(error)
    if driver and missing:
        return LATE, missing
    if driver and data:
        return PASSED, "launchd went through its boot tasks with a volume for data and started services"
    if driver and root:
        return PASSED, "XNU mounted the volume" + (", and refused it because it is not authenticated"
                                                   if boot.failure else "")
    if driver:
        return PASSED, "XNU started MdrPeripherals, which found no confirmed touch controller and stopped"
    names = {"kernel": "XNU started, but MdrPeripherals wrote nothing",
             "board": "a driver of this port wrote something else than expected",
             "handoff": "DarwinBoot started the kernel, but XNU wrote nothing"}
    return LATE, names.get(boot.stage, "the kernel was not started") + f" (stage {boot.stage})"


def rest(machine, quiet=3, longest=30):
    """The log once nothing was added for a while. A panic is long, and its first line comes first."""
    end = time.monotonic() + longest
    size, since = -1, 0
    while (now := time.monotonic()) < end and (machine.serial.stat().st_size != size or now - since < quiet):
        if machine.serial.stat().st_size != size:
            size, since = machine.serial.stat().st_size, now
        time.sleep(0.2)
    return clean(machine.serial.read_bytes()[:LARGEST])


def watch(machine, base, seconds, settle, root=None, data=None, until=None, window=WINDOW):
    """Collect the log until the boot failed, the time is over, or nothing went wrong for a while after it passed. A line
    that matches until is enough to pass."""
    start, passed = time.monotonic(), None
    while True:
        ended = machine.process.poll() is not None
        text = machine.serial.read_bytes() if machine.serial.exists() else b""
        if len(text) > LARGEST:
            return clean(text[:LARGEST]), (FAILED, f"the log has more than {LARGEST >> 20} MiB")
        lines = clean(text if ended else complete(text))
        found = next((number for number, line in enumerate(lines) if re.search(until, line)), None) if until else None
        if found is not None:               # what comes after it does not matter
            del lines[found + 1:]
        status, reason = judge(lines, base, root, data, window)
        if found is not None and status == LATE:
            return lines, (PASSED, lines[found])
        now = time.monotonic()
        if ended and status != FAILED:
            machine.reader.join()
            return lines, (FAILED, f"the machine ended, {machine.reason or 'without a reason'}. Before: {reason}")
        if status == FAILED or root and any(map(UNSEALED.search, lines)):
            return rest(machine), (status, reason)
        if status == PASSED:
            passed = passed or now
            if now - passed >= settle:
                return lines, (status, reason)
        elif now - start >= seconds:
            return clean(text), (status, f"{seconds:g} seconds are over: {reason}")
        time.sleep(0.5)


def payload(folder, kernel, tree, args, trust=b"", window=WINDOW):
    """The volume from which the firmware starts this kernel. DarwinBoot looks for the first free place that is large
    enough, so for a large window the volume is filled up until it ends behind reserved()."""
    esp = folder / "payload/EFI/UniXNU"
    (esp / "Payloads").mkdir(parents=True)
    (esp / "unixnu.toml").write_text(CONFIG.format(args=args), "ascii")
    (esp / "Payloads/kernel.macho").write_bytes(kernel)
    (esp / "Payloads/kernel.macho.adt").write_bytes(tree)
    if trust:
        (esp / "Payloads/kernel.macho.trustcache").write_bytes(trust)
    size = mebibytes(len(kernel) + len(tree) + len(trust))
    if window > WINDOW:
        size = max(size, -(-(max(row.base + row.size for row in reserved()) - INITRD) // MIB))
    return volume(folder / "payload", folder / "payload.img", size)


def start(kernel, tree, firmware, base, args, seconds, settle, root=None, data=None, trust=b"", until=None,
          picture=None, window=WINDOW, cpus=1, **drives):
    """Run the kernel and return its log and the verdict. The drives are those of qemu.command."""
    if cpus > 1:
        args += " " + SIGNALS
    with tempfile.TemporaryDirectory(prefix="k5.") as scratch:
        folder = Path(scratch)
        disk = payload(folder, kernel, tree, args, trust, window)
        check_window(latest(disk.stat().st_size, base), window, window)
        with Machine(firmware, initrd=disk, cpu=cpu(tree, cpus), gic=GIC, memory=machine_memory(window),
                     cpus=cpus, **drives) as machine:
            check_clock(machine, tree)
            release = machine.ask("query-version")["qemu"]
            print(f"K5: QEMU {release['major']}.{release['minor']}.{release['micro']}, firmware",
                  sha256(firmware.read_bytes()).hexdigest(), flush=True)
            print(f"K5: kernel {sha256(kernel).hexdigest()}, {len(kernel)} bytes, arguments {args}", flush=True)
            result = watch(machine, base, seconds, settle, root, data, until, window)
            if picture:
                keep(machine, picture)
            return result


def keep(machine, path):
    """Save what is on the screen. The log decides, so a machine that has ended changes nothing."""
    try:
        machine.save(path)
        print(f"K5: the screen is in {path}", flush=True)
    except Stopped as error:
        print(f"K5: no picture of the screen: {error}", flush=True)


def options(description, words=(), test=False):
    """The command line. test is for tools/data_test.py, which adds words and makes the data disk by itself."""
    parser = argparse.ArgumentParser(description=description, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("kernel", type=Path)
    parser.add_argument("--report", type=Path, required=True, help="the output of tools/prelink_check.py")
    parser.add_argument("--firmware", type=Path, default=FIRMWARE, help="the image of tools/firmware.py")
    parser.add_argument("--seconds", type=float, default=600, help="time until the line of the driver")
    parser.add_argument("--settle", type=float, default=SETTLE, help="time without a panic after that line")
    parser.add_argument("--disk", type=Path, help="a disk of tools/system_disk.py, which the machine can only read")
    parser.add_argument("--root", type=UUID, help="the UUID of the volume on it that has to become the root")
    parser.add_argument("--roots", type=Path, help="what tools/system_disk.py --roots wrote, to authenticate the disk")
    parser.add_argument("--trust-cache", type=Path, help="the trust caches for the programs on the disk")
    parser.add_argument("--data", type=Path, help="a disk of tools/data_volume.py. The machine writes to it.")
    parser.add_argument("--picture", type=Path, help="a new PNG file for the screen at the end")
    parser.add_argument("--memory", type=int, default=WINDOW // MIB, help="MiB for XNU, by default "
                                                                          "%(default)s. SpringBoard needs 4096.")
    parser.add_argument("--cpus", type=int, default=1, help="processors, by default %(default)s and at most 8")
    parser.add_argument("--args", default=ARGUMENTS, help="boot arguments, by default %(default)s")
    for name, rest in words:
        parser.add_argument(name, **rest)
    found = parser.parse_args()
    if found.seconds <= 0 or found.settle < 0:
        parser.error("--seconds and --settle need a time")
    if not WINDOW // MIB <= found.memory <= 16384 or found.memory % 32:
        parser.error(f"--memory takes {WINDOW // MIB} to 16384, in steps of 32")
    if not 1 <= found.cpus <= 8:
        parser.error("--cpus takes 1 to 8")
    if (found.disk is None) != (found.root is None):
        parser.error("--disk and --root need each other")
    if found.disk is None and (found.roots or found.trust_cache):
        parser.error("--roots and --trust-cache need --disk")
    if test and (found.data or found.made_up == bool(found.disk) or bool(found.disk) != bool(found.roots)):
        parser.error("the test needs --made-up or --disk, --root and --roots. It makes the disk for --data by itself")
    if not test and (found.roots is None) != (found.data is None):
        parser.error("--roots and --data need each other, launchd needs both")
    if not re.fullmatch(r"[ !#-\[\]-~]{1,1000}", found.args) or "serial=3" not in found.args.split():
        parser.error("--args takes up to 1000 plain characters and needs serial=3, or there is no log")
    return found


def inputs(found):
    """Read and check the files. Returns what start() needs of them."""
    for name in ("qemu-system-aarch64", "mformat", "mcopy", "dtc"):
        require(shutil.which(name), f"{name} is not in PATH")
    require(found.firmware.is_file(), f"{found.firmware} is missing, run tools/firmware.py")
    check_phone()
    trees = json.loads(found.roots.read_text("utf8")) if found.roots else {}
    kernel = found.kernel.read_bytes()
    trust = found.trust_cache.read_bytes() if found.trust_cache else b""
    window = found.memory * MIB
    tree = adt(window=window, volume=found.root, trees={name: bytes.fromhex(value) for name, value in trees.items()},
               trust=bool(trust), cpus=found.cpus)
    base = check_kernel(kernel, json.loads(found.report.read_text("utf8")), tree)
    return {"kernel": kernel, "tree": tree, "firmware": found.firmware, "base": base, "root": found.root,
            "trust": trust, "disk": found.disk, "window": window, "cpus": found.cpus}


def main():
    found = options(__doc__)
    try:
        disk = {"data": identity(), "writable": found.data} if found.data else {}
        lines, verdict = start(**inputs(found), args=found.args, seconds=found.seconds, settle=found.settle,
                               picture=found.picture, **disk)
    except (OSError, ValueError, Error, Stopped, subprocess.CalledProcessError) as error:
        print(f"K5: not started: {error}\n{getattr(error, 'stderr', None) or ''}".strip())
        return NOT_STARTED
    status, reason = verdict
    lines = redact(lines)
    # The mark keeps a line of the kernel from being a command for the runner of a workflow.
    print("\n".join(f"| {cut(line)}" for line in lines))
    print(json.dumps([asdict(boot) for boot in boots(lines)], indent=2))
    print(f"K5: {'passed' if status == PASSED else 'failed'}: {cut(redact([reason])[0])}")
    return status


if __name__ == "__main__":
    sys.exit(main())
