from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from program.batch_config import BatchConfig, BatchMetadata
from program.workflow import (
    BagQualityOptions,
    WorkflowConfig,
    WorkflowRoute,
    inspect_bag,
    run_workflow,
)


class WorkflowTests(unittest.TestCase):
    def _route(self) -> WorkflowRoute:
        return WorkflowRoute(
            source=Path("现场采集/茶百道"),
            batch=BatchConfig(
                metadata=BatchMetadata(
                    store_name="茶百道",
                    location_code="切水果煮茶",
                    collection_date="2026-07-26",
                )
            ),
        )

    def test_inspect_bag_rejects_small_file_and_defers_unstable_file(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            bag = Path(temporary) / "camera_1_rgb_depth_001.bag"
            bag.write_bytes(b"x")

            small = inspect_bag(
                bag,
                BagQualityOptions(minimum_size_bytes=2, sdk_probe=False),
            )
            self.assertEqual(small["quality_status"], "rejected")
            self.assertIn("最小阈值", small["quality_reason"])

            unstable = inspect_bag(
                bag,
                BagQualityOptions(
                    minimum_size_bytes=1,
                    minimum_stable_age_seconds=3600,
                    sdk_probe=False,
                ),
            )
            self.assertEqual(unstable["quality_status"], "deferred")

    def test_workflow_archives_unique_sessions_and_reuses_completed_output(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            incoming = root / "incoming"
            server = root / "server"
            source_root = incoming / "现场采集" / "茶百道"
            bags = [
                source_root / "session_a" / "camera_1_rgb_depth_001.bag",
                source_root / "session_b" / "camera_1_rgb_depth_001.bag",
            ]
            for bag in bags:
                bag.parent.mkdir(parents=True, exist_ok=True)
                bag.write_bytes(b"bag-data")
            sidecar = bags[0].with_name("camera_1_rgb_depth_001_intrinsics.json")
            sidecar.write_text("{}", encoding="utf-8")

            config = WorkflowConfig(
                incoming_root=incoming,
                server_root=server,
                routes=(self._route(),),
                quality=BagQualityOptions(sdk_probe=False),
            )
            calls: list[Path] = []

            def fake_extract(
                bag_path: Path,
                output_root: Path,
                options: object,
                batch_config: object,
                *,
                output_dir_override: Path,
                progress: object,
            ) -> dict[str, object]:
                calls.append(output_dir_override)
                output_dir_override.mkdir(parents=True, exist_ok=True)
                manifest = {"status": "succeeded", "matched_frames": 1}
                (output_dir_override / "manifest.json").write_text(
                    json.dumps(manifest),
                    encoding="utf-8",
                )
                return manifest

            def fake_validate(
                output_dir: Path,
                validation_path: Path,
            ) -> dict[str, object]:
                validation_path.parent.mkdir(parents=True, exist_ok=True)
                validation_path.write_text('{"status":"accepted"}', encoding="utf-8")
                return {"status": "accepted", "failed_checks": []}

            with patch("program.workflow_stages.extract_bag", side_effect=fake_extract), patch(
                "program.workflow_stages._validate_export",
                side_effect=fake_validate,
            ):
                result = run_workflow(config)
                rerun = run_workflow(config)

            self.assertEqual(result["status"], "completed")
            self.assertEqual(rerun["status"], "completed")
            self.assertEqual(len(calls), 2, "第二次运行应复用已有的成功导出")
            self.assertNotEqual(calls[0], calls[1])

            raw_root = server / "raw" / "茶百道_切水果煮茶" / "2026-07-26"
            processed_root = server / "processed" / "茶百道_切水果煮茶" / "2026-07-26"
            self.assertTrue((raw_root / "session_a" / bags[0].name).is_file())
            self.assertTrue((raw_root / "session_b" / bags[1].name).is_file())
            self.assertTrue(
                (raw_root / "session_a" / sidecar.name).is_file(),
                "同名标定侧车文件也应归档",
            )
            self.assertTrue(
                (processed_root / "session_a" / bags[0].stem / "manifest.json").is_file()
            )
            self.assertTrue(
                (processed_root / "session_b" / bags[1].stem / "manifest.json").is_file()
            )

            report = json.loads(
                (
                    server
                    / "reports"
                    / "茶百道_切水果煮茶"
                    / "2026-07-26"
                    / "workflow_status.json"
                ).read_text(encoding="utf-8")
            )
            self.assertEqual(report["summary"]["bag_counts"]["discovered"], 2)
            self.assertEqual(report["summary"]["bag_counts"]["validation_accepted"], 2)
            self.assertEqual(len(report["bags"]), 2)
            self.assertTrue((server / "reports" / "workflow_summary.csv").is_file())
            self.assertTrue((server / "reports" / "report.html").is_file())


if __name__ == "__main__":
    unittest.main()

