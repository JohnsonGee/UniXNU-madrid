# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""A virtual machine that is started like the phone, for the firmware of the phone.

The image, the screen and the log are at the addresses of OS4.0.37.0.XEOCNXM. The banks of memory and most holes in
them are made up. tests/phone_board/monitor.S stands in for the boot loader and the secure firmware.
Timer, interrupt controller and processor are those of QEMU. The firmware gets no serial port and no graphics device:
its log and its picture are read from the memory of the machine.
"""
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
import time

from boot_layout import build
from boot_log import clean, unroll
from memory_map import inventory
from qemu import Machine, Stopped, complete

LOAD = 0xc7880000                     # 512 KiB into the buffer that the boot loader has for a kernel
TREE = 0xd7600000
RECORD, RECORD_BYTES = 0xd6900000, 13 << 20           # of Android, in front of the tree
SCREEN, SCREEN_BYTES = 0xf8c60000, 0x2b00000
LOG, LOG_BYTES = 0x82e60000, 0x100000
# In memory that no bank has. On the phone the watchdog is at 0x17600000 and the mark for dumps at 0x03a72000.
LOADER, CONTROL, WATCHDOG = 0xbd000000, 0xbc000000, 0xbe000000
MARK, FULL_DUMP = CONTROL + 0x2000, 0x10
WATCHDOG_HZ = 32765
SIZE = (1208, 2624)
STRIDE = 4 * SIZE[0]
PAGE = 1 << 14
MEMORY_MIB = 4096                     # QEMU has its memory from 1 GiB on, so this is 0x40000000 to 0x140000000

MEMORY = "<0 0x80000000 0 0x3a000000>, <0 0xc0000000 0 0x40000000>, <1 0 0 0x40000000>"
SPLASH = f"splash_region {{ reg = <0 {SCREEN:#x} 0 {SCREEN_BYTES:#x}>; }};"
RAMOOPS = f"""ramoops-region {{ compatible = "ramoops"; reg = <0 {LOG:#x} 0 0x200000>;
                                console-size = <{LOG_BYTES:#x}>; pmsg-size = <0x100000>; }};"""
# The first and the last of these are in no bank or at its end, and one request has no address yet.
RESERVED = """
    tcm@38000000 { no-map; reg = <0 0x38000000 0 0x200000>; };
    hypervisor@80000000 { no-map; reg = <0 0x80000000 0 0xe00000>; };
    shared@82488000 { no-map; reg = <0 0x82488000 0 0x800>; };
    modem@89e00000 { no-map; reg = <0 0x89e00000 0 0x1000000>; };
    dump@d7800000 { no-map; reg = <0 0xd7800000 0 0x400000>; };
    off@d2000000 { no-map; reg = <0 0xd2000000 0 0x1000000>; status = "disabled"; };
    pool { compatible = "shared-dma-pool"; reusable; size = <0 0x2000000>; alloc-ranges = <0 0 0 0xffffffff>; };
    cache@ff800000 { no-map; reg = <0 0xff800000 0 0x800000>; };
"""


def source(memory=MEMORY, reserved=RESERVED, splash=SPLASH, ramoops=RAMOOPS, extra=""):
    """What the boot loader hands over. Only the devices at the end are those of QEMU."""
    return f"""/dts-v1/;
/memreserve/ 0xc4700000 0x1000;
/ {{
    #address-cells = <2>; #size-cells = <2>;
    compatible = "xiaomi,madrid", "qcom,sm8975";
    interrupt-parent = <&gic>;
    memory {{ device_type = "memory"; reg = {memory}; }};
    memory@38000000 {{ device_type = "memory"; reg = <0 0x38000000 0 0x200000>; }};
    reserved-memory {{ #address-cells = <2>; #size-cells = <2>; ranges; {reserved} {splash} {ramoops} }};
    chosen {{ bootargs = "made.up=1"; }};
    psci {{ compatible = "arm,psci-1.0"; method = "smc"; }};
    firmware {{ qcom_scm {{ compatible = "qcom,scm"; qcom,dload-mode = <&tcsr {MARK - CONTROL:#x}>; }}; }};
    soc {{
        #address-cells = <2>; #size-cells = <2>; ranges;
        tcsr: syscon@3a70000 {{ compatible = "syscon"; reg = <0 {CONTROL:#x} 0 0x10000>; }};
        watchdog {{ compatible = "qcom,msm-watchdog"; reg = <0 {WATCHDOG:#x} 0 0x1000>; }};
    }};
    timer {{ compatible = "arm,armv8-timer"; interrupts = <1 13 0xff08 1 14 0xff08 1 11 0xff08 1 10 0xff08>; }};
    gic: interrupt-controller@8000000 {{
        compatible = "arm,gic-v3"; #interrupt-cells = <3>; interrupt-controller;
        reg = <0 0x8000000 0 0x10000 0 0x80a0000 0 0x200000>;
    }};
    {extra}
}};
"""


def plan(span, virtual_base, window=256 << 20, record=False):
    """The plan for tools/boot_layout.py that goes with source(). XNU gets the bank above 4 GiB. With record it starts
    from the file of Android."""
    ends = [0xc5000000, *([RECORD, TREE] if record else []), 0xd7800000]
    return {
        "kind": "synthetic", "source": "phone_board.py", "environment": "main", "sidecars": {},
        "kernel": {"source": "test", "base": (1 << 32) + virtual_base % (32 << 20), "size": span,
                   "virtual_base": virtual_base, "window_size": window},
        "framebuffer": {"source": "test", "base": SCREEN, "size": SCREEN_BYTES, "width": SIZE[0], "height": SIZE[1],
                        "stride": STRIDE, "format": "BGRX8888"},
        "firmware": [{"source": "test", "base": base, "size": end - base} for base, end in zip(ends[::2], ends[1::2])],
        **({"record": {"source": "test", "base": RECORD, "size": RECORD_BYTES}} if record else {}),
        "log": {"source": "test", "base": LOG, "size": LOG_BYTES},
        "dynamic": [{"source": "test", "request": "/reserved-memory/pool:size", "base": 0xc0000000, "size": 0x2000000,
                     "alignment": PAGE}]}


def layout(span, virtual_base, **options):
    """What tools/boot_layout.py makes of this machine: the report and the kernel.macho.adt."""
    return build(inventory(compile_tree(source())), plan(span, virtual_base, **options))


def compile_tree(text):
    return subprocess.run(["dtc", "-q", "-I", "dts", "-O", "dtb", "-"], input=text.encode(), capture_output=True,
                          check=True).stdout


def loader(image=LOAD, handed=0):
    """ldr x0, tree; ldr x4, image; ldr x1, record; br x4"""
    return struct.pack("<4I3Q", 0x58000080, 0x580000a4, 0x580000c1, 0xd61f0080, TREE, image, handed)


def monitor(image=LOAD, behavior=(), handed=0):
    """tests/phone_board/monitor.S, which starts the image below a stand-in for the secure firmware."""
    with tempfile.TemporaryDirectory() as folder:
        code = Path(folder) / "monitor"
        macros = {"IMAGE": image, "TREE": TREE, "MARK": MARK, "RECORD": handed} | dict.fromkeys(behavior, 1)
        subprocess.run(["clang", "--target=aarch64-none-elf", "-nostdlib", "-fuse-ld=lld", "-Wl,--oformat=binary",
                        *(f"-D{name}={value:#x}" for name, value in macros.items()),
                        Path(__file__).parent / "phone_board/monitor.S", "-o", code], check=True)
        return code.read_bytes()


class Phone(Machine):
    """A machine in which the image is already in memory. Use it in a with statement like Machine.

    By default it is like the phone: the image starts at EL1 below a secure firmware, which answers calls as monitor.S
    does. behavior names the macros there. Without secure there is none, and smc is no instruction. With level 2 the
    image starts at EL2, and QEMU is the secure firmware. It refuses all calls but PSCI. record is what Android leaves
    at RECORD, and handed the address that it gives to the image.
    """

    def __init__(self, image, tree=None, memory=MEMORY_MIB, cpu="cortex-a72", load=LOAD, level=1, secure=True,
                 behavior=(), mark=FULL_DUMP, record=b"", handed=None):
        found = shutil.which("qemu-system-aarch64")
        if not found:
            raise FileNotFoundError("qemu-system-aarch64 is not in PATH")
        secure = secure and level == 1
        handed = (RECORD if record else 0) if handed is None else handed
        self.parts = [(image, load), (compile_tree(source()) if tree is None else tree, TREE),
                      (struct.pack("<I", mark), MARK),
                      (monitor(load, behavior, handed) if secure else loader(load, handed), LOADER),
                      *([(record, RECORD)] if record else [])]
        self.last = b""
        self.base = [found, "-M", "virt,gic-version=3," + ("secure=on" if secure else f"virtualization={'on' if level == 2 else 'off'}"),
                     "-cpu", cpu, "-m", str(memory), "-nodefaults", "-nic", "none", "-action", "reboot=shutdown,shutdown=pause"]

    def __enter__(self):
        self.inputs = tempfile.TemporaryDirectory()
        self.command = list(self.base)
        for number, (data, address) in enumerate(self.parts):
            path = Path(self.inputs.name) / str(number)
            path.write_bytes(data)
            start = ",cpu-num=0" if address == LOADER else ""
            self.command += ["-device", f"loader,file={path},addr={address:#x},force-raw=on{start}"]
        return super().__enter__()

    def __exit__(self, *rest):
        super().__exit__(*rest)
        self.inputs.cleanup()

    def memory(self, address, size):
        path = Path(self.folder.name) / "memory"
        self.ask("pmemsave", val=address, size=size, filename=str(path))
        return path.read_bytes()

    def log(self, whole=True):
        try:
            data = self.memory(LOG, LOG_BYTES)
            self.last = unroll(data)[0] if data[:4] == b"DBGC" else b""
        except Stopped:
            pass   # QEMU has ended, and with it the memory
        # A kernel has its own serial port.
        port = self.serial.read_bytes() if self.serial.exists() else b""
        return "\n".join(line for data in (self.last, port) for line in clean(data if whole else complete(data)))

    def watchdog(self):
        """The seconds until the restart that the firmware asked for, or None if the watchdog is off."""
        clear, enable, _, bark, bite = struct.unpack("<5I", self.memory(WATCHDOG + 4, 20))
        return bite / WATCHDOG_HZ if (clear, enable, bark) == (1, 1, bite) else None

    def mark(self):
        """What the boot programs would find after a restart that keeps the memory, and what it was when the stage for
        debugging was turned off."""
        return struct.unpack("<2I", self.memory(MARK, 8))

    def picture(self):
        """Width, height and the RGB bytes of the picture in memory."""
        width, height = SIZE
        data = self.memory(SCREEN, STRIDE * height)
        pixels = bytearray(3 * width * height)
        for channel in range(3):
            pixels[channel::3] = data[2 - channel::4]
        return width, height, bytes(pixels)

    def end(self, seconds=30):
        """Wait until the machine switches itself off. Its memory stays readable."""
        deadline = time.monotonic() + seconds
        while self.reason is None:
            if time.monotonic() > deadline:
                raise Stopped(f"the machine still runs\n{self.log()[-3000:]}")
            time.sleep(0.1)
        return self.reason
