# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""tools/sysctls.py on made-up kernels."""
from contextlib import redirect_stderr, redirect_stdout
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

from prelink_fixture import NATIVE, P, header, segment
import sysctls as tool

ROOTS = 0x2000   # of the list that holds "security" and the like, as an offset in the data
SIGNED = 0x8012 << 48


def kernel(rows, base=NATIVE, size=P):
    """A collection with one segment of data. Rows are (name, its list, its own list or None, kind)."""
    names, data = bytearray(b"\0"), bytearray(size)
    for at, (name, parent, children, kind) in enumerate(rows):
        pointers = [SIGNED | P + offset for offset in (parent, children or 0)]
        tool.OID.pack_into(data, 80 * at, pointers[0], 0, -1, kind, pointers[1], 0, 0x100 + len(names), 0, 0, 0, 1, 0)
        names += name + b"\0"
    text = header(12, [segment("__TEXT", base, 0, P), segment("__DATA_CONST", base, P, size)])
    return text.ljust(0x100, b"\0") + bytes(names).ljust(P - 0x100, b"\0") + bytes(data)


NODE, NUMBER = 0xc0400001, 0x80e00002
ROWS = [(b"security", ROOTS, ROOTS + 8, NODE), (b"mac", ROOTS + 8, ROOTS + 16, NODE), (b"old", ROOTS + 16, None, NUMBER),
        (b"lockdown_mode_state_public", ROOTS + 16, None, NUMBER)]


class Sysctls(unittest.TestCase):
    def test_names(self):
        """The name of a sysctl has those of the nodes above it, wherever the kernel is."""
        want = {"security", "security.mac", "security.mac.old", *tool.NEEDED}
        for base in NATIVE, NATIVE + 4 * P:
            self.assertEqual(tool.sysctls(kernel(ROWS, base)), want)
        # A list that no node has, and nodes that are each other's parent
        self.assertEqual(tool.sysctls(kernel(ROWS[2:3])), {"old"})
        ring = [(b"a", ROOTS, ROOTS + 8, NODE), (b"b", ROOTS + 8, ROOTS, NODE)]
        self.assertEqual(len(tool.sysctls(kernel(ring))), 2)

    def test_others(self):
        """Other data is no sysctl, and the last one can end with the segment."""
        for kind in (0x80a00002, NUMBER & ~0xf, NUMBER | 0xf):      # of an older layout, without and with a wrong type
            self.assertEqual(tool.sysctls(kernel([(b"old", ROOTS, None, kind)])), set())
        self.assertEqual(tool.sysctls(kernel([(b"two words", ROOTS, None, NUMBER)])), set())
        data = bytearray(kernel(ROWS))
        last = len(data) - tool.OID.size
        data[last:] = data[P + 160:P + 240]
        self.assertEqual(len(tool.sysctls(bytes(data))), 4)
        data[P + 80 * 3 + 72] = 2                                   # another version
        self.assertEqual(len(tool.sysctls(bytes(data))), 3)

    def run_tool(self, *kernels):
        with tempfile.TemporaryDirectory() as folder:
            paths = [Path(folder) / str(number) for number in range(len(kernels))]
            for path, data in zip(paths, kernels):
                path.write_bytes(data)
            out, error = io.StringIO(), io.StringIO()
            with mock.patch.object(sys, "argv", ["sysctls.py", *map(str, paths)]), redirect_stdout(out), \
                    redirect_stderr(error):
                try:
                    status = tool.main()
                except SystemExit as end:
                    status = end.code
            return status, out.getvalue().split(), error.getvalue()

    def test_missing(self):
        status, missing, text = self.run_tool(kernel(ROWS), kernel(ROWS[:3]))
        self.assertEqual((status, missing), (1, [*tool.NEEDED]), text)
        self.assertIn("4 in the kernel of iOS, 3 in this one, 1 missing", text)
        self.assertIn("programs abort without security.mac.lockdown_mode_state_public", text)
        # What only one of the programs asks for is listed, but is no failure.
        status, missing, _ = self.run_tool(kernel(ROWS), kernel(ROWS[:2] + ROWS[3:]))
        self.assertEqual((status, missing), (0, ["security.mac.old"]))
        self.assertEqual(self.run_tool(kernel(ROWS), kernel(ROWS))[:2], (0, []))

    def test_refused(self):
        for bad in b"", b"no kernel", kernel([]):
            status, _, text = self.run_tool(kernel(ROWS), bad)
            self.assertEqual(status, 2, text)


if __name__ == "__main__":
    unittest.main()
