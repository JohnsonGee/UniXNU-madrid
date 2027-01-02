# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Play pulses on a simulated haptic motor."""
import unittest

from sequence import Sequence


class Haptic(Sequence):
    def test_simulated_motor(self):
        runs, failures = self.simulate("haptic")
        # Every access of a start, two pulses, a cancelled pulse and a stop was damaged once, in two ways.
        self.assertGreater(runs, 1000)
        self.assertGreater(failures, runs // 4)


if __name__ == "__main__":
    unittest.main()
