#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Make the image for a temporary start of the phone. This only reads and writes files of this computer (B3).

usage: phone_image.py LAYOUT KERNEL OUTPUT --report FILE [--firmware FILE] [--args LINE] [--seconds N] [--synthetic]
       phone_image.py --probe OUTPUT [--firmware FILE] [--seconds N]

LAYOUT is the folder that tools/boot_layout.py made, and FILE what tools/prelink_check.py printed about KERNEL. OUTPUT
is a new folder outside of the repository. It gets boot.img and image.json, which lists where every part is. The image
has the firmware of tools/firmware.py with a FAT volume behind it. Every part is read back from the finished image
before the folder appears. tools/phone.toml has the limits of the boot loader.

--probe makes an image without a kernel. It shows a picture, writes the log and waits for the restart. So it finds out
what the boot loader accepts and which of the three can be seen on a phone, before a kernel depends on them.

The watchdog restarts the phone after some seconds, whatever happens to the kernel. --seconds 0 leaves it off.

entry.img has the same contents for a start from Android, without a boot loader: docs/install.md, package/install.

--synthetic is for made-up layouts. tools/preflight.py refuses such an image. Needs mtools and dtc.
"""
import argparse
import gzip
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import tempfile
import tomllib
import zlib

from boot_image import RECORD, board_name, check, firmware_volume, parse, record, unpack
from boot_layout import RECORD as HANDED, SIDECARS, add_handles, read_adt
from kernel_boot import CONFIG, check_report, mebibytes
from preflight import SYNTHETIC
from qemu import volume
from tree import BOARD_DTS, ROOT, compile_dts, require
from unixnu.util import Error

FACTS = ROOT / "tools/phone.toml"
FIRMWARE = ROOT / "build/uefi/MADRID_PHONE.fd"
PAGE, BLOCK = 4096, 2 << 20
UEFI_MEMORY = 64 << 20                # PcdSystemMemoryUefiRegionSize
ARGUMENTS = "-v debug=0x14e"
SECONDS, PROBE_SECONDS = 120, 60      # from the start to the restart by the watchdog
# struct MdrEntryHeader in package/install/Entry.h: the start, three addresses and up to 16 segments
ENTRY, SEGMENT, SEGMENTS = struct.Struct("<8s3Q2I"), struct.Struct("<2Q"), 16
ROOT_FOLDER = "EFI/UniXNU"


def up(value, step=PAGE):
    return -(-value // step) * step


def digest(data):
    return {"bytes": len(data), "sha256": sha256(data).hexdigest()}


def check_firmware(firmware):
    found = record(firmware)
    require(found, "this is not the firmware for the phone, MADRID_PHONE.fd")
    require(found.pop("firmware") == len(firmware), "the firmware is cut off or has something behind it")
    require(not any(found.values()), "the firmware has a payload already")
    firmware_volume(firmware)


def check_layout(layout, tree, kernel, report, facts, synthetic):
    """The layout has to be about this kernel and this phone, and the device tree the one that it describes."""
    require(layout["kind"] == ("synthetic" if synthetic else "handoff"), "layout kind and --synthetic disagree")
    require(layout["adt_sha256"] == sha256(tree).hexdigest(), "kernel.macho.adt does not belong to layout.json")
    nodes = read_adt(tree)
    require(add_handles(nodes) == nodes, "kernel.macho.adt lacks AAPL,phandle, take the one of tools/boot_layout.py")
    span, base = check_report(kernel, report, tree)
    rows = layout["ranges"]
    require((rows["kernel"]["size"], layout["kernel_virtual"]) == (span, base), "the layout is for another kernel")
    require(not SIDECARS.keys() & rows.keys(), "the layout has more files than a kernel and its device tree")
    for name, place in (("screen", layout["framebuffer"]), ("log", rows["log"])):
        for key, value in facts[name].items():
            require(place[key] == value, f"{name}.{key} is {place[key]:#x} in the layout and {value:#x} on the phone")
    require(nodes["/chosen"].get("ram-log") == struct.pack("<2Q", facts["log"]["base"], facts["log"]["size"]),
            "kernel.macho.adt does not tell XNU where its log goes")
    wanted = handed(facts)
    require(nodes["/chosen"].get("mdr-record") == (struct.pack("<2Q", wanted["base"], wanted["size"])
                                                   if "record" in rows else None),
            "kernel.macho.adt tells XNU another place for the record of Android")


def handed(facts):
    """Where Android leaves its record: in front of the place that the boot loader has for the device tree"""
    return {"base": facts["buffer"] + facts["buffer_size"] - facts["device_tree"] - HANDED, "size": HANDED}


def place(unpacked, layout, facts):
    """Where the boot loader and the firmware put things. All of it has to be in one range of the layout for them, if
    there is one."""
    start = facts["buffer"] + facts["text_offset"]
    end = facts["buffer"] + facts["buffer_size"]
    tree = end - facts["device_tree"]
    ramdisk = tree - up(facts["ramdisk"])
    require(start + unpacked <= ramdisk, f"unpacked, the image has {unpacked} bytes. "
            f"The boot loader has room for {ramdisk - start}")
    memory = up(start + unpacked, BLOCK)
    require(memory + UEFI_MEMORY <= tree, "there is no room for the memory of the firmware behind the image")
    require(layout is None or any(row["base"] <= start and memory + UEFI_MEMORY <= row["base"] + row["size"]
                                  for name, row in layout["ranges"].items() if name.startswith("firmware[")),
            f"no firmware range of the layout has {start:#x} to {memory + UEFI_MEMORY:#x}")
    return {"image": {"base": start, "size": unpacked}, "firmware_memory": {"base": memory, "size": UEFI_MEMORY},
            "device_tree": {"base": tree, "size": facts["device_tree"]}, "record": handed(facts),
            "unpacked_limit": ramdisk - start}


def payload(files):
    """A FAT volume with these files."""
    with tempfile.TemporaryDirectory() as scratch:
        folder = Path(scratch)
        for name, data in files.items():
            path = folder / "files" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        size = mebibytes(sum(map(len, files.values())))
        return volume(folder / "files", folder / "volume", size).read_bytes()


def unpack_payload(data):
    """Every file of a FAT volume, by name."""
    with tempfile.TemporaryDirectory() as scratch:
        folder = Path(scratch)
        (folder / "volume").write_bytes(data)
        (folder / "files").mkdir()
        subprocess.run(["mcopy", "-i", folder / "volume", "-s", "-n", "::/*", folder / "files"], check=True,
                       capture_output=True, text=True, env={**os.environ, "MTOOLS_SKIP_CHECK": "1"})
        return {path.relative_to(folder / "files").as_posix(): path.read_bytes()
                for path in sorted((folder / "files").rglob("*")) if path.is_file()}


def join(firmware, disk, screen, dram, seconds, handed=0):
    """The firmware with the payload behind it, as the boot loader unpacks it. disk is empty if there is no kernel, and
    handed is where XNU looks for the record of Android, or 0."""
    data = bytearray(firmware + disk)
    struct.pack_into("<Q", data, 16, len(data))
    RECORD.pack_into(data, 64, *RECORD.unpack_from(firmware, 64)[:3], len(firmware) if disk else 0, len(disk),
                     zlib.crc32(disk), screen["width"], screen["height"], screen["stride"], dram["base"], dram["size"],
                     seconds, 0, handed)
    return bytes(data)


def android(kernel, cmdline):
    """Version 4 without a ramdisk or a signature and without a release, like the image that Xiaomi ships."""
    head = struct.pack("<8s4I16xI1536sI", b"ANDROID!", len(kernel), 0, 0, 1584, 4, cmdline.encode("ascii"), 0)
    return head.ljust(PAGE, b"\0") + kernel.ljust(up(len(kernel)), b"\0")


def read_back(image, firmware, files, dram, facts, cmdline, seconds, handed=0):
    """Take the finished image apart without using anything from its making, and compare it with the inputs."""
    report = check(image, board_name(), facts["partition"])
    require((report["header_version"], report["cmdline"]) == (facts["header_version"], cmdline), "the header is wrong")
    require(report["parts"].keys() == {"kernel"}, "the image has more than a kernel")
    load, data, _ = unpack(parse(image).parts["kernel"].data)
    require(load == facts["text_offset"], "the image states another place than the boot loader uses")
    found = record(data)
    disk = data[len(firmware):]
    require(found and found["firmware"] == len(firmware) and found["seconds"] == seconds
            and (found["payload_offset"], found["payload_bytes"]) == (len(firmware) if disk else 0, len(disk)),
            "the record of the image is wrong")
    require({key: facts["screen"][key] for key in ("width", "height", "stride")}
            == {key: found[key] for key in ("width", "height", "stride")}, "the record has another screen")
    require((found["dram_base"], found["dram_bytes"]) == (dram["base"], dram["size"]), "the record has another bank")
    require(found["record"] == handed, "the record has another place for what Android hands over")
    clean = bytearray(data[:len(firmware)])
    clean[16:24], clean[64:64 + RECORD.size] = firmware[16:24], firmware[64:64 + RECORD.size]
    require(clean == firmware, "the firmware changed on its way into the image")
    require(zlib.crc32(disk) == found["crc32"], "the payload has another checksum than the record")
    require((unpack_payload(disk) if disk else {}) == files, "the files of the payload differ")
    report["record"] = found
    report["payload"] = {name: digest(content) for name, content in files.items()}
    return report


def check_seconds(seconds):
    require(seconds == 0 or 30 <= seconds <= 600, "the watchdog can have 30 to 600 seconds, or 0 for none")


def probe(firmware, facts, seconds=PROBE_SECONDS):
    """The image without a kernel and its report. The firmware finds its memory itself."""
    check_firmware(firmware)
    check_seconds(seconds)
    require(seconds, "the image without a kernel is there to try the watchdog")
    dram = {"base": 0, "size": 0}
    unpacked = join(firmware, b"", facts["screen"], dram, seconds)
    memory = place(len(unpacked), None, facts)
    image = android(gzip.compress(unpacked, 9, mtime=0) + compile_dts(BOARD_DTS), "")
    report = read_back(image, firmware, {}, dram, facts, "", seconds)
    return image, {"kind": "probe", "release": facts["release"], **report, "seconds": seconds,
                   "memory": {"image": memory["image"]}}


def build(folder, kernel, prelinked, firmware, facts, args=ARGUMENTS, synthetic=False, seconds=SECONDS):
    """The image and its report."""
    layout = json.loads((folder / "layout.json").read_text("utf8"))
    tree = (folder / "kernel.macho.adt").read_bytes()
    check_firmware(firmware)
    check_layout(layout, tree, kernel, prelinked, facts, synthetic)
    check_seconds(seconds)
    require(re.fullmatch(r"[ !#-\[\]-~]{1,1000}", args), "the boot arguments need up to 1000 plain characters")
    files = {f"{ROOT_FOLDER}/Payloads/kernel.macho": kernel, f"{ROOT_FOLDER}/Payloads/kernel.macho.adt": tree,
             f"{ROOT_FOLDER}/unixnu.toml": CONFIG.format(args=args).encode("ascii")}
    cmdline = SYNTHETIC if synthetic else ""
    where = layout["ranges"].get("record", {}).get("base", 0)
    unpacked = join(firmware, payload(files), facts["screen"], layout["dram"], seconds, where)
    memory = place(len(unpacked), layout, facts)
    image = android(gzip.compress(unpacked, 9, mtime=0) + compile_dts(BOARD_DTS), cmdline)
    report = read_back(image, firmware, files, layout["dram"], facts, cmdline, seconds, where)
    return image, {"kind": layout["kind"], "release": facts["release"], "source": layout["source"], **report,
                   "arguments": args, "seconds": seconds, "memory": memory, "dram": layout["dram"], "window": layout["window"]}


def entry_header(start, segments, tree=0, record=0):
    """segments has the place and the length of each one."""
    header = ENTRY.pack(b"MDRENTR1", start, tree, record, len(segments), 0)
    return (header + b"".join(SEGMENT.pack(*row) for row in segments)).ljust(ENTRY.size + SEGMENTS * SEGMENT.size, b"\0")


def entry(unpacked, report):
    """The file that mdr-install hands over under Android, from what the boot loader would unpack and the report of the
    image. The tree goes where the boot loader has it, and the record of Android before it."""
    memory, own = report["memory"], report["memory"]["firmware_memory"]
    unpacked = unpacked.ljust(up(len(unpacked)), b"\0")
    place, tree, record = memory["image"]["base"], memory["device_tree"], memory["record"]
    require(own["base"] + own["size"] <= record["base"], "there is no room for what Android hands over")
    return entry_header(place, [(place, len(unpacked)), *((row["base"], row["size"]) for row in (tree, record))],
                        tree["base"], record["base"]) + unpacked


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("paths", type=Path, nargs="+", help="LAYOUT, KERNEL and OUTPUT, or only OUTPUT with --probe")
    parser.add_argument("--probe", action="store_true", help="an image without a kernel")
    parser.add_argument("--report", type=Path, help="the output of tools/prelink_check.py")
    parser.add_argument("--firmware", type=Path, default=FIRMWARE, help="the image of tools/firmware.py")
    parser.add_argument("--args", default=ARGUMENTS, help="boot arguments, by default %(default)s")
    parser.add_argument("--seconds", type=int, help=f"until the watchdog restarts the phone, by default {SECONDS}, with "
                        f"--probe {PROBE_SECONDS}")
    parser.add_argument("--synthetic", action="store_true", help="only for made-up layouts")
    options = parser.parse_args()
    if len(options.paths) != (1 if options.probe else 3) or (options.report is None) != options.probe:
        parser.error("give LAYOUT KERNEL OUTPUT --report FILE, or --probe OUTPUT")
    output = options.paths[-1].resolve()
    chosen = {} if options.seconds is None else {"seconds": options.seconds}
    try:
        require(not output.is_relative_to(ROOT) and not output.exists(),
                "choose a new directory outside the repository")
        firmware, facts = options.firmware.read_bytes(), tomllib.loads(FACTS.read_text("utf8"))
        if options.probe:
            image, report = probe(firmware, facts, **chosen)
        else:
            layout, kernel, _ = options.paths
            image, report = build(layout, kernel.read_bytes(), json.loads(options.report.read_text("utf8")), firmware,
                                  facts, options.args, options.synthetic, **chosen)
        with tempfile.TemporaryDirectory(dir=output.parent) as folder:
            stage = Path(folder) / "image"
            stage.mkdir()
            (stage / "boot.img").write_bytes(image)
            if not options.probe:
                (stage / "entry.img").write_bytes(entry(unpack(parse(image).parts["kernel"].data)[1], report))
            (stage / "image.json").write_text(json.dumps(report, indent=2) + "\n", "utf8")
            stage.rename(output)
    except (OSError, ValueError, LookupError, Error, subprocess.CalledProcessError) as error:
        sys.exit(f"{error}\n{getattr(error, 'stderr', None) or ''}".strip())
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
