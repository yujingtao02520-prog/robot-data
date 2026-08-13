from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from program.batch_config import BatchConfig, BatchMetadata
from program.html_report import collect_report_data, generate_html_report
from program.workflow import BagQualityOptions, WorkflowConfig, WorkflowRoute
from program.workflow_stages import (
    STAGE_ORDER,
    analyze_processed_output,
    normalize_stages,
    run_selected_workflow,
)


class WorkflowStageTests(unittest.TestCase):
    def _route(self) -> WorkflowRoute:
        return WorkflowRoute(
            source=Path("input"),
            batch=BatchConfig(
                metadata=BatchMetadata(
                    store_name="测试店",
                    location_code="测试工位",
                    collection_date="2026-07-26",
                )
            ),
        )

    def test_stages_run_independently_and_write_stage_reports(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            incoming = root / "incoming"
            source = incoming / "input" / "session" / "camera_1_rgb_depth_001.bag"
            source.parent.mkdir(parents=True)
            source.write_bytes(b"valid-bag")
            server = root / "server"
            config = WorkflowConfig(
                incoming_root=incoming,
                server_root=server,
                routes=(self._route(),),
                quality=BagQualityOptions(sdk_probe=False),
            )

            intake = run_selected_workflow(config, stages=("intake",))
            self.assertEqual(intake["selected_stages"], ["intake"])
            self.assertFalse((server / "raw").exists())

            archive = run_selected_workflow(config, stages=("archive",))
            self.assertEqual(archive["status"], "completed")
            raw_bag = (
                server
                / "raw"
                / "测试店_测试工位"
                / "2026-07-26"
                / "session"
                / source.name
            )
            self.assertTrue(raw_bag.is_file())

            def fake_extract(
                bag_path: Path,
                output_root: Path,
                options: object,
                batch_config: object,
                *,
                output_dir_override: Path,
                progress: object,
            ) -> dict[str, object]:
                output_dir_override.mkdir(parents=True, exist_ok=True)
                manifest = {
                    "status": "succeeded",
                    "matched_frames": 3,
                    "elapsed_seconds": 1.5,
                }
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
                result = {"status": "accepted", "failed_checks": []}
                validation_path.write_text(json.dumps(result), encoding="utf-8")
                return result

            with patch("program.workflow_stages.extract_bag", side_effect=fake_extract):
                extracted = run_selected_workflow(config, stages=("extract",))
            self.assertEqual(extracted["status"], "completed")

            with patch(
                "program.workflow_stages._validate_export",
                side_effect=fake_validate,
            ):
                validated = run_selected_workflow(config, stages=("validate",))
            self.assertEqual(validated["status"], "completed")

            analyzed = run_selected_workflow(config, stages=("analyze",))
            self.assertEqual(analyzed["status"], "completed")
            reports = (
                server / "reports" / "测试店_测试工位" / "2026-07-26"
            )
            for stage in STAGE_ORDER:
                self.assertTrue((reports / "stages" / f"{stage}.json").is_file())
            self.assertTrue((reports / "analysis_report.md").is_file())
            self.assertTrue((server / "reports" / "analysis_report.md").is_file())

    def test_html_report_is_generated_and_escapes_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            server = Path(temporary) / "server"
            report_root = server / "reports" / "测试店_测试工位" / "2026-07-27"
            report_root.mkdir(parents=True)
            payload = {
                "batch": {"metadata": {"store_name": "测试店<script>", "location_code": "测试工位", "collection_date": "2026-07-27"}},
                "summary": {
                    "bag_counts": {"discovered": 1, "accepted": 0, "rejected": 1},
                    "bag_size_bytes": {"discovered": 1024},
                    "time": {"bag_duration_ms_total": 0},
                    "file_tree": {},
                },
                "bags": [{
                    "source_relative_path": "session_a/bad.bag",
                    "file_name": "bad.bag", "file_size_bytes": 1024,
                    "quality_status": "rejected", "quality_reason": "SDK 试读失败",
                    "archive_status": "pending", "processing_status": "pending",
                    "validation_status": "pending", "error": "",
                }],
            }
            (report_root / "workflow_status.json").write_text(
                json.dumps(payload, ensure_ascii=False), encoding="utf-8"
            )

            data = collect_report_data(server)
            report = generate_html_report(server)
            html = report.read_text(encoding="utf-8")

            self.assertEqual(data["totals"]["discovered"], 1)
            self.assertIn("SDK 试读失败", html)
            self.assertIn("测试店&lt;script&gt;", html)
            self.assertNotIn("测试店<script>", html)

    def test_html_report_supports_legacy_shijijingyuan_tree(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            workflow = root / "legacy-workflow"
            source = root / "legacy-data"
            session = (
                source
                / "住宿和餐饮业"
                / "餐饮业"
                / "正餐服务"
                / "正餐服务"
                / "测试店（世纪金源店）"
                / "其他中餐烹饪人员"
                / "测试摊位"
                / "2026.7.27"
                / "camera_glove_recording_20260727_120000"
            )
            session.mkdir(parents=True)
            workflow.mkdir()
            (workflow / "README.md").write_text("旧报告工作流", encoding="utf-8")
            (workflow / "analyze.py").write_text(
                f'ROOT = "{source}"\n', encoding="utf-8"
            )
            (session / "camera_1_rgb_depth_001.bag").write_bytes(b"a" * 100)
            (session / "camera_1_rgb_depth_002.bag").write_bytes(b"b" * 50)
            check = (
                session
                / "hand_check_results_1fps_"
                / "camera_1_rgb_depth_001_bag_hand_check"
            )
            check.mkdir(parents=True)
            (check / "bag_frame_manifest.json").write_text(
                json.dumps({"bag_duration_ms": 10_000}), encoding="utf-8"
            )
            (check / "result_complete.json").write_text(
                json.dumps({"decision": "reject_entire_video"}), encoding="utf-8"
            )

            data = collect_report_data(workflow)
            report = generate_html_report(workflow)
            html = report.read_text(encoding="utf-8")

            self.assertEqual(data["source_kind"], "legacy_shijijingyuan")
            self.assertEqual(data["source_root"], str(source.resolve()))
            self.assertEqual(data["totals"]["discovered"], 2)
            self.assertEqual(data["totals"]["processed"], 1)
            self.assertEqual(data["totals"]["rejected"], 1)
            self.assertEqual(data["duration_estimation"]["precise_bag_count"], 1)
            self.assertIn("世纪金源餐饮数据 · 综合分析报告", html)
            self.assertIn("检测完成率", html)
            self.assertIn("测试摊位", html)
            self.assertTrue(report.is_file())

    def test_legacy_report_recognizes_store_without_shijijingyuan_suffix(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary)
            session = (
                source
                / "住宿和餐饮业"
                / "餐饮业"
                / "饮料及冷饮服务"
                / "其他饮料及冷饮服务"
                / "北京合生汇拧季柠檬茶店"
                / "其他调酒和茶艺人员"
                / "切水果人员"
                / "2026.8.7"
                / "camera_glove_recording_20260807_100137"
            )
            session.mkdir(parents=True)
            (session / "camera_1_rgb_depth_001.bag").write_bytes(b"bag")

            data = collect_report_data(source)

            self.assertEqual(data["routes"][0]["store"], "北京合生汇拧季柠檬茶店")
            self.assertEqual(data["routes"][0]["station"], "切水果人员")
            self.assertEqual(data["routes"][0]["date"], "2026-08-07")

    def test_analysis_stage_does_not_require_incoming_mount(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            server = root / "server"
            output = (
                server
                / "processed"
                / "测试店_测试工位"
                / "2026-07-26"
                / "session"
                / "camera_1_rgb_depth_001"
            )
            output.mkdir(parents=True)
            (output / "manifest.json").write_text(
                json.dumps({"status": "succeeded", "matched_frames": 10}),
                encoding="utf-8",
            )
            config = WorkflowConfig(
                incoming_root=root / "offline-incoming",
                server_root=server,
                routes=(self._route(),),
                quality=BagQualityOptions(sdk_probe=False),
            )

            result = run_selected_workflow(config, stages=("analyze",))

            self.assertEqual(result["status"], "completed")
            self.assertTrue(
                (
                    server
                    / "reports"
                    / "测试店_测试工位"
                    / "2026-07-26"
                    / "analysis_report.md"
                ).is_file()
            )

    def test_normalize_stages_orders_and_rejects_unknown(self) -> None:
        self.assertEqual(
            normalize_stages(("analyze", "intake")),
            ("intake", "analyze"),
        )
        with self.assertRaisesRegex(ValueError, "未知工作流阶段"):
            normalize_stages(("unknown",))

    def test_processed_output_analysis_writes_json_and_markdown(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            output = root / "processed"
            (output / "rgb").mkdir(parents=True)
            (output / "depth").mkdir()
            (output / "manifest.json").write_text(
                json.dumps({"status": "succeeded", "matched_frames": 2}),
                encoding="utf-8",
            )
            (output / "rgb" / "frame_000000.jpg").write_bytes(b"jpeg")
            (output / "depth" / "aligned_depth_00000.npz").write_bytes(b"npz")

            result = analyze_processed_output(output, root / "report")

            self.assertEqual(result["matched_frames"], 2)
            self.assertTrue((root / "report" / "analysis.json").is_file())
            self.assertTrue((root / "report" / "analysis.md").is_file())


if __name__ == "__main__":
    unittest.main()
