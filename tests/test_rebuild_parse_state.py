from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from tools.rebuild_parse_state import rebuild


class RebuildParseStateTests(unittest.TestCase):
    def test_rebuilds_chinese_source_key_from_processed_manifest(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            processed = root / "processed"
            manifest = (
                processed
                / "Accommodation_and_Food_Service_Activities"
                / "Food_and_Beverage_Services"
                / "Full_Service_Restaurants"
                / "Full_Service_Restaurants"
                / "Husuo_(Century_Jinyuan_Store)"
                / "Other_Chinese_Culinary_Personnel"
                / "Prep_Cook_Staff"
                / "2026_7_20"
                / "camera_glove_recording_20260720_125221"
                / "camera_1_rgb_depth_001"
                / "raw_data"
                / "manifest.json"
            )
            manifest.parent.mkdir(parents=True)
            manifest.write_text(
                json.dumps(
                    {
                        "matched_frames": 120,
                        "duration_ms": 121_033,
                        "frame_integrity": {
                            "rgb_frame_numbers": {"estimated_missing_frames": 2}
                        },
                    }
                ),
                encoding="utf-8",
            )
            translation = root / "translation.json"
            translation.write_text(
                json.dumps(
                    {
                        "map": {
                            "住宿和餐饮业": "Accommodation_and_Food_Service_Activities",
                            "餐饮业": "Food_and_Beverage_Services",
                            "正餐服务": "Full_Service_Restaurants",
                            "湖嗦（世纪金源店）": "Husuo_(Century_Jinyuan_Store)",
                            "其他中餐烹饪人员": "Other_Chinese_Culinary_Personnel",
                            "配菜人员": "Prep_Cook_Staff",
                        }
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            output = root / "parse_state.rebuilt.json"

            summary = rebuild(processed, output, translation)
            state = json.loads(output.read_text(encoding="utf-8"))

            expected_key = (
                "/data/litchi_data/住宿和餐饮业/餐饮业/正餐服务/正餐服务/"
                "湖嗦（世纪金源店）/其他中餐烹饪人员/配菜人员/2026.7.20/"
                "camera_glove_recording_20260720_125221/camera_1_rgb_depth_001.bag"
            )
            self.assertEqual(summary["recovered"], 1)
            self.assertIn(expected_key, state)
            self.assertEqual(state[expected_key]["status"], "done")
            self.assertEqual(state[expected_key]["matched"], 120)
            self.assertEqual(state[expected_key]["missing"], 2)
            self.assertTrue(state[expected_key]["target"].endswith("/raw_data"))


if __name__ == "__main__":
    unittest.main()
