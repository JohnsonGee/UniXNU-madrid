# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Run the vendor's charging modules in the objects of the iOS kernel in an AArch64 emulator.

Time is virtual. It stands still while code runs and jumps to the next deadline when every thread waits, so hours of
charging take seconds. Exactly one thread runs until it waits, as charging/linux/LinuxPort.h promises.
"""
from collections import deque
from pathlib import Path
import struct
import sys

import unicorn
from unicorn import arm64_const as a64

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
from install_modules import Kernel

CALLS = ("time", "clock", "alloc", "free", "thread", "self", "wait", "wake", "delay", "log", "stop", "i2c", "glink",
         "gpio", "irq", "adc", "changed", "exit", "listed")
BASE, HEAP, STACKS = 0x40000000, 0x50000000, 0x70000000
HEAP_BYTES, STACK, MAX_THREADS = 64 << 20, 16 << 10, 64
FOREVER = (1 << 64) - 1
EPOCH = 1_800_000_000 * 10**9
MSEC, SEC = 10**6, 10**9


def rebases(raw, segments):
    """Yield the address of every pointer that moves with the image."""
    at, command = 32, 0
    while command & 0x7FFFFFFF != 0x22:  # LC_DYLD_INFO
        command, size = struct.unpack_from("<2I", raw, at)
        start, length = struct.unpack_from("<2I", raw, at + 8)
        at += size
    at, end, address = start, start + length, 0

    def number():
        nonlocal at
        value = shift = 0
        while True:
            byte = raw[at]
            at += 1
            value |= (byte & 127) << shift
            shift += 7
            if byte < 128:
                return value

    while at < end:
        operation, small = raw[at] & 0xF0, raw[at] & 15
        at += 1
        if operation == 0x00:
            return
        elif operation == 0x20:
            address = segments[small][0] + number()
        elif operation == 0x30:
            address += number()
        elif operation == 0x40:
            address += small * 8
        elif operation != 0x10:
            times = small if operation == 0x50 else number() if operation in (0x60, 0x80) else 1
            skip = number() if operation in (0x70, 0x80) else 0
            for _ in range(times):
                yield address
                address += 8 + skip


class Stopped(Exception):
    """The emulated code has detected an error or faulted."""


class Thread:
    def __init__(self, number, entry, argument):
        self.number, self.entry, self.argument = number, entry, argument
        self.context = self.channel = self.result = None
        self.deadline = FOREVER
        self.done = False
        self.value = 0


class Machine:
    def __init__(self, image, plant, log=None):
        self.plant, self.log = plant, log
        self.uc = uc = unicorn.Uc(unicorn.UC_ARCH_ARM64, unicorn.UC_MODE_ARM)
        uc.ctl_set_cpu_model(a64.UC_CPU_ARM64_MAX)
        self.load(image)
        uc.mem_map(HEAP, HEAP_BYTES)
        uc.mem_map(STACKS, (STACK + 0x1000) * MAX_THREADS + 0x1000 & ~0xfff)
        self.now = 0
        self.heap_next, self.heap_free, self.heap_live = HEAP, {}, {}
        self.threads, self.ready, self.running, self.stacks = {}, deque(), None, []
        self.count = self.stack_count = 0
        self.leave = self.fault = None
        self.deepest = 0, ""
        self.listing = []
        uc.hook_add(unicorn.UC_HOOK_INTR, self.trap)
        uc.hook_add(unicorn.UC_HOOK_MEM_INVALID, self.invalid)
        plant.attach(self)

    def load(self, image):
        """Map a Mach-O and slide it, as the boot loader does with the kernel."""
        raw = image.read_bytes()
        kernel = Kernel(raw)
        for address, size, offset, stored in kernel.segments:
            if size:
                self.uc.mem_map(BASE + address, size + 0xfff & ~0xfff)
                self.uc.mem_write(BASE + address, raw[offset:offset + stored])
        for address in rebases(raw, kernel.segments):
            value, = struct.unpack("<Q", self.read(BASE + address, 8))
            self.write(BASE + address, struct.pack("<Q", value + BASE))
        self.symbols = {name.removeprefix("_"): BASE + value for name, value in kernel.symbols.items()}
        self.ordered = sorted((v, k) for k, v in self.symbols.items())

    # Access to the memory of the guest

    def read(self, address, size):
        return bytes(self.uc.mem_read(address, size)) if size else b""

    def write(self, address, data):
        if data:
            self.uc.mem_write(address, bytes(data))

    def text(self, address, limit=4096):
        out = bytearray()
        while len(out) < limit:
            c = self.read(address + len(out), 1)
            if c == b"\0":
                break
            out += c
        return out.decode("latin1")

    def where(self, address):
        best = max((row for row in self.ordered if row[0] <= address), default=(0, "?"))
        return f"{best[1]}+{address - best[0]:#x}"

    def registers(self, count):
        return [self.uc.reg_read(a64.UC_ARM64_REG_X0 + i) for i in range(count)]

    def backtrace(self):
        out = [self.where(self.uc.reg_read(a64.UC_ARM64_REG_PC)), self.where(self.uc.reg_read(a64.UC_ARM64_REG_LR))]
        frame = self.uc.reg_read(a64.UC_ARM64_REG_FP)
        for _ in range(24):
            if not STACKS <= frame < STACKS + (STACK + 0x1000) * MAX_THREADS:
                break
            frame, back = struct.unpack("<QQ", self.read(frame, 16))
            if not back:
                break
            out.append(self.where(back & (1 << 48) - 1))
        return "\n  ".join(out)

    def fail(self, reason):
        self.fault = f"{reason} at {self.now / SEC:.3f} s\n  {self.backtrace()}"
        self.leave = "fault"
        self.uc.emu_stop()

    def invalid(self, uc, access, address, size, value, _):
        self.fail(f"bad access {access} to {address:#x}")
        return False

    # Memory with freed blocks that fault loudly

    def allocate(self, size):
        size = size + 15 & ~15
        free = self.heap_free.get(size)
        if free and len(free) > 16:
            address = free.popleft()
        else:
            address, self.heap_next = self.heap_next, self.heap_next + size + 16
            if self.heap_next > HEAP + HEAP_BYTES:
                return 0
        self.heap_live[address] = size
        self.write(address, bytes(size))
        return address

    def release(self, address, size):
        size = size + 15 & ~15
        if self.heap_live.pop(address, None) != size:
            return self.fail(f"bad free of {address:#x}")
        self.write(address, b"\xdd" * size)
        self.heap_free.setdefault(size, deque()).append(address)

    # Threads

    def spawn(self, entry, argument, *more):
        self.count += 1
        t = Thread(self.count, entry, argument)
        if not self.stacks:
            if self.stack_count == MAX_THREADS:
                raise Stopped("too many threads")
            # The gap below every stack is never written.
            self.stacks.append(STACKS + 0x1000 + (STACK + 0x1000) * self.stack_count)
            self.stack_count += 1
        t.stack = self.stacks.pop()
        self.write(t.stack, b"\xa5" * STACK)
        t.arguments = (argument, *more)
        t.memory = None
        self.threads[t.number] = t
        self.ready.append(t)
        return t

    def wake(self, channel):
        for t in self.threads.values():
            if t.channel == channel:
                t.channel, t.result = None, 1
                t.deadline = FOREVER
                self.ready.append(t)

    def run_one(self, t):
        uc = self.uc
        if t.context is None:
            for i in range(31):
                uc.reg_write(a64.UC_ARM64_REG_X0 + i if i < 29 else
                             (a64.UC_ARM64_REG_X29, a64.UC_ARM64_REG_X30)[i - 29], 0)
            for i, value in enumerate(t.arguments):
                uc.reg_write(a64.UC_ARM64_REG_X0 + i, value & FOREVER)
            uc.reg_write(a64.UC_ARM64_REG_SP, t.stack + STACK)
            uc.reg_write(a64.UC_ARM64_REG_X30, self.symbols["linux_port_exit"])
            pc = t.entry
        else:
            uc.context_restore(t.context)
            if t.result is not None:
                uc.reg_write(a64.UC_ARM64_REG_X0, t.result)
            pc = uc.reg_read(a64.UC_ARM64_REG_PC)
        t.result = None
        self.running, self.leave, self.fault = t, None, None
        try:
            uc.emu_start(pc, 0xfffffffffffffff0)
        except unicorn.UcError as error:
            if not self.fault:
                self.fail(str(error))
        if self.fault:
            raise Stopped(self.fault)
        if self.leave == "exit":
            t.done = True
            t.value = uc.reg_read(a64.UC_ARM64_REG_X0)
            t.used = STACK - len(self.read(t.stack, STACK)) + len(self.read(t.stack, STACK).lstrip(b"\xa5"))
            del self.threads[t.number]
            self.stacks.append(t.stack)
            self.deepest = max(self.deepest, (t.used, self.where(t.entry)))
            if t.memory:
                self.release(*t.memory)
        elif self.leave == "wait":
            t.context = uc.context_save()
        else:
            raise Stopped(f"left without a reason\n  {self.backtrace()}")
        self.running = None

    def advance(self, until):
        """Run everything that is due up to this time."""
        budget = 2_000_000
        while True:
            while self.ready:
                budget -= 1
                if not budget:
                    raise Stopped("the modules never rest")
                self.run_one(self.ready.popleft())
            due = min((t.deadline for t in self.threads.values() if t.channel is not None), default=FOREVER)
            due = max(min(due, self.plant.next_event()), self.now)
            if due > until:
                self.now = max(self.now, until)
                return
            self.now = due
            self.plant.step(self.now)
            for t in list(self.threads.values()):
                if t.channel is not None and t.deadline <= self.now:
                    t.channel, t.result, t.deadline = None, 0, FOREVER
                    self.ready.append(t)

    def call(self, name, *arguments, patience=600 * SEC):
        """Call a function of the runtime on a thread of its own and wait for its return."""
        t = self.spawn(self.symbols[name], *(arguments or (0,)))
        limit = self.now + patience
        while not t.done:
            if self.now >= limit:
                raise Stopped(f"{name} did not return")
            self.advance(min(limit, self.now + MSEC))
        return t.value & 0xffffffff

    def call_signed(self, name, *arguments):
        value = self.call(name, *arguments)
        return value - (1 << 32) if value >> 31 else value

    def string(self, text):
        data = text.encode() + b"\0"
        address = self.allocate(len(data))
        self.write(address, data)
        return address

    # Traps of charging/linux/LinuxPort.h

    def trap(self, uc, number, _):
        if number != 2:
            pc = uc.reg_read(a64.UC_ARM64_REG_PC)
            return self.fail(f"exception {number}, instruction {self.read(pc, 4)[::-1].hex()}")
        pc = uc.reg_read(a64.UC_ARM64_REG_PC)
        word, = struct.unpack("<I", self.read(pc - 4, 4))
        result = getattr(self, "do_" + CALLS[word >> 5 & 0xffff])(*self.registers(6))
        if result is not None:
            uc.reg_write(a64.UC_ARM64_REG_X0, result & FOREVER)

    def do_time(self, *_):
        return self.now

    def do_clock(self, *_):
        return EPOCH + self.now

    def do_alloc(self, size, *_):
        return self.allocate(size)

    def do_free(self, address, size, *_):
        self.release(address, size)

    def do_thread(self, function, context, *_):
        self.spawn(self.symbols["linux_thread"], function, context)
        return 1

    def do_self(self, *_):
        return self.running.number << 4

    def do_wait(self, channel, deadline, *_):
        t = self.running
        t.channel, t.deadline = channel, deadline
        self.leave = "wait"
        self.uc.emu_stop()

    def do_wake(self, channel, *_):
        self.wake(channel)

    def do_delay(self, nanoseconds, *_):
        self.now += nanoseconds

    def do_log(self, text, length, *_):
        if self.log:
            self.log(self.now, self.read(text, length).decode("latin1").rstrip("\n"))

    def do_stop(self, reason, *_):
        self.fail(f"stopped: {self.text(reason)}")

    def do_i2c(self, bus, address, out, out_bytes, into, in_bytes):
        data = self.plant.i2c(bus, address & 0xff, self.read(out, out_bytes & 0xffffffff), in_bytes & 0xffffffff)
        if data is None:
            return -6
        self.write(into, data)
        return 0

    def do_glink(self, message, length, *_):
        return self.plant.glink(self.read(message, length))

    def do_gpio(self, controller, pin, request, *_):
        return self.plant.gpio(controller & 0xffffffff, pin & 0xffffffff, request & 0xffffffff)

    def do_irq(self, controller, pin, cookie, *_):
        self.plant.interrupts[controller & 0xffffffff, pin & 0xffffffff] = cookie
        return 1

    def do_adc(self, device, channel, value, *_):
        result = self.plant.adc(self.text(device), self.text(channel))
        if result is None:
            return -19
        self.write(value, struct.pack("<i", result))
        return 0

    def do_changed(self, supply, *_):
        self.plant.changed(self.text(supply))

    def do_exit(self, *_):
        self.leave = "exit"
        self.uc.emu_stop()

    def do_listed(self, _, kind, device, name, *__):
        self.listing.append((self.text(kind), self.text(device), self.text(name)))

    # What the host may do

    def start(self):
        return self.call("linux_start") & 1

    def receive(self, message):
        """Deliver a message of the charging firmware on a thread of its own."""
        address = self.allocate(len(message))
        self.write(address, message)
        self.spawn(self.symbols["linux_glink_receive"], address, len(message)).memory = address, len(message)

    def interrupt(self, controller, pin):
        cookie = self.plant.interrupts.get((controller, pin))
        if cookie:
            self.spawn(self.symbols["linux_irq"], cookie)

    def listed(self):
        self.listing = []
        self.call("linux_list", self.symbols["linux_port_listed"], 0)
        return self.listing

    def attribute(self, device, name):
        page = self.allocate(4096)
        length = self.call_signed("linux_attribute_read", self.string(device), self.string(name), page, 4096)
        return self.text(page) if length >= 0 else length

    def store(self, device, name, value):
        return self.call_signed("linux_attribute_write", self.string(device), self.string(name),
                                self.string(str(value)))

    def supply(self, name, number):
        at = self.allocate(16)
        result = self.call_signed("linux_supply_get", self.string(name), number, at)
        return struct.unpack("<i", self.read(at, 4))[0] if not result else None
