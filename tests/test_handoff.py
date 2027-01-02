# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""B1: an independent ARM64 guest, booted by the Madrid UEFI in QEMU. No XNU or phone inputs."""
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
import time
import unittest

from sequence import not_in_path
from test_firmware import CONFIG, FIRMWARE, MENU, REFUSED, Machine, volume
from boot_layout import PAGE, Region, generate_adt, read_adt, up
from boot_log import boots
from kernel_boot import adt as virtual_adt, cpu
from qemu import MEMORY_MIB

SOURCE = Path(__file__).resolve().with_name("handoff")
VM, SPAN, WINDOW = 0xfffffff000000000, 1 << 20, 256 << 20
LD = shutil.which("ld.lld")
MISSING = not_in_path("ld.lld", "qemu-system-aarch64")
# The guest takes the physical timer on the GICv2 and, as ArmCpu of UniXNU, the virtual one on the GICv3.
TIMER = {2: "B1: TIMER IRQ OK", 3: "B1: TIMER IRQ 27 GICV3 OK"}
STOP = rf"B1: (?:PASS|FAIL (?:memory|framebuffer|timer or translation|unexpected exception)|REJECT command)|{REFUSED}|EBS FAIL"


def processor(gic):
    """The GICv3 comes with the clock of the virtual board, which is that of the phone. B1 keeps the one of QEMU.
    A72 lacks the 16 KiB granule."""
    return cpu(virtual_adt()) if gic == 3 else "max"


def guest(out, *flags):
    objects = []
    for name in ("Start.S", "Guest.c", "Mmu.c", "Vectors.S"):
        obj = out / (name + ".o")
        subprocess.run(["clang", "--target=aarch64-none-elf", "-mgeneral-regs-only", "-mstrict-align",
                        "-ffreestanding", "-fno-stack-protector", "-fpie", "-O2", "-Wall", "-Wextra", "-Werror",
                        *flags, "-c", SOURCE / name, "-o", obj], check=True)
        objects.append(obj)
    binary = out / "guest.bin"
    subprocess.run([LD, "-T", SOURCE / "guest.ld", "--oformat=binary", *objects, "-o", binary], check=True)
    return binary.read_bytes()


def executable(code):
    # One LC_SEGMENT_64, followed by LC_UNIXTHREAD with an ARM_THREAD_STATE64 entry PC.
    header = struct.pack("<8I", 0xfeedfacf, 0x100000c, 0, 2, 2, 72 + 288, 0, 0)
    segment = struct.pack("<II16s4Q4I", 0x19, 72, b"__TEXT", VM, SPAN, PAGE, len(code), 5, 5, 0, 0)
    thread = struct.pack("<4I256xQ8x", 5, 288, 6, 68, VM)
    return (header + segment + thread).ljust(PAGE, b"\0") + code


def adt():
    # Let DarwinBoot allocate the actual window. Only the virtual machine's DRAM is known beforehand.
    dram = Region("QEMU virt", "dram", 0x40000000, MEMORY_MIB << 20)
    window = Region("B1", "guest", 0, WINDOW)
    return generate_adt(dram, window, {"environment": "main", "sidecars": {}})


class Payload(unittest.TestCase):
    @unittest.skipUnless(LD or FIRMWARE, "ld.lld is not installed")
    def test_macho(self):
        with tempfile.TemporaryDirectory() as folder:
            code = guest(Path(folder))
        data = executable(code)
        self.assertTrue(0 < len(code) < SPAN - (64 << 10))
        self.assertEqual(struct.unpack_from("<4Q", data, 32 + 24), (VM, SPAN, PAGE, len(code)))
        self.assertEqual(struct.unpack_from("<Q", data, 32 + 72 + 272), (VM,))
        self.assertEqual(data[PAGE:], code)
        self.assertEqual(read_adt(adt())["/chosen"]["dram-size"], struct.pack("<Q", MEMORY_MIB << 20))

    @unittest.skipIf(MISSING, f"missing: {', '.join(MISSING)}")
    def test_synthetic_arguments(self):
        # Run without UEFI so we can feed the guest faults that the real loader would never produce.
        base, fb = 0x48000000, 0x70000000
        args = base + SPAN
        tree = adt()
        page = bytearray(PAGE)
        struct.pack_into("<II4Q6Q", page, 0, 0x20002, 0, VM, base, WINDOW, up(args + PAGE + len(tree)),
                         fb, 1, 4096, 1024, 768, 32)
        struct.pack_into("<QI10s", page, 96, VM + SPAN + PAGE, len(tree), b"madrid-b1")
        struct.pack_into("<Q", page, 0x478, WINDOW)
        # movz x0, #hi16(args), lsl #16; b _start
        entry = struct.pack("<II", 0xd2a00000 | (args >> 16) << 5, 0x14000001)
        green = fb + 4096 * (768 - 48) + 4 * (1024 - 120)
        with tempfile.TemporaryDirectory() as folder:
            binary = Path(folder) / "direct.bin"
            data = entry + guest(Path(folder)).ljust(SPAN, b"\0")
            for gic, offset, expected in ((2, 96, "FAIL memory"), (2, 56, "FAIL framebuffer"),
                                          (2, 108, "REJECT command"), (2, None, "PASS"), (3, None, "PASS")):
                with self.subTest(expected=expected, gic=gic):
                    altered = page.copy()
                    if offset is not None:
                        altered[offset] ^= 1
                    binary.write_bytes(data + altered + tree)
                    machine = Machine(None, cpu=processor(gic), gic=gic)
                    path = str(binary).replace(",", ",,")
                    machine.command += ["-device", f"loader,file={path},addr={base - 8:#x},cpu-num=0,force-raw=on",
                                        "-device", f"loader,addr={green:#x},data=0xff00ff00,data-len=4"]
                    with machine:
                        self.assertIn("B1: " + expected, machine.wait(STOP, seconds=10))
                        if offset is None:
                            self.assertIn(TIMER[gic], machine.log().splitlines())


