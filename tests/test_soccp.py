# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Run charging/SoccpLink.c and kits/ArtRemote against the shared memory and the other end that the
tests of the pinned UniXNU-sm8975-common simulate."""
import ctypes
from pathlib import Path
import struct
import sys
import tempfile
import unittest

from sequence import HOST_FLAGS, KITS, PACKAGE, SOC, WINDOWS, compile_all, shared_library

sys.path.insert(0, str(SOC / "tests"))
import remote
import test_glink as glink

HOST, SIGNAL, NAME = 19, 12 << 16, "PMIC_RTR_SOCCP_APPS"
ENODEV, EAGAIN, EINVAL = 19, 11, 22
READ = ctypes.CFUNCTYPE(ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32)
WRITE = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32)
PAUSE = ctypes.CFUNCTYPE(None, ctypes.c_void_p)
OPENED = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_bool)
RECEIVE = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32)


class Io(ctypes.Structure):
    _fields_ = [("context", ctypes.c_void_p), ("read32", READ), ("write32", WRITE), ("pause", PAUSE),
                ("polls", ctypes.c_uint32)]


class Owner(ctypes.Structure):
    _fields_ = [("memory", Io), ("locks", Io), ("ipcc", Io), ("memory_bytes", ctypes.c_uint32),
                ("opened", OPENED), ("receive", RECEIVE), ("context", ctypes.c_void_p)]


def firmware(device):
    """The other end as in the tests of the kit, but behind the partition and the signal of the SoCCP."""
    class Firmware(glink.End):
        def start(self, place=0):
            self.at = self.device.allocate(HOST, glink.IN, self.size)
            self.cursor(2, place)
            self.cursor(3, place)

        def lend(self, *sizes, first=1):
            self.say(glink.BUFFERS, 9, len(sizes), b"".join(struct.pack("<II", size, first + i)
                                                               for i, size in enumerate(sizes)))

        def message(self, buffer, data, *cuts):
            """One message in parts."""
            command, parts = glink.DATA, [*cuts, len(data)]
            for begin, end in zip([0, *parts], parts):
                self.say(command, 9, buffer, glink.chunk(end - begin, len(data) - end) + data[begin:end])
                command = glink.MORE
    end = Firmware(device, 0x800)
    device.controller.sent[SIGNAL] = end.signal
    return end


class Soccp(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(temp.cleanup)
        out = Path(temp.name)
        sources = [PACKAGE / "charging/SoccpLink.c",
                   *(KITS / f"ArtRemote/{name}.c" for name in ("Smem", "Ipcc", "Pipe", "Glink"))]
        cls.image = shared_library(out, "soccp", compile_all(sources, ["-O2", *HOST_FLAGS], out),
                                   [f"mdr_soccp_{name}" for name in ("open", "run", "send")])
        cls.lib = ctypes.CDLL(str(cls.image))
        cls.lib.mdr_soccp_open.restype = cls.lib.mdr_soccp_run.restype = ctypes.c_bool
        if WINDOWS:
            import _ctypes
            cls.addClassCleanup(_ctypes.FreeLibrary, cls.lib._handle)

    def attach(self, host=HOST):
        class Wide(remote.Device):
            size, extent = 0x20000, 0x6000
        self.device = device = Wide(hosts=((0, host),), items=512)
        # The boot firmware clears the memory.
        begin, end = device.place(host) + 0x20, device.place(host) + device.extent
        device.data[begin:end] = bytes(end - begin)
        self.end, self.errors, self.events = firmware(device), [], []
        self.state = (ctypes.c_uint64 * 1024)()  # larger than struct MdrSoccp

        def guard(function, default=None):
            def call(*arguments):
                try:
                    return function(*arguments)
                except Exception as error:  # ctypes would only print it
                    self.errors.append(error)
                    return default
            return call
        pause = PAUSE(guard(lambda _: device.tick()))

        def window(base):
            return Io(None, READ(guard(lambda _, at: device.read(base + at), 0)),
                      WRITE(guard(lambda _, at, value: device.write(base + at, value))), pause, 50)
        self.owner = Owner(window(0), window(remote.LOCKS), window(remote.CONTROLLER), device.size,
                           OPENED(guard(lambda _, up: self.events.append(up))),
                           RECEIVE(guard(lambda _, data, size: self.events.append(ctypes.string_at(data, size)))), None)
        return device, self.end

    def open(self):
        result = self.lib.mdr_soccp_open(self.state, ctypes.byref(self.owner))
        self.assertEqual(self.errors, [])
        return result

    def run_once(self):
        result = self.lib.mdr_soccp_run(self.state)
        self.assertEqual(self.errors, [])
        events, self.events = self.events, []
        return result, events

    def send(self, data):
        result = self.lib.mdr_soccp_send(self.state, data, len(data))
        self.assertEqual(self.errors, [])
        return result

    def connect(self, keep=1, lent=(0x400,) * 2):
        """The firmware greets, opens its channels and lends buffers, as after a start of the kernel."""
        _, end = self.attach()
        self.assertTrue(self.open())
        end.start()
        self.assertEqual(end.take(), [(glink.VERSION, 1, 1, b"")])
        end.say(glink.VERSION_SEEN, 1, keep)
        end.say(glink.VERSION, 1, keep)
        end.name(4, "PMIC_LOGS_SOCCP_APPS")
        end.name(9, NAME)
        self.assertEqual(self.run_once(), (True, []))
        self.assertEqual((self.send(b"early"), end.take()[-1]), (-ENODEV, (glink.OPEN, 1, 20, NAME.encode() + b"\0")))
        end.say(glink.OPEN_SEEN, 1)
        self.assertEqual(self.run_once(), (True, [True]))
        self.assertEqual(end.take(), glink.buffers(1, 1024, 5))
        if lent:
            end.lend(*lent)
            self.assertEqual(self.run_once(), (True, []))
        return end

    def test_open(self):
        self.attach()
        self.assertEqual(self.run_once(), (False, []))
        self.owner.receive = RECEIVE()
        self.assertFalse(self.open())
        # Without the partition of this processor nothing is written.
        device, end = self.attach(host=remote.ADSP)
        self.assertFalse(self.open())
        self.assertEqual((device.writes, end.signals, self.run_once()), (0, 0, (False, [])))
        self.attach()
        self.assertTrue(self.open())
        self.assertFalse(self.open())
        # The firmware is silent.
        self.assertEqual(self.run_once(), (True, []))

    def test_messages(self):
        end = self.connect()
        request = bytes(range(256)) + bytes(20)
        self.assertEqual(self.send(request), 0)
        self.assertEqual(end.take(), [(glink.DATA, 1, 1, glink.chunk(276, 0) + request)])
        for cuts in ((), (8, 64), (1, 2, 3)):
            end.message(3, request, *cuts)
            self.assertEqual(self.run_once(), (True, [request]))
            self.assertEqual(end.take(), [(glink.DONE_KEEP, 1, 3, b"")])
        end.message(1, b"first")
        end.message(2, b"second")
        self.assertEqual(self.run_once(), (True, [b"first", b"second"]))

    def test_buffers(self):
        end = self.connect(lent=(0x40, 0x400, 0x200))
        # The smallest that is large enough
        self.assertEqual([self.send(bytes(300)) for _ in range(3)], [0, 0, -EAGAIN])
        records = end.take()
        self.assertEqual([r[:3] for r in records], [(glink.DATA, 1, 3), (glink.DATA, 1, 2), (glink.WANT, 1, 300)])
        self.assertEqual((self.send(bytes(300)), end.take()), (-EAGAIN, []))
        # Refused, so it asks again.
        end.say(glink.GRANTED, 9, 0)
        self.run_once()
        self.assertEqual((self.send(bytes(300)), end.take()), (-EAGAIN, [(glink.WANT, 1, 300, b"")]))
        end.say(glink.DONE_KEEP, 9, 2)
        end.say(glink.DONE, 9, 3)
        self.run_once()
        self.assertEqual([self.send(bytes(300)) for _ in range(2)], [0, -EAGAIN])
        self.assertEqual(end.take()[0][:3], (glink.DATA, 1, 2))
        end.say(glink.GRANTED, 9, 1)
        end.lend(300, first=7)
        self.run_once()
        self.assertEqual((self.send(bytes(300)), end.take()[0][:3]), (0, (glink.DATA, 1, 7)))
        self.assertEqual([self.send(b"")] + [self.lib.mdr_soccp_send(self.state, bytes(513), 513)], [-EINVAL] * 2)
        # More than it can note
        end.lend(*[0x100] * 30, first=20)
        self.assertEqual(self.run_once(), (True, []))
        self.assertEqual([self.send(bytes(200)) for _ in range(20)].count(0), 13)

    def test_odd_parts(self):
        end = self.connect()
        end.say(glink.MORE, 9, 2, glink.chunk(4, 0) + b"lost")
        end.say(glink.DATA, 9, 1, glink.chunk(4, 4) + b"half")
        end.message(2, b"whole")
        end.say(glink.MORE, 9, 1, glink.chunk(4, 0) + b"late")
        self.assertEqual(self.run_once(), (True, [b"whole"]))
        end.message(1, bytes(1200), 600)
        self.assertEqual(self.run_once(), (True, []))
        end.message(1, bytes(1024), 600)
        self.assertEqual(self.run_once(), (True, [bytes(1024)]))

    def test_close(self):
        end = self.connect()
        end.say(glink.DATA, 9, 1, glink.chunk(4, 4) + b"half")
        end.say(glink.CLOSE, 9)
        self.assertEqual(self.run_once(), (True, [False]))
        self.assertEqual(self.send(b"closed"), -ENODEV)
        end.say(glink.CLOSE_SEEN, 1)
        end.take()
        end.name(9, NAME)
        end.say(glink.OPEN_SEEN, 1)
        self.assertEqual(self.run_once(), (True, [True]))
        # The buffers from before are gone.
        self.assertEqual(self.send(b"again"), -EAGAIN)
        end.cursor(3, 0x7ffffff8)
        self.assertEqual(self.run_once(), (False, [False]))
        self.assertEqual((self.run_once(), self.send(b"failed")), ((False, []), -ENODEV))

    def test_without_reuse(self):
        end = self.connect(keep=0)
        end.message(3, b"once")
        self.assertEqual(self.run_once(), (True, [b"once"]))
        self.assertEqual(end.take(), [(glink.DONE, 1, 3, b""), (glink.BUFFERS, 1, 1, struct.pack("<II", 1024, 3))])


if __name__ == "__main__":
    unittest.main()
