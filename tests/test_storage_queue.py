# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Run the storage requests against a simulated device."""
import unittest

from sequence import PACKAGE, Sequence


class StorageQueue(Sequence):
    def test_requests(self):
        runs, failures = self.simulate("storage_queue", [PACKAGE / "links/StorageQueue.c"])
        self.assertGreater(runs, 80)
        # The others hit a field that the answer does not have, or a refusal that is asked again.
        self.assertGreater(failures, runs // 2)


if __name__ == "__main__":
    unittest.main()
