# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Play pulses and taps on a simulated haptic motor.

MDR_HAPTIC_WAVES names haptic_ram.bin of the official package, which is not in the repository. Without it only files
made by the test are used.
"""
import ctypes
import os
from pathlib import Path
import unittest

from sequence import ART, BOARD, GENERIC, HOST_FLAGS, INCLUDE, Sequence, compile_all, shared_library

WAVES = os.environ.get("MDR_HAPTIC_WAVES")


class Haptic(Sequence):
    def test_simulated_motor(self):
        runs, failures = self.simulate("haptic")
        # Every access of a start, two pulses, a cancelled pulse, a stop and two taps was damaged once, in two ways.
        self.assertGreater(runs, 1000)
        self.assertGreater(failures, runs // 4)

    @unittest.skipUnless(WAVES, "MDR_HAPTIC_WAVES is not set")
    def test_file_of_the_vendor(self):
        objects = compile_all([*BOARD, *ART, *GENERIC], ["-O2", *HOST_FLAGS], self.out, INCLUDE)
        library = ctypes.CDLL(str(shared_library(self.out, "haptic", objects, ["mdr_haptic_waves"])))
        library.mdr_haptic_waves.restype = ctypes.c_bool
        library.mdr_haptic_waves.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_size_t]
        waves = Path(WAVES).read_bytes()
        haptic = ctypes.create_string_buffer(4096)
        self.assertTrue(library.mdr_haptic_waves(haptic, waves, len(waves)))
        self.assertFalse(library.mdr_haptic_waves(haptic, waves, len(waves) - 1))


if __name__ == "__main__":
    unittest.main()
