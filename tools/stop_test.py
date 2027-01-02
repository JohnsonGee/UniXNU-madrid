#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Stop XNU on purpose and find the place in its log in memory (L0).

usage: stop_test.py KERNEL --report FILE [--firmware FILE] [--only WORD ...] [--jobs N] [--seconds N]

Starts copies of a kernel that kernel_boot.py can start. In each of them another function has an undefined instruction
or an endless loop instead of its first instruction, from the first page tables to the drivers. The log in memory has to
name the last stage and the function. Other cases have a CPU with a clock that XNU refuses, a log that is damaged or
full before the start, and a restart in the middle. The last one compares the log in memory with the serial port.

The phone has no serial port, so the verdicts come from the memory of the machine alone. The last stage and
the failure have to be on the screen as well, in the letters of patches/xnu/ram-log.patch. Once XNU writes more than the
screen can hold, the failure is enough.

Exit status: 0 every stop was found, 1 one was not, 3 nothing was started.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import os
from pathlib import Path
import random
import re
import struct
import subprocess
import sys
import tempfile
import time

import kernel_boot
import prelink_check
from boot_layout import encode_adt, read_adt
from boot_log import ENTRY, KERNEL, MAGIC, NAMES, RING, boots, clean, cut, redact, unroll
from qemu import FIRMWARE, Machine, Stopped
from tree import require
from unixnu.util import Error

BASE, SIZE = kernel_boot.LOG
ROOM = SIZE - RING.size
UDF, LOOP = 0x00000000, 0x14000000          # "udf #0" and "b ."
EARLY = r"MADRID: stopped: exception in the kernel, esr 0x0*2000000, pc {at:#x}, "
PANIC = r"panic(?:\(cpu 0 caller 0x[0-9a-f]+\))?: .*{at:#x}"
FONT = 8, 16                                # the size of a letter of iso_font
WORKS = 20                                  # A loop writes nothing, so a log without new lines for this many seconds


@dataclass
class Case:
    """One start. The failure can contain the address of the function. Without one the kernel only hangs."""
    name: str
    stage: str
    failure: str = ""
    function: str = ""
    code: int = UDF
    clock: int = 0
    args: str = ""
    before: bytes = b""                     # what is in the memory of the log before the first start
    log: bool = True                        # if the device tree has a place for the log. If not, the screen is read.


def ring(text, after=None, size=None, magic=MAGIC):
    size = len(text) if size is None else size
    return RING.pack(magic, size if after is None else after, size) + text


def cases():
    firmware = b"MADRID: image 0x1-0x2\r\nUNIXNU: UniXNU 0 starting\r\n" + b"DARWINBOOT: ARM64 va=0x1\r\n"
    noise = random.Random(18).randbytes(ROOM)
    full = b"".join(b"line %d\n" % i for i in range(200000))[-ROOM:]
    return [
        Case("before the page tables are on", "XNU entry", EARLY, "_ram_log_map"),
        Case("a loop before the page tables are on", "XNU entry", "", "_set_mmu_ttb", LOOP),
        Case("the addresses in the kernel", "XNU mmu", EARLY, "_static_if_init"),
        Case("the data of the first CPU", "XNU fixups", EARLY, "_cpu_data_init"),
        Case("with a thread", "XNU thread", PANIC, "_cpu_bootstrap"),
        Case("a loop with a thread", "XNU thread", "", "_rtclock_early_init", LOOP),
        Case("the page tables of XNU", "XNU cpu", PANIC, "_arm_vm_init"),
        Case("between the page tables", "XNU tables", PANIC, "_pmap_bootstrap"),
        Case("the serial port", "XNU memory", PANIC, "_serial_init"),
        Case("the virtual memory", "kernel", PANIC, "_vm_mem_bootstrap"),
        Case("the first thread", "kernel", PANIC, "_kernel_bootstrap_thread"),
        # XNU has taken the screen by now and shows nothing of its own there.
        Case("the user space", "kernel", PANIC, "_bsd_init"),
        # This failed for real while the virtual board was made, see docs/virtual-board.md. The serial port was silent.
        Case("a clock of 1 GHz", "XNU thread", "panic: .* timeout exceeded", clock=10 ** 9,
             args=kernel_boot.ARGUMENTS.replace("ml-timeout-global-scale=100", "")),
        Case("behind the log of a firmware", "XNU fixups", EARLY, "_cpu_data_init", before=ring(firmware)),
        Case("a log that is full", "XNU fixups", EARLY, "_cpu_data_init", before=ring(full, after=777)),
        Case("a log with a wrong head", "XNU fixups", EARLY, "_cpu_data_init", before=ring(noise, 1 << 31, 1 << 31)),
        Case("no log yet", "XNU fixups", EARLY, "_cpu_data_init", before=noise),
        Case("no place for the log, before the page tables are on", "XNU entry", EARLY, "_ram_log_map", log=False),
        Case("no place for the log, later", "XNU fixups", EARLY, "_cpu_data_init", log=False),
        Case("nothing, then a restart", "board")]


