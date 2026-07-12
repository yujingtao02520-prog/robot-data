import unittest
from pathlib import Path

from program.extractor import ExtractOptions, output_directory_for_bag


class ExtractorTest(unittest.TestCase):
    def test_output_directory_uses_bag_stem(self) -> None:
        self.assertEqual(
            output_directory_for_bag(Path("/raw/a.bag"), Path("/out")),
            Path("/out/a"),
        )

    def test_default_options_are_safe(self) -> None:
        options = ExtractOptions()
        self.assertGreater(options.depth_chunk_frames, 0)
        self.assertGreater(options.max_depth_mm, options.min_depth_mm)
        self.assertGreater(options.max_match_delta_ms, 0)


if __name__ == "__main__":
    unittest.main()
