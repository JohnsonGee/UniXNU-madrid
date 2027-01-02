# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""The judgement of tools/stop_test.py with made-up logs. The tool itself needs the prelinked kernel, see iokit.yml."""
import struct
import unittest

import sequence   # finds the tools
import stop_test as tool
from boot_log import NAMES, boots, clean, unroll
from test_boot_log import EARLY, VERSION

AT = 0xfffffff007654320
STOPPED = f"MADRID: stopped: exception in the kernel, esr 0x0000000002000000, pc {AT:#x}, far 0x0000000000000000"
PANIC = f"panic(cpu 0 caller 0xfffffff007000000): Undefined kernel instruction: pc={AT:#x} instr=0x0"
SHORT = PANIC.replace("(cpu 0 caller 0xfffffff007000000)", "")      # before the serial port is there
LATE = "panic: preemption disable timeout exceeded: 48.78 ms >= 6.250 ms (start: 2170517506, end: 2171440615)"


def early(stage):
    """The log up to this stage."""
    rows = [line for _, lines in EARLY for line in lines] + [VERSION, "MdrPeripherals: made up"]
    stages = [name for name, _ in EARLY] + ["kernel", "board"]
    return rows[:stages.index(stage) + 1]


class StopTest(unittest.TestCase):
    def passes(self, case, lines, quiet=60):
        return bool(tool.expected(case, case.failure.format(at=AT))(lines, quiet))

    def test_cases(self):
        rows = tool.cases()
        self.assertEqual(len({case.name for case in rows}), len(rows))
        # Every stage of XNU is the last one somewhere.
        self.assertEqual({case.stage for case in rows}, set(NAMES[NAMES.index("XNU entry"):]))
        for case in rows:
            with self.subTest(case.name):
                self.assertLessEqual(len(case.before), tool.SIZE)
                good = early(case.stage) + [LATE if case.clock else
                                            {tool.EARLY: STOPPED, "": "", tool.PANIC: PANIC}[case.failure]]
                self.assertTrue(self.passes(case, good))
                if case.failure == tool.PANIC:
                    self.assertTrue(self.passes(case, good[:-1] + [SHORT]))
                # Another last stage, another reason or none, and a second start
                for other in {"XNU entry", "kernel", "board"} - {case.stage}:
                    self.assertFalse(self.passes(case, early(other) + good[-1:]))
                self.assertFalse(self.passes(case, good + good))
                self.assertFalse(self.passes(case, []))
                if case.failure:
                    self.assertFalse(self.passes(case, good[:-1]))
                    self.assertFalse(self.passes(case, good, quiet=1))      # The reason could still be incomplete.
                    wrong = SHORT if case.clock else good[-1].replace(f"{AT:#x}", f"{AT + 4:#x}")
                    self.assertFalse(self.passes(case, good[:-1] + [wrong]))
                else:
                    self.assertFalse(self.passes(case, good + [PANIC]))
                if case.function and not case.failure:
                    self.assertFalse(self.passes(case, good, quiet=5))      # a loop, or only slow

    def test_logs_before_the_start(self):
        before = {case.name: case.before for case in tool.cases()}
        text, whole = unroll(before["a log that is full"])
        self.assertTrue(whole)
        self.assertEqual(len(text), tool.ROOM)
        boot, = boots(clean(unroll(before["behind the log of a firmware"])[0]))
        self.assertEqual(boot.stage, "loader")
        self.assertFalse(unroll(before["a log with a wrong head"])[1])
        self.assertNotEqual(before["no log yet"][:4], struct.pack("<I", tool.MAGIC))

    def test_changed(self):
        data = bytes(range(32))
        self.assertEqual(tool.changed(data, 8, tool.LOOP), data[:8] + b"\0\0\0\x14" + data[12:])
        for offset in (2, 32, 30):
            with self.assertRaises(ValueError):
                tool.changed(data, offset, 0)


if __name__ == "__main__":
    unittest.main()
