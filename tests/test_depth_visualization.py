import unittest

from program.depth_visualization import blend_rgb_depth


class DepthVisualizationTest(unittest.TestCase):
    def test_invalid_depth_keeps_rgb_and_valid_depth_is_blended(self) -> None:
        import cv2
        import numpy as np

        rgb = np.full((4, 5, 3), 100, dtype=np.uint8)
        depth = np.zeros((4, 5), dtype=np.uint16)
        depth[:, 2:] = 1000

        overlay, valid = blend_rgb_depth(
            rgb,
            depth,
            1.0,
            cv2=cv2,
            np=np,
        )

        self.assertTrue(np.array_equal(overlay[:, :2], rgb[:, :2]))
        self.assertTrue(np.all(valid[:, :2] == 0))
        self.assertTrue(np.all(valid[:, 2:] == 1))
        self.assertGreater(
            float(np.mean(np.abs(overlay[:, 2:].astype(int) - rgb[:, 2:].astype(int)))),
            10.0,
        )

    def test_overlay_rejects_different_rgb_depth_grids(self) -> None:
        import cv2
        import numpy as np

        with self.assertRaisesRegex(ValueError, "尺寸不一致"):
            blend_rgb_depth(
                np.zeros((4, 5, 3), dtype=np.uint8),
                np.zeros((2, 3), dtype=np.uint16),
                1.0,
                cv2=cv2,
                np=np,
            )


if __name__ == "__main__":
    unittest.main()