@unittest.skipUnless(FIRMWARE, "MDR_FIRMWARE is not set")
class Handoff(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as folder:
            cls.kernel = executable(guest(Path(folder)))
        cls.tree = adt()

    def machine(self, command="madrid-b1", tree=None, gic=2, timeout=1):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        folder = Path(scratch.name)
        root = folder / "payload/EFI/UniXNU"
        (root / "Payloads").mkdir(parents=True)
        config = CONFIG.format(timeout=timeout, default="ios").replace('type = "xnu"', f'type = "xnu"\nargs = "{command}"')
        (root / "unixnu.toml").write_text(config, "ascii")
        (root / "Payloads/kernel.macho").write_bytes(self.kernel)
        (root / "Payloads/kernel.macho.adt").write_bytes(self.tree if tree is None else tree)
        disk = volume(folder / "payload", folder / "payload.img")
        # ramfb gives DarwinBoot a linear GOP buffer.
        return Machine(FIRMWARE, initrd=disk, cpu=processor(gic), gic=gic)

    def test_handoff(self):
        self.handoff(2, self.tree)

    def test_handoff_gicv3(self):
        """The machine and the device tree that XNU will get, see docs/virtual-board.md."""
        self.handoff(3, virtual_adt(window=WINDOW))

    def test_countdown(self):
        """The firmware measures time with the clock of the virtual board. At another rate than the real one the
        countdown would take a part or a multiple of this."""
        with self.machine(tree=virtual_adt(window=WINDOW), gic=3, timeout=4) as machine:
            self.assertIn("timeout 4000 ms", machine.wait(MENU))
            start = time.monotonic()
            machine.wait("UNIXNU: boot: entry 'ios'")
            self.assertTrue(3.5 < time.monotonic() - start < 8, time.monotonic() - start)

    def handoff(self, gic, tree):
        with self.machine(tree=tree, gic=gic) as machine:
            line = machine.wait(STOP)
            log = machine.log()
            self.assertIn("B1: PASS", line, log[-3000:])
            self.assertEqual([item.stage for item in boots(log.splitlines())], ["handoff"])
            lines = [row for row in log.splitlines() if row.startswith("B1: ")]
            self.assertEqual([row.split()[1] for row in lines], ["ENTRY", "MEMORY", "VIDEO", "MMU", "TIMER", "PASS"])
            self.assertEqual(lines[3:5], ["B1: MMU 16K OK", TIMER[gic]])
            base, size, top, length = (int(field, 16) for field in lines[1].split()[2:])
            fb, row, width, height = (int(field, 16) for field in lines[2].split()[2:])
            start = base + SPAN + PAGE
            self.assertEqual((size, top, length), (WINDOW, up(start + len(tree)), len(tree)))
            self.assertTrue(0x40000000 <= base <= 0x40000000 + (MEMORY_MIB << 20) - size)
            self.assertGreaterEqual(row, width * 4)
            self.assertTrue(fb + row * height <= base or fb >= base + size)
            saved = Path(machine.folder.name) / "handoff.bin"
            machine.ask("pmemsave", val=base + SPAN, size=PAGE + length, filename=str(saved))
            data = saved.read_bytes()
            self.assertEqual(struct.unpack_from("<4Q", data, 8), (VM, base, size, top))
            self.assertEqual(struct.unpack_from("<6Q", data, 40), (fb, 1, row, width, height, 32))
            self.assertEqual(data[PAGE:], tree)
            w, h, pixels = machine.picture()
            self.assertEqual((w, h), (width, height))
            for y in range(8):
                self.assertEqual(pixels[3 * w * y:3 * w * y + 24], bytes.fromhex("2164c8") * 8)
            print("\n".join(lines), flush=True)

    def test_wrong_command_stops_in_guest(self):
        with self.machine(command="madrid-b1-wrong") as machine:
            self.assertIn("B1: REJECT command", machine.wait(STOP))
            self.assertNotRegex(machine.log(), "B1: (MEMORY|VIDEO|MMU|TIMER|PASS)")

    def test_truncated_tree_stays_in_firmware(self):
        with self.machine(tree=self.tree[:-1]) as machine:
            self.assertRegex(machine.wait(STOP), REFUSED)
            machine.wait(MENU, count=2)
            self.assertNotRegex(machine.log(), r"B1: |exiting boot services")


if __name__ == "__main__":
    unittest.main()
