# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Run the buses of the speaker amplifiers and of the haptic driver on the simulated board."""
import unittest

from sequence import Sequence


class ChipBus(Sequence):
    def test_simulated_board(self):
        runs, failures = self.simulate("chip_bus")
        # Every access of a start and a stop was damaged once, in two ways, with
        # and without a running touch controller.
        self.assertGreater(runs, 2000)
        self.assertGreater(failures, runs // 2)


if __name__ == "__main__":
    unittest.main()
