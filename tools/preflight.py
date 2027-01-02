#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Stop a test on a phone unless everything that leads back to the stock system is written down.

usage: preflight.py RECORD

RECORD is a filled copy of tools/preflight.toml. Paths in it start at its own folder. The tool reads the record and
the files that it names. It never talks to a phone and runs no command, so it cannot tell whether an answer is true.
"""
import argparse
import datetime
import hashlib
from pathlib import Path
import re
import sys
import tomllib

from boot_image import board_name, check
from build import ROOT

TEMPLATE = ROOT / "tools/preflight.toml"
STOCK = ROOT / "tools/stock.toml"
SYNTHETIC = "synthetic=1"   # tools/phone_image.py writes it into the header of such an image
SLOT = re.compile(r"^(?:\(bootloader\)\s*)?(current-slot|slot-(?:successful|unbootable):[ab]):\s*(\w+)\s*$", re.M)
STAYS = "stays in fastboot"
SIGN, NOTHING = "(?:screen|log|restart)", "not tried"


def yes(value):
    return value is True


def number(low, high):
    return lambda value: type(value) is int and low <= value <= high


def shape(pattern):
    return lambda value: isinstance(value, str) and re.fullmatch(pattern, value) is not None


SHA256 = (shape("[0-9a-f]{64}"), "needs the SHA-256 in small letters")
FILE = (shape(r".*\S.*"), "needs a file")


def rules(device, release, today):
    """What each field has to be, and what to say if it is not."""
    yesterday = today - datetime.timedelta(1)
    return {
        "test.date": (lambda value: type(value) is datetime.date and yesterday <= value <= today,
                      "has to be today or yesterday, because an update can change the phone"),
        "test.commit": (shape("[0-9a-f]{40}"), "needs the full commit of the image"),
        "test.approved": (shape(r"fastboot boot \S.*"), "has to be one fastboot boot command. Nothing else is covered"),
        "phone.device": (lambda value: value == device, f"has to be {device}"),
        "phone.release": (lambda value: value == release, f"has to be {release}, which the device tree was taken from"),
        "phone.state": (lambda value: value == "unlocked", "has to be unlocked"),
        "phone.spare": (yes, "has to be true. A phone in daily use is not a test device"),
        "phone.battery": (number(50, 100), "has to be a number from 50 to 100"),
        "slots.current": (shape("_[ab]"), "has to be _a or _b"),
        "slots.update_finished": (yes, "has to be true. A restart in the middle of an update can lose data"),
        "slots.after_failure": (shape(f"starts _[ab]|{STAYS}"), f"has to be 'starts _a', 'starts _b' or '{STAYS}'"),
        "backup.data_restored": (yes, "has to be true. A backup counts after it was opened once"),
        "backup.before": FILE,
        "backup.before_sha256": SHA256,
        "image.path": FILE,
        "image.sha256": SHA256,
        "image.partition_bytes": (number(1 << 20, 1 << 30), "needs the size of the boot partition"),
        "recovery.fastboot_keys": (yes, "has to be true. Learn both ways into fastboot from docs/first-boot.md, but do "
                                   "not try the keys on a phone in daily use"),
        "recovery.package": FILE,
        "recovery.package_sha256": SHA256,
        "recovery.package_release": (lambda value: value == release, f"has to be {release}, like the phone"),
        "exit.forced_restart": (yes, "has to be true. Find out how the phone starts again if the test stops, but do not try "
                                "the keys on a phone in daily use"),
        "exit.minutes": (number(1, 30), "has to be a number from 1 to 30"),
        "exit.signs": (shape(f"{NOTHING}|{SIGN}(, {SIGN})*"), f"has to be '{NOTHING}', or one or more of screen, log "
                       "and restart, such as 'screen, restart'"),
    }


def after_failure(data, current):
    """What the phone does if it cannot load the image, from the output of fastboot getvar all.

    The boot loader then marks the slot in use as unbootable, also after fastboot boot. See docs/first-boot.md.
    """
    found = dict(SLOT.findall(data.decode("utf-16" if data.startswith(b"\xff\xfe") else "utf8")))   # PowerShell
    names = ["current-slot", *(f"slot-{mark}:{slot}" for slot in "ab" for mark in ("successful", "unbootable"))]
    if missing := [name for name in names if name not in found]:
        raise ValueError(f"does not have {', '.join(missing)}. It needs the whole output of fastboot getvar all")
    good = {name: (found[f"slot-successful:{name}"], found[f"slot-unbootable:{name}"]) == ("yes", "no")
            for name in "ab"}
    slot, other = current[1], "b" if current == "_a" else "a"
    if found["current-slot"] != slot:
        raise ValueError(f"has the current slot {found['current-slot']}, the record has {current}")
    if not good[slot]:
        raise ValueError(f"does not show slot {slot} as successful and bootable. Start the stock system first")
    return f"starts _{other}" if good[other] else STAYS


def digest(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def problems(record, folder, today, board, release):
    """Everything that is missing or wrong in a record."""
    fields = {f"{group}.{key}": value for group, entries in record.items()
              for key, value in (entries.items() if isinstance(entries, dict) else [("", entries)])}
    wanted = rules(board.partition(",")[2], release, today)
    wrong = {name: "is no field of the template" for name in fields if name not in wanted}
    for name, (test, reason) in wanted.items():
        if fields.get(name, "") == "":
            wrong[name] = f"is missing, {reason}"
        elif not test(fields[name]):
            wrong[name] = reason

    for name in ("backup.before", "image.path", "recovery.package"):
        stated = "image.sha256" if name == "image.path" else f"{name}_sha256"
        if name in wrong or stated in wrong:
            continue
        path = folder / fields[name]
        try:
            if path.stat().st_size == 0:
                wrong[name] = "is an empty file"
            elif digest(path) != fields[stated]:
                wrong[stated] = f"is not the SHA-256 of {fields[name]}"
            elif name == "image.path" and "image.partition_bytes" not in wrong:
                found = check(path.read_bytes(), board, fields["image.partition_bytes"])
                if SYNTHETIC in found["cmdline"].split():
                    wrong[name] = "was made for a test on the computer, from a made-up memory layout"
                if not found["probe"] and not {"screen", "log"} & set(str(fields.get("exit.signs")).split(", ")):
                    wrong.setdefault("exit.signs", "has to have screen or log, seen on this phone with the image "
                                     "without a kernel. Start that one first. A restart alone does not tell why a "
                                     "kernel stops")
            elif name == "backup.before" and not {"slots.current", "slots.after_failure"} & wrong.keys():
                found = after_failure(path.read_bytes(), fields["slots.current"])
                if fields["slots.after_failure"] != found:
                    wrong["slots.after_failure"] = f"has to be '{found}', as {fields[name]} shows. Tell the owner"
        except (OSError, ValueError) as error:
            wrong[name] = str(error)
    if not {"image.path", "test.approved"} & wrong.keys():
        command = f"fastboot boot {fields['image.path']}"
        if fields["test.approved"] != command:
            wrong["test.approved"] = f"has to be exactly: {command}"
    return [f"{name} {reason}" for name, reason in wrong.items()]


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("record", type=Path)
    path = parser.parse_args().record
    try:
        record = tomllib.loads(path.read_text("utf8"))
    except (OSError, ValueError) as error:
        sys.exit(f"{path}: {error}")
    release = tomllib.loads(STOCK.read_text("utf8"))["release"]
    wrong = problems(record, path.resolve().parent, datetime.date.today(), board_name(), release)
    if wrong:
        sys.exit("\n".join([*wrong, f"STOP: {len(wrong)} open points. Do not start the test."]))
    current, after = record["slots"]["current"], record["slots"]["after_failure"]
    print(f"If the phone cannot load the image, it marks slot {current} as unbootable and {after}.",
          f"The way back writes to the phone and needs a yes of its own: fastboot set_active {current[1]}",
          "The record is complete. It covers this one command, once:", record["test"]["approved"], sep="\n")


if __name__ == "__main__":
    main()
