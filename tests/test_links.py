# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Run the start and stop order of storage, USB, PCIe and the cameras on models of the supply and the SoC kit."""
import unittest

from sequence import PACKAGE, Sequence
from tree import board_tree

SOURCES = [PACKAGE / f"links/{name}.c" for name in (
    "RadioPort", "UsbPort", "StoragePort", "StorageQueue", "CameraCapture")]


class Links(Sequence):
    def test_simulated_links(self):
        cameras = {node.scalar("cell-index"): node for node in board_tree().nodes.values()
                   if "qcom,cam-i2c-sensor" in node.strings("compatible")}
        self.assertEqual(sorted(cameras), [0, 1, 2, 3])
        # The PHY of each camera, and its number on the always-on path or 2 without one
        phys = [cameras[i].scalar("csiphy-sd-index") for i in range(4)]
        paths = [cameras[i].scalar("aon-camera-id", 2) for i in range(4)]
        (self.out / "CameraWires.inc").write_text("".join(
            f"static const unsigned {name}[] = {{{', '.join(map(str, values))}}};\n"
            for name, values in (("camera_phys", phys), ("camera_paths", paths))), "ascii")
        runs, failures = self.simulate("links", SOURCES, [self.out])
        self.assertGreater(runs, 300)
        self.assertGreater(failures, runs // 2)


if __name__ == "__main__":
    unittest.main()
