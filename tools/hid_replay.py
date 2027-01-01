# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Known display targets and controller-grid inputs for the host HID test."""
import struct


def sequence():
    """Complete active slots in display pixels. Both panels reuse the same IDs."""
    yield 1, {7: (96, 160)}
    yield 2, {7: (39, 59)}
    yield 1, {7: (1111, 160), 1: (604, 1312)}
    yield 2, {7: (556, 59), 1: (298, 488)}
    yield 1, {1: (604, 2463)}
    yield 2, {7: (556, 916)}
    yield 1, {}
    yield 2, {}
    # A second empty frame advances time without emitting a report.
    yield 2, {}
    yield 1, {i: (1207 - 101*i, 2623 - 173*i) for i in reversed(range(10))}
    yield 2, {i: (595 - 57*i, 975 - 103*i) for i in reversed(range(10))}
    yield 1, {0: (0, 0), 9: (1207, 2623)}
    yield 2, {0: (0, 0), 9: (595, 975)}
    yield 2, {}
    yield 1, {}


def grid(connector, rotation, x, y):
    # Apply the inverse mapping only to the inputs. Expected HID coordinates
    # come directly from the targets and never pass through the transform.
    if connector == 1:
        return x, y
    if rotation == 90:
        return y, 595 - x
    if rotation == 270:
        return 975 - y, x
    raise ValueError("unsupported rear rotation")


def packet(previous, active):
    positions = previous | active
    if not positions:
        return b""
    data = bytearray(62)
    data[0], data[-1] = 1, len(positions)
    for i, slot in enumerate(sorted(positions)):
        struct.pack_into("<BBHH", data, 1 + 6*i, slot in active, slot, *positions[slot])
    return bytes(data)
