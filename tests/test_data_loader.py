import json
import tempfile
import unittest
from pathlib import Path

from program.data_analysis.data_loader import DataLoader


class DataLoaderTagEditingTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.output_root = Path(self.temp_dir.name)
        self.bag_dir = self.output_root / "bag_001"
        self.bag_dir.mkdir()
        self.manifest_path = self.bag_dir / "manifest.json"
        self.manifest = {
            "schema": "robot_data.rgbd_extract.v1",
            "status": "succeeded",
            "input_bag": "/raw/bag_001.bag",
            "output_dir": str(self.bag_dir),
            "duration_ms": 1000,
            "elapsed_seconds": 1.0,
            "matched_frames": 30,
            "rejected_framesets": 0,
            "rgb_size": [1920, 1080],
            "depth_size": [640, 576],
            "depth_chunks": [],
            "depth_scale_mm_min": 1.0,
            "depth_scale_mm_max": 1.0,
            "match_delta_us": {},
            "outputs": {},
            "calibration": {},
            "batch_info": {
                "batch_id": "old_batch",
                "metadata_tags": {
                    "store_name": "旧门店",
                    "operator": "旧操作人",
                    "custom_tag": "必须保留",
                },
            },
        }
        self.manifest_path.write_text(
            json.dumps(self.manifest, ensure_ascii=False),
            encoding="utf-8",
        )

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_scan_batches_finds_three_level_batch_structure(self) -> None:
        session_dir = (
            self.output_root / "茶百道_切水果煮茶" / "2026-07-10"
        )
        nested_bag_dir = session_dir / "bag_002"
        nested_bag_dir.mkdir(parents=True)
        nested_manifest = dict(self.manifest)
        nested_manifest["input_bag"] = "/raw/bag_002.bag"
        nested_manifest["output_dir"] = str(nested_bag_dir)
        (nested_bag_dir / "manifest.json").write_text(
            json.dumps(nested_manifest, ensure_ascii=False),
            encoding="utf-8",
        )

        batches = DataLoader(self.output_root).scan_batches()
        found = {bag.output_dir.name for batch in batches for bag in batch.bags}
        self.assertEqual(found, {"bag_001", "bag_002"})

    def test_update_manifest_tags_preserves_unknown_tags_and_backup(self) -> None:
        loader = DataLoader(self.output_root)
        self.assertEqual(loader.scan_batches()[0].store_name, "旧门店")

        backup = loader.update_manifest_tags(
            self.bag_dir,
            "茶百道_2026-07-10",
            {
                "store_name": "茶百道",
                "location_code": "切水果煮茶",
                "operator": "",
                "operator_id": "007",
                "collection_date": "2026-07-10",
                "device_group_id": "硬盘9",
                "notes": "已复核",
            },
        )

        self.assertTrue(backup.is_file())
        old_data = json.loads(backup.read_text(encoding="utf-8"))
        self.assertEqual(old_data["batch_info"]["batch_id"], "old_batch")

        updated = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        tags = updated["batch_info"]["metadata_tags"]
        self.assertEqual(updated["batch_info"]["batch_id"], "茶百道_2026-07-10")
        self.assertEqual(tags["custom_tag"], "必须保留")
        self.assertEqual(tags["location_code"], "切水果煮茶")
        self.assertNotIn("operator", tags)

        refreshed = loader.scan_batches()[0]
        self.assertEqual(refreshed.store_name, "茶百道")
        self.assertEqual(refreshed.operator_id, "007")
        self.assertEqual(refreshed.notes, "已复核")

    def test_scan_batches_reports_rgb_depth_overlay(self) -> None:
        self.manifest["outputs"] = {
            "rgb_video": "rgb.mp4",
            "depth_preview": "depth_preview.mp4",
            "rgb_depth_overlay": "rgb_depth_overlay.mp4",
            "color_to_depth_overlay": "color_to_depth_overlay.mp4",
        }
        self.manifest_path.write_text(
            json.dumps(self.manifest, ensure_ascii=False),
            encoding="utf-8",
        )

        bag = DataLoader(self.output_root).scan_batches()[0].bags[0]

        self.assertTrue(bag.has_rgb_video)
        self.assertTrue(bag.has_depth_preview)
        self.assertTrue(bag.has_rgb_depth_overlay)
        self.assertTrue(bag.has_color_to_depth_overlay)

    def test_update_manifest_tags_rejects_empty_batch_id(self) -> None:
        loader = DataLoader(self.output_root)
        with self.assertRaisesRegex(ValueError, "批次 ID 不能为空"):
            loader.update_manifest_tags(self.bag_dir, "  ", {"store_name": "茶百道"})
        self.assertFalse((self.bag_dir / "manifest.json.bak").exists())

if __name__ == "__main__":
    unittest.main()