def kernel_image(data):
    """XNU itself, which is one of the images in the file."""
    whole = prelink_check.image_at(data, 0, prelink_check.MH_FILESET)
    return prelink_check.image_at(data, whole.entries["com.apple.kernel"][1], prelink_check.MH_EXECUTE)


def function(image, name):
    """The address of a function of XNU and where its code is in the file."""
    found = {address for address, names in image.symbols().items() if name in names}
    require(len(found) == 1, f"the kernel has {len(found)} functions {name}")
    address, = found
    return address, image.offset(address)


def changed(data, offset, code):
    """The kernel with another first instruction. Each function that is in the list begins with its own code."""
    require(offset % 4 == 0 and len(data) - offset >= 4, "a function is not in the file")
    return data[:offset] + struct.pack("<I", code) + data[offset + 4:]


def memory(machine):
    path = Path(machine.folder.name) / "log"
    machine.ask("pmemsave", val=BASE, size=SIZE, filename=str(path))
    return path.read_bytes()


def read(machine):
    data, whole = unroll(memory(machine))
    return clean(data) if whole and data else []


def letters(picture, font):
    """The lines on the lower half of the screen, in the order in which they were written."""
    width, height, pixels = picture
    scale = 1 if width < 800 else width // 400
    across, down = FONT[0] * scale, FONT[1] * scale
    rows, columns = height // 2 // down - 1, width // across - 2
    known = {font[FONT[1] * code:][:FONT[1]]: chr(code) for code in range(0x7e, 0x1f, -1)}

    def letter(row, column):
        top, left = height - (rows + 1 - row) * down, (column + 1) * across
        # No colour of the text has a green of 0.
        starts = [3 * ((top + y * scale) * width + left) + 1 for y in range(FONT[1])]
        dots = [pixels[start:start + 3 * across:3 * scale] for start in starts]
        return known.get(bytes(sum((dot != 0) << x for x, dot in enumerate(line)) for line in dots), "?")

    found = ["".join(letter(row, column) for column in range(columns)).rstrip() for row in range(rows)]
    # A panic stays when the screen is full. Otherwise an empty line follows the newest one. A long line goes on in the
    # next row.
    first = next((row for row in range(rows) if found[row].startswith("panic(")), None)
    if first is None:
        first = next((row for row in range(rows) if not found[row] and found[row - 1]), 0)
    return "".join(line if len(line) == columns else line + "\n" for line in found[first:] + found[:first]).splitlines()


def look(lines, case, failure):
    """What the log says about the stop must be on the screen."""
    last = (boots(lines) or [None])[-1]
    require(last and (last.stage == case.stage or NAMES.index(case.stage) >= KERNEL) and
            bool(last.failure) == bool(failure) and re.search(failure, last.failure),
            "the screen does not show the stop, but: " + " | ".join(lines[-12:]))


def follow(machine, done, seconds, read=read):
    """Read the log in memory until done() says so. It gets the lines and how long nothing was added."""
    start = since = time.monotonic()
    last = []
    while True:
        require(machine.process.poll() is None, f"the machine ended, {machine.reason or 'without a reason'}")
        lines, now = read(machine), time.monotonic()
        if lines != last:
            last, since = lines, now
        if done(lines, now - since):
            return lines
        require(now - start < seconds, f"{seconds:g} seconds are over")
        time.sleep(0.5)


def expected(case, failure, count=1):
    """What follow() waits for: the kernel stopped where it has to, or came through."""
    def done(lines, quiet):
        found = boots(lines)
        if len(found) != count or found[-1].stage != case.stage:
            return False
        if failure:
            return quiet > 2 and re.search(failure, found[-1].failure)
        return not found[-1].failure and (not case.function or quiet > WORKS)
    return done


def compare(machine, lines):
    """Everything that XNU wrote to the serial port has to be in the log in memory, too."""
    serial = machine.log(whole=False).splitlines()
    begin = next(number for number, line in enumerate(serial) if "Darwin Kernel Version" in line)
    known = set(lines)
    missing = [line for line in serial[begin:] if line not in known]
    require(not missing, f"{len(missing)} of {len(serial) - begin} lines of the serial port are not in the log in "
            f"memory, the first one is: {(missing or [''])[0]}")


