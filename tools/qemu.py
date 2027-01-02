#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Start the UEFI of tools/firmware.py in QEMU and show its menu.

usage: qemu.py [FIRMWARE] [--payload FOLDER] [--picture FILE.png]

Opens a window with the size of the main screen of the phone. --payload puts a folder into the FAT volume that the
firmware gets as its initrd. --picture needs no window: it saves the menu and stops. The virtual machine sees no disk,
no network and no other file of this computer. Needs qemu-system-aarch64, and mtools for a payload.
"""
import argparse
import json
import os
from pathlib import Path
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time

from board import screens
from boot_log import clean
from tree import ROOT, board_tree

FIRMWARE = ROOT / "build/uefi/MADRID_QEMU.fd"
# The RAM disk driver of UniXNU reads a mailbox at 0xa70ff000, so that address has to be memory.
MEMORY_MIB = 2048
MENU = r"UNIXNU: menu: shown .*"
# An ASSERT or an exception stops the firmware for good.
CRASH = re.compile(r"ASSERT.*|Synchronous Exception.*|SError Exception.*")
DATE = 315532800   # 1980-01-01, the first one that FAT knows


def main_screen():
    """Width and height of the main screen from the device tree."""
    row = screens(board_tree())[0]
    return tuple(row[3:5])


def volume(folder, image, mebibytes=8):
    """Copy a folder into a new FAT volume. The same files give the same volume."""
    paths = [Path(folder, name) for name in sorted(os.listdir(folder))]   # An error if there is no such folder
    paths = [path for top in paths for path in [top, *sorted(top.rglob("*"))]]
    environment = {**os.environ, "MTOOLS_SKIP_CHECK": "1", "TZ": "UTC", "SOURCE_DATE_EPOCH": str(DATE)}

    def run(*command):
        subprocess.run(list(map(str, command)), env=environment, check=True, capture_output=True, text=True)

    # Without -C, with which mformat 4.0.43 fills the last sector from memory that it never set.
    with open(image, "wb") as disk:
        disk.truncate(mebibytes << 20)
    run("mformat", "-T", mebibytes * 2048, "-v", "UNIXNU", "-N", "4d445244", "-i", image, "::")
    with tempfile.TemporaryDirectory() as scratch:
        # One by one, because every file system lists a folder in an order of its own.
        for number, path in enumerate(paths):
            one = Path(scratch) / str(number) / path.name
            one.parent.mkdir()
            if path.is_dir():
                one.mkdir()
            else:
                shutil.copyfile(path, one)
            os.utime(one, (DATE, DATE))
            target = Path("/", path.relative_to(folder)).parent.as_posix()
            run("mcopy", "-i", image, "-s", "-Q", "-m", one, f"::{target}")
    return image


def command(firmware, initrd=None, tree=None, screen=None, memory=MEMORY_MIB, cpu="cortex-a72", gic=None, disk=None,
            writable=None, log=None):
    """The virtual machine. screen is a size for a screen like the one of the phone, or None for a plain framebuffer.
    disk is the file of a UFS unit that the machine can only read, and writable one that it can write. log is a new file
    for everything that is written there (tools/data_test.py)."""
    found = shutil.which("qemu-system-aarch64")
    if not found:
        raise FileNotFoundError("qemu-system-aarch64 is not in PATH")
    graphics = ["-device", "ramfb"]
    if screen:
        graphics = ["-device", f"virtio-gpu-device,xres={screen[0]},yres={screen[1]}"]
    board = "virt" if gic is None else f"virt,gic-version={gic}"
    return [found, "-M", board, "-cpu", cpu, "-m", str(memory), "-nodefaults", "-no-reboot", "-nic", "none",
            "-global", "virtio-mmio.force-legacy=false", *graphics, "-device", "virtio-keyboard-device",
            *(["-kernel", str(firmware)] if firmware is not None else []), *(["-initrd", str(initrd)] if initrd else []),
            *(["-dtb", str(tree)] if tree else []), *(storage(disk, writable, log) if disk else [])]


def storage(disk, writable=None, log=None):
    """The UFS controller of QEMU as PCI function 00:01.0 with the unit 0, and 1 for the disk that can be written."""
    def drive(file, name, more=""):
        form = "qcow2" if str(file).endswith(".qcow2") else "raw"
        return ["-drive", f"if=none,id={name},format={form}{more},file={str(file).replace(',', ',,')}"]

    units = [*drive(disk, "disk", ",readonly=on"), "-device", "ufs,id=ufs,addr=1",
             "-device", "ufs-lu,bus=ufs,drive=disk,lun=0"]
    if writable and log:
        units += ["-blockdev", json.dumps({"driver": "blklogwrites", "node-name": "data", "log-sector-size": 4096,
                                           "file": {"driver": "file", "filename": str(writable)},
                                           "log": {"driver": "file", "filename": str(log)}})]
    elif writable:
        units += drive(writable, "data")
    return [*units, *(["-device", "ufs-lu,bus=ufs,drive=data,lun=1"] if writable else [])]


def complete(data):
    """The log of a running machine up to the end of its last whole line. The rest may be half a number."""
    return data[:max(data.rfind(b"\n"), data.rfind(b"\r")) + 1]


class Stopped(Exception):
    """The machine crashed, ended or did not get to the expected line."""


class Machine:
    """A running virtual machine without a window. Use it in a with statement."""

    def __init__(self, firmware=FIRMWARE, **options):
        self.command = command(firmware, **options)

    def __enter__(self):
        self.folder = tempfile.TemporaryDirectory()
        self.serial = Path(self.folder.name) / "serial.log"
        self.process = subprocess.Popen(
            [*self.command, "-display", "none", "-serial", f"file:{self.serial}", "-qmp", "stdio",
             "-S"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.replies, self.reason, self.noise = queue.Queue(), None, []
        self.reader = threading.Thread(target=self.read, daemon=True)
        self.reader.start()
        self.ask("qmp_capabilities")
        self.ask("cont")   # not before, as QEMU does not report what happened earlier
        return self

    def __exit__(self, *_):
        self.process.kill()
        self.process.wait()
        self.reader.join()
        self.process.stdin.close()
        self.process.stdout.close()
        self.folder.cleanup()

    def read(self):
        for line in self.process.stdout:
            try:
                message = json.loads(line)
            except ValueError:
                self.noise.append(line.strip())
                continue
            if message.get("event") == "SHUTDOWN":
                self.reason = message["data"]["reason"]
            elif "return" in message or "error" in message:
                self.replies.put(message)
        self.replies.put({"error": {"desc": f"QEMU has ended. {' '.join(self.noise)}".strip()}})

    def ask(self, name, **arguments):
        try:
            self.process.stdin.write(json.dumps({"execute": name, "arguments": arguments}) + "\n")
            self.process.stdin.flush()
        except OSError:
            pass   # The reader reports why
        answer = self.replies.get(timeout=30)
        if "error" in answer:
            raise Stopped(answer["error"]["desc"])
        return answer["return"]

    def log(self, whole=True):
        """The text of the serial port, or only its finished lines."""
        data = self.serial.read_bytes() if self.serial.exists() else b""
        return "\n".join(clean(data if whole else complete(data)))

    def wait(self, pattern, count=1, seconds=60):
        """Return the line that matches for the count-th time."""
        deadline = time.monotonic() + seconds
        while True:
            over = self.process.poll() is not None or time.monotonic() > deadline
            log = self.log(whole=over)
            if len(found := re.findall(f"(?m)^.*(?:{pattern}).*$", log)) >= count:
                return found[count - 1]
            if crash := CRASH.search(log):
                raise Stopped(f"{crash[0]}\n{log[-3000:]}")
            if over:
                raise Stopped(f"no line {count} with {pattern}\n{log[-3000:]}")
            time.sleep(0.1)

    def press(self, *keys):
        for key in keys:
            self.ask("send-key", keys=[{"type": "qcode", "data": key}])
            time.sleep(0.3)

    def picture(self):
        """Width, height and the RGB bytes of the screen."""
        path = Path(self.folder.name) / "screen.ppm"
        self.ask("screendump", filename=str(path))
        header = re.match(rb"P6\s+(\d+)\s+(\d+)\s+255\s", data := path.read_bytes())
        width, height = int(header[1]), int(header[2])
        return width, height, data[-3 * width * height:]

    def save(self, path):
        self.ask("screendump", filename=str(Path(path).resolve()), format="png")

    def end(self, seconds=30):
        """Wait until the machine switches itself off and return the reason that QEMU gives."""
        try:
            self.process.wait(seconds)
        except subprocess.TimeoutExpired:
            raise Stopped(f"the machine still runs\n{self.log()[-3000:]}") from None
        self.reader.join()
        return self.reason


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("firmware", nargs="?", type=Path, default=FIRMWARE)
    parser.add_argument("--payload", type=Path)
    parser.add_argument("--picture", type=Path)
    options = parser.parse_args()
    if not options.firmware.exists():
        sys.exit(f"{options.firmware} is missing, run tools/firmware.py")
    try:
        with tempfile.TemporaryDirectory() as scratch:
            initrd = volume(options.payload, Path(scratch) / "payload.img") if options.payload else None
            if options.picture:
                with Machine(options.firmware, initrd=initrd, screen=main_screen()) as machine:
                    print(machine.wait(MENU))
                    time.sleep(1)
                    machine.save(options.picture)
            else:
                subprocess.run([*command(options.firmware, initrd, screen=main_screen()), "-serial", "stdio"], check=True)
    except subprocess.CalledProcessError as error:
        sys.exit(f"{error}\n{error.stderr or ''}".strip())
    except (OSError, Stopped) as error:
        sys.exit(str(error))


if __name__ == "__main__":
    main()
