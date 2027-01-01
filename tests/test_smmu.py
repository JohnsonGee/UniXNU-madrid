# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Run the owner of the apps SMMU on a simulated SMMU."""
import unittest

from sequence import PACKAGE, Sequence
from build import SMMU
from tree import board_tree

SOURCES = [PACKAGE / "power/SmmuOwner.c", *(SMMU / f"ArmSmmu4K{name}.c" for name in ("", "Context", "Program",
                                                                                    "Streams"))]


class Owner(Sequence):
    def test_simulated_smmu(self):
        tree, lines = board_tree(), []
        smmu = tree["/soc/apps-smmu@2e00000"]
        for name, path in (("UFS", "/soc/ufshc@1d84000"), ("DISPLAY", "/soc/qcom,smmu_sde_unsec_cb"),
                           ("CAMERA", "/soc/qcom,cam_smmu/msm_cam_smmu_ife"),
                           ("USB", "/soc/ssusb@a600000/dwc3@a600000")):
            provider, (stream, mask) = tree.reference(tree[path], "iommus")
            self.assertIs(provider, smmu)
            lines.append(f"enum {{ {name}_STREAM = {stream}, {name}_MASK = {mask} }};\n")
        # The port is bus 0 and the radio chip bus 1.
        (first, port), (second, radio) = tree.references(tree["/soc/pcie@1c00000"], "iommu-map")
        self.assertTrue(first is second is smmu)
        (_, stream, _), (_, other, _) = port, radio
        self.assertEqual((port, radio), ((0, stream, 1), (0x100, stream | 1, 1)))
        lines.append(f"enum {{ PCIE_STREAM = {stream}, PCIE_MASK = {stream ^ other} }};\n")
        (self.out / "SmmuStreams.inc").write_text("".join(lines), "ascii")
        runs, failures = self.simulate("smmu", SOURCES, [self.out])
        self.assertGreater(runs, 10000)
        self.assertGreater(failures, runs // 2)


if __name__ == "__main__":
    unittest.main()