def start(case, found, inputs, image):
    """Start one kernel. Returns what was wrong and the log in memory."""
    data, failure = inputs["kernel"], case.failure
    if case.function:
        address, offset = function(image, case.function)
        data, failure = changed(data, offset, case.code), failure and failure.format(at=address)
    tree = inputs["tree"]
    if not case.log:
        nodes = read_adt(tree)
        del nodes["/chosen"]["ram-log"]
        tree = encode_adt(nodes)
    cpu = kernel_boot.cpu(tree)
    if case.clock:
        cpu = re.sub(r"cntfrq=\d+", f"cntfrq={case.clock}", cpu)
    with tempfile.TemporaryDirectory(prefix="l0.") as scratch:
        folder = Path(scratch)
        disk = kernel_boot.payload(folder, data, tree, case.args or found.args)
        machine = Machine(found.firmware, initrd=disk, gic=kernel_boot.GIC, cpu=cpu)
        if case.before:
            (folder / "log").write_bytes(case.before)
            machine.command += ["-device", f"loader,file={folder / 'log'},addr={BASE:#x},force-raw=on"]
        with machine:
            try:
                def screen(machine):
                    return letters(machine.picture(), inputs["font"])

                lines = follow(machine, expected(case, failure), found.seconds, read if case.log else screen)
                if case.function or case.failure:
                    look(screen(machine), case, failure)
                require(case.log or not any(memory(machine)), "XNU wrote a log that nobody asked for")
                if not case.function and not case.failure:
                    compare(machine, lines)
                    # The memory outlives a restart, and so the log goes on.
                    machine.ask("set-action", reboot="reset")
                    machine.ask("system_reset")
                    again = follow(machine, lambda lines, _: len(boots(lines)) == 2 and NAMES.index(
                        boots(lines)[1].stage) >= ENTRY, found.seconds)
                    require(again[:len(lines) - 1] == lines[:-1], "the restart changed the log of the first start")
                return "", lines
            except (ValueError, Stopped) as error:
                return str(error), read(machine) if machine.process.poll() is None else []


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("kernel", type=Path)
    parser.add_argument("--report", type=Path, required=True, help="the output of tools/prelink_check.py")
    parser.add_argument("--firmware", type=Path, default=FIRMWARE, help="the image of tools/firmware.py")
    parser.add_argument("--only", nargs="+", default=[], help="only the cases whose name has one of these")
    parser.add_argument("--jobs", type=int, default=max(1, (os.cpu_count() or 1) // 2), help="machines at a time")
    parser.add_argument("--seconds", type=float, default=300, help="time for one start")
    found = parser.parse_args()
    found.args = kernel_boot.ARGUMENTS
    for name in ("disk", "root", "roots", "trust_cache"):       # what kernel_boot.inputs() reads besides
        setattr(found, name, None)
    rows = [case for case in cases() if not found.only or any(word in case.name for word in found.only)]
    try:
        inputs = kernel_boot.inputs(found)
        image = kernel_image(inputs["kernel"])
        require(rows, "there is no such case")
        inputs["font"] = inputs["kernel"][function(image, "_iso_font")[1]:][:256 * FONT[1]]
        for case in rows:
            require(not case.function or function(image, case.function), "")
    except (OSError, ValueError, Error, subprocess.CalledProcessError) as error:
        print(f"L0: not started: {error}")
        return kernel_boot.NOT_STARTED
    wrong = 0
    with ThreadPoolExecutor(found.jobs) as pool:
        for case, (reason, lines) in zip(rows, pool.map(lambda case: start(case, found, inputs, image), rows)):
            lines = redact(lines)
            last = boots(lines)[-1:]
            verdict = f"{last[0].stage}, {last[0].failure or 'no reason'}" if last else "nothing"
            print(f"L0: {'FAILED' if reason else 'passed'}: {case.name} ({case.function or 'no change'}): "
                  f"{cut(redact([reason])[0]) + '. The log has: ' if reason else ''}{cut(verdict)}", flush=True)
            if reason:
                wrong += 1
                print("\n".join(f"| {cut(line)}" for line in lines[-60:]))
    print(f"L0: {len(rows) - wrong} of {len(rows)} stops were found")
    return kernel_boot.FAILED if wrong else kernel_boot.PASSED


if __name__ == "__main__":
    sys.exit(main())
