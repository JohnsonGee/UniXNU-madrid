# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Disks for QEMU whose power can be cut. Every write and flush is noted in one list over all disks, in the order in
which the machine got its answers, so the contents after a loss of power at any time can be made from it.

Each disk keeps writes in a cache of its own, as the units of a phone do. Only a flush of the same disk, or a write that
is durable by itself, makes them certain. tools/install_power.py uses this. QEMU talks to it with the protocol of NBD
(https://github.com/NetworkBlockDevice/nbd/blob/master/doc/proto.md), of which only this little is here.
"""
import os
import socket
import struct
import threading
from typing import NamedTuple

BLOCK = 4096
ZERO = bytes(BLOCK)
MAGIC, REPLY = 0x49484156454F5054, 0x3e889045565a9
OPTION_GO, OPTION_ABORT, ANSWER, INFO = 7, 2, 1, 3
UNSUPPORTED = 1 << 31 | 1
READ, WRITE, CLOSE, FLUSH = range(4)
HAS_FLAGS, SEND_FLUSH, SEND_FUA = 1, 4, 8
EIO = 5


class Entry(NamedTuple):
    disk: int
    first: int
    data: bytes                             # empty for a flush
    durable: bool


class Media:
    """The contents of one disk, which can be read and written like a bytearray"""

    def __init__(self, disks, number):
        self.disks, self.number = disks, number

    def __len__(self):
        return self.disks.sizes[self.number]

    def __getitem__(self, place):
        first, out = place.start // BLOCK, bytearray()
        for block in range(first, -(-place.stop // BLOCK)):
            out += self.disks.blocks.get((self.number, block), ZERO)
        return bytes(out[place.start - first * BLOCK:place.stop - first * BLOCK])

    def __setitem__(self, place, data):
        if place.start % BLOCK or len(data) % BLOCK or place.stop - place.start != len(data):
            raise ValueError("only whole blocks")
        for at in range(0, len(data), BLOCK):
            self.disks.blocks[self.number, (place.start + at) // BLOCK] = bytes(data[at:at + BLOCK])


class Disks:
    """Empty disks by number. blocks has everything that was written, and can be set to other contents while the
    machine does not use the disks."""

    def __init__(self, sizes, path):
        self.sizes, self.path, self.blocks, self.log = sizes, str(path), {}, []
        self.lock, self.broken = threading.Lock(), None
        self.socket = socket.socket(socket.AF_UNIX)
        self.socket.bind(self.path)
        self.socket.listen()
        threading.Thread(target=self._accept, daemon=True).start()

    def media(self):
        """What the tests of package/links take for a device"""
        return {number: (Media(self, number), BLOCK) for number in self.sizes}

    def fail(self, disk, blocks, skip, forever):
        """After so many writes of the blocks refuse all others, or only the next one. The kernel gives a write that
        failed again some times, so it is refused until another block is written."""
        self.broken = [disk, blocks, skip, None if forever else -1]

    def close(self):
        self.socket.close()
        os.unlink(self.path)

    def _accept(self):
        while True:
            try:
                peer, _ = self.socket.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(peer,), daemon=True).start()

    def _serve(self, peer):
        def take(size):
            out = bytearray()
            while len(out) < size:
                part = peer.recv(size - len(out))
                if not part:
                    raise EOFError
                out += part
            return bytes(out)
        try:
            number = self._greet(peer, take)
            while number is not None:
                magic, flags, kind, handle, at, size = struct.unpack(">IHHQQI", take(28))
                if magic != 0x25609513 or kind == CLOSE:
                    break
                data = take(size) if kind == WRITE else b""
                error, out = self._request(number, kind, at, size, data, bool(flags & 1))
                peer.sendall(struct.pack(">IIQ", 0x67446698, error, handle) + out)
        except (EOFError, OSError):
            pass
        finally:
            peer.close()

    def _greet(self, peer, take):
        """Agree on one disk, whose name is its number."""
        peer.sendall(struct.pack(">8sQH", b"NBDMAGIC", MAGIC, 1))
        take(4)
        while True:
            _, option, size = struct.unpack(">QII", take(16))
            data = take(size)

            def answer(kind, body=b""):
                peer.sendall(struct.pack(">QIII", REPLY, option, kind, len(body)) + body)
            if option == OPTION_ABORT:
                answer(ANSWER)
                return None
            if option != OPTION_GO:
                answer(UNSUPPORTED)
                continue
            number = int(data[4:4 + struct.unpack_from(">I", data)[0]])
            answer(INFO, struct.pack(">HQH", 0, self.sizes[number], HAS_FLAGS | SEND_FLUSH | SEND_FUA))
            answer(INFO, struct.pack(">HIII", 3, 1, BLOCK, 32 << 20))
            answer(ANSWER)
            return number

    def _request(self, number, kind, at, size, data, durable):
        with self.lock:
            media = Media(self, number)
            if kind == READ:
                return 0, media[at:at + size]
            if kind == WRITE:
                if self._breaks(number, at // BLOCK):
                    return EIO, b""
                media[at:at + size] = data
            self.log.append(Entry(number, at // BLOCK, data, durable))
            return 0, b""

    def _breaks(self, number, block):
        if not self.broken or number != self.broken[0] or block not in self.broken[1]:
            return False
        _, _, skip, bad = self.broken
        if skip:
            self.broken[2] -= 1
            return False
        if bad == -1:
            self.broken[3] = bad = block
        if bad in (None, block):
            return True
        self.broken = None
        return False


def cut(log, point, chance, share):
    """The blocks that changed if the power goes while request number point runs.

    Of each block that no flush made certain the disk may have any version, or the one before. share says how many
    blocks are new."""
    certain, open_ = {}, {}
    for entry in log[:point]:
        cache = open_.setdefault(entry.disk, {})
        if not entry.data:
            certain.update(((entry.disk, block), versions[-1]) for block, versions in cache.items())
            cache.clear()
        for at in range(0, len(entry.data), BLOCK):
            block, data = entry.first + at // BLOCK, entry.data[at:at + BLOCK]
            if entry.durable:
                certain[entry.disk, block] = data
                cache.pop(block, None)
            else:
                cache.setdefault(block, []).append(data)
    if point < len(log):
        entry = log[point]
        for at in range(0, len(entry.data), BLOCK):
            open_.setdefault(entry.disk, {}).setdefault(entry.first + at // BLOCK, []).append(entry.data[at:at + BLOCK])
    for disk, cache in open_.items():
        for block, versions in cache.items():
            if chance.random() < share:
                certain[disk, block] = chance.choice(versions) if share < 1 else versions[-1]
    return certain
