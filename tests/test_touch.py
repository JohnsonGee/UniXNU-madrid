# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Run both touch controllers on the simulated board, from their supplies up to HID reports."""
import unittest

from sequence import Sequence


class Touch(Sequence):
    def test_power(self):
        runs, failures = self.simulate("touch_power")
        # Every access of a start and a stop was damaged once, in two ways, with
        # the other controller on and off.
        self.assertGreater(runs, 10000)
        self.assertGreater(failures, runs // 2)

    def test_service(self):
        runs, failures = self.simulate("touch_service")
        # Every access of a start, a report and a stop was damaged once, in two ways.
        self.assertGreater(runs, 10000)
        self.assertGreater(failures, 1000)


if __name__ == "__main__":
    unittest.main()
