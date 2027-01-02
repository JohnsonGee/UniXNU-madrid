#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Find out how far each boot in a log came, and make a copy without the identifiers of the phone.

usage: boot_log.py LOG [--export FILE]

LOG is what a serial port or QEMU wrote, the log in memory as Android shows it after a restart (console-ramoops-0), a
copy of that memory, or what Xiaomi makes of it (last_kmsg in /data/vendor/diag). Any bytes are accepted: control
characters are dropped, long lines are cut and a log above 64 MiB is refused. The result is made from the cleaned text,
so it has no identifiers either. Read the exported file before you publish it. The tool knows the usual forms, not every
possible one.
"""
import argparse
from dataclasses import asdict, dataclass
import ipaddress
import json
from pathlib import Path
import re
import struct
import sys

LARGEST = 64 << 20
LONGEST = 2000

# What the boot chain prints, in this order. A stage counts once its line is there. The firmware for the phone and XNU
# write the lines with MADRID only into memory, see osfmk/arm64/ram_log.c in patches/xnu/ram-log.patch.
STAGES = (
    ("firmware", re.compile(r"MADRID: image 0x")),
    ("menu", re.compile(r"UNIXNU: ")),
    ("loader", re.compile(r"DARWINBOOT: ARM64 va=")),
    ("handoff", re.compile(r"DARWINBOOT: inputs validated; exiting boot services")),
    *((f"XNU {name}", re.compile(f"MADRID: XNU {name}$"))
      for name in ("entry", "mmu", "fixups", "thread", "cpu", "tables", "memory")),
    ("kernel", re.compile(r"Darwin Kernel Version \d")),
    ("board", re.compile(r"Mdr(?:Peripherals|Battery): ")),
)
NAMES = [name for name, _ in STAGES]
FIRMWARE, MENU, HANDOFF, ENTRY, KERNEL = map(NAMES.index, ("firmware", "menu", "handoff", "XNU entry", "kernel"))
START = re.compile(r"UNIXNU: UniXNU \S+ starting")
VERSION = re.compile(r"Darwin Kernel Version .*")
# The second form of a panic is the one before XNU has a serial port.
FAILURES = re.compile(r"panic\(cpu \d+ caller 0x[0-9a-fA-F]+\): .*|^panic: .*|DARWINBOOT: boot refused: .*"
                      r"|Synchronous Exception at 0x[0-9a-fA-F]+.*|MADRID: stopped: .*")

ESCAPES = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|[@-Z\\^_])")
CONTROLS = re.compile(r"[^\t -~\u00a0-\U0010ffff]")
# A name and its value, as boot arguments, properties and drivers write them
NAMED = re.compile(r"""(?ix)
    (?P<name> serial [ _-]? (?: no | number )? | imei \d? | meid | imsi | iccid | ecid | udid | cpuid
            | (?: chip | device | die ) [ _-]? id | mac (?: [ _-]? addr (?: ess )? )? )
    "? \s{0,8} [=:] \s{0,8} (?: "(?P<quoted> [^"]{1,256} )" | (?P<plain> [^\s,;"]{1,256} ) )""")
# The console of XNU is serial=3 and a chip has a model number. Such short values name no single phone.
HARMLESS = re.compile(r"(?:0x)?[0-9a-fA-F]{1,4}|unknown|none|null|true|false", re.I)
# The name of a network can have spaces, so the rest of the line goes.
NETWORK = re.compile(r"(?i)(ssid\"?\s{0,8}[=:]\s{0,8})(\S.*)")
# A value is also looked for where nothing names it, alone or as a part of a longer word.
WORDS = (re.compile(r"[0-9A-Za-z][0-9A-Za-z_.:-]*[0-9A-Za-z]"), re.compile(r"[0-9A-Za-z]+"))
UUID = re.compile(r"(?<![0-9a-fA-F-])[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}(?![0-9a-fA-F-])")
# These name a build and are needed to find its symbols.
BUILD = re.compile(r"(?:kernel|kernelcache|kext|fileset)[ a-z]{0,20} uuid", re.I)
SHAPES = (
    ("mac", re.compile(r"(?<![0-9a-fA-F:-])[0-9a-fA-F]{2}(?:([:-])[0-9a-fA-F]{2})(?:\1[0-9a-fA-F]{2}){4}(?![0-9a-fA-F:-])")),
    ("email", re.compile(r"(?<![\w.+-])[\w.+-]{1,64}@[\w-]{1,63}(?:\.[\w-]{1,63}){1,4}")),
    ("ip", re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")),
    ("imei", re.compile(r"(?<![0-9a-zA-Z])\d{15}(?![0-9a-zA-Z])")),
    ("iccid", re.compile(r"(?<![0-9a-zA-Z])89\d{17,18}(?![0-9a-zA-Z])")),
)
IPV6 = re.compile(r"(?<![0-9a-zA-Z:])[0-9a-fA-F:]{4,39}(?![0-9a-zA-Z:])")


# The head of the log in memory, as in fs/pstore/ram_core.c of Linux: a magic number, where the next byte goes and how
# many there are. Once the log is full, the oldest byte is where the next one goes.
RING, MAGIC = struct.Struct("<3I"), 0x43474244
# After a reset with a memory dump the stock system saves the same memory as last_kmsg, below one line with the time.
SAVED = re.compile(rb"=== Dump occured at [^\n]{0,100}\n(?=DBGC)")


@dataclass
class Boot:
    first_line: int
    last_line: int = 0
    stage: str = "none"
    stage_line: int = 0
    kernel: str = ""
    failure: str = ""
    failure_line: int = 0


def clean(data):
    """Text without control characters, as a list of lines."""
    if len(data) > LARGEST:
        raise ValueError(f"the log has more than {LARGEST >> 20} MiB")
    lines = re.split(r"\r\n|\r|\n", data.decode("utf8", "replace"))
    return [CONTROLS.sub("", ESCAPES.sub("", line)) for line in lines]


def unroll(data):
    """The text of a copy of the log in memory, and if its head makes sense. Without one the text has its order in
    memory. Anything that does not begin with the magic number stays as it is."""
    if line := SAVED.match(data):
        data = data[line.end():]
    if len(data) < RING.size or RING.unpack_from(data)[0] != MAGIC:
        return data, True
    (_, after, size), text = RING.unpack_from(data), data[RING.size:]
    if after > size or size > len(text):
        return text, False
    return (text[after:] + text[:after] if size == len(text) else text[:size]), True


class Names:
    """One placeholder per identifier, so that equal values can still be recognised."""

    def __init__(self):
        self.known, self.counts = {}, {}

    def __call__(self, kind, value):
        key = value.lower()
        if key not in self.known:
            self.counts[kind] = self.counts.get(kind, 0) + 1
            self.known[key] = f"<{kind}-{self.counts[kind]}>"
        return self.known[key]


def redact(lines):
    """Replace what identifies the phone or its owner."""
    names, values = Names(), set()
    for line in lines:
        for match in NAMED.finditer(line):
            value = match["quoted"] or match["plain"]
            if not HARMLESS.fullmatch(value):
                names(re.sub("[^a-z]", "", match["name"].lower()), value)
                # Ordinary words stay where nothing names them, or the lines of the boot chain could change.
                if len(value) >= 6 and any(map(str.isdigit, value)):
                    values.add(value.lower())

    def named(match):
        group = "quoted" if match["quoted"] else "plain"
        value, start = match[group], match.start(group) - match.start()
        known = names.known.get(value.lower())
        return match[0][:start] + known + match[0][start + len(value):] if known else match[0]

    def word(match):
        return names.known[match[0].lower()] if match[0].lower() in values else match[0]

    def ipv6(match):
        try:
            address = ipaddress.IPv6Address(match[0])
        except ValueError:
            return match[0]
        return match[0] if address.is_loopback or address.is_unspecified else names("ip", match[0])

    result = []
    for line in lines:
        line = NETWORK.sub(lambda match: match[1] + names("ssid", match[2]), NAMED.sub(named, line))
        for shape in WORDS if values else ():
            line = shape.sub(word, line)
        if not BUILD.search(line):
            line = UUID.sub(lambda match: names("uuid", match[0]), line)
        for kind, shape in SHAPES:
            line = shape.sub(lambda match, kind=kind: names(kind, match[0]), line)
        result.append(IPV6.sub(ipv6, line))
    return result


def boots(lines):
    """Split the log into boots and keep the last stage and the first failure of each."""
    found, before = [], ""
    for number, line in enumerate(lines, 1):
        rank = max((i for i, (_, shape) in enumerate(STAGES) if shape.search(line)), default=-1)
        failure = FAILURES.search(line)
        # A panic repeats the version of the kernel below this heading.
        if rank == KERNEL and before.strip().lower() == "kernel version:":
            rank = -1
        if rank >= 0 or failure:
            last = found[-1] if found else None
            reached = NAMES.index(last.stage) if last and last.stage != "none" else -1
            # Firmware cannot print once it was left, and a kernel starts only once.
            again = (0 <= rank < HANDOFF <= reached or ENTRY <= rank <= min(reached, KERNEL) or rank == FIRMWARE
                     or START.search(line) and reached != FIRMWARE)
            if last is None or again:
                found.append(Boot(number))
                last, reached = found[-1], -1
            if rank > reached:
                last.stage, last.stage_line = STAGES[rank][0], number
            if rank == KERNEL:
                last.kernel = VERSION.search(line)[0][:LONGEST]
            if failure and not last.failure:
                last.failure, last.failure_line = failure[0][:LONGEST], number
        if found:
            found[-1].last_line = number
        if line.strip():
            before = line
    return found


def cut(line):
    return line if len(line) <= LONGEST else line[:LONGEST] + " [cut]"


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("log", type=Path)
    parser.add_argument("--export", type=Path, help="write the log without identifiers to a new file")
    options = parser.parse_args()
    try:
        with options.log.open("rb") as file:
            data, whole = unroll(file.read(LARGEST + 1))
        lines = redact(clean(data))
        if not whole:
            print(f"{options.log}: the head of the log is damaged, so its lines can be in the wrong order", file=sys.stderr)
        if options.export:
            with options.export.open("x", encoding="utf8", newline="\n") as file:
                file.write("\n".join(map(cut, lines)))
    except (OSError, ValueError) as error:
        sys.exit(f"{options.log}: {error}")
    found = boots(lines)
    print(json.dumps([asdict(boot) for boot in found], indent=2))
    if not found:
        sys.exit(f"{options.log}: no stage of the boot chain is in this log")


if __name__ == "__main__":
    main()
