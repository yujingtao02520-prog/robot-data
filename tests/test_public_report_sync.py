from datetime import datetime
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.error import URLError

from program.public_report_sync import build_parse_ledger, build_public_snapshot, push_snapshot


class PublicReportSyncTests(unittest.TestCase):
    def test_public_snapshot_contains_only_aggregates(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            bag = root / "raw" / "测试门店" / "2026-07-29" / "private-session" / "camera.bag"
            bag.parent.mkdir(parents=True)
            bag.write_bytes(b"bag-data")

            snapshot = build_public_snapshot(root)

            self.assertEqual(snapshot["counts"]["discovered"], 1)
            self.assertEqual(snapshot["totalBytes"], len(b"bag-data"))
            self.assertEqual(snapshot["routes"][0]["store"], "测试门店")
            self.assertIn("durationMs", snapshot["routes"][0])
            self.assertNotIn("parse", snapshot)
            serialized = str(snapshot)
            self.assertNotIn("private-session", serialized)
            self.assertNotIn(str(root), serialized)

    def test_push_snapshot_falls_back_to_curl_after_tls_eof(self) -> None:
        completed = subprocess.CompletedProcess(
            args=["curl"], returncode=0, stdout=b'{"ok":true}', stderr=b""
        )
        with patch(
            "program.public_report_sync.urlopen",
            side_effect=URLError("[SSL: UNEXPECTED_EOF_WHILE_READING] EOF"),
        ), patch("program.public_report_sync.subprocess.run", return_value=completed) as run:
            result = push_snapshot(
                "https://report.example/api/report", "secret-token", {"generatedAt": "2026-08-09T00:00:00Z"}
            )

        self.assertEqual(result, {"ok": True})
        command = run.call_args.args[0]
        self.assertEqual(command[:2], ["curl", "--noproxy"])
        self.assertNotIn("secret-token", " ".join(command))

    def test_parse_ledger_aggregates_without_sensitive_details(self) -> None:
        with TemporaryDirectory() as directory:
            staging = Path(directory)
            processed_root = staging / "processed"
            raw_data = processed_root / "fixture" / "raw_data"
            raw_data.mkdir(parents=True)
            (raw_data / "manifest.json").write_text(
                json.dumps({"duration_ms": 121_033}), encoding="utf-8"
            )
            state = {
                "/data/litchi_data/住宿和餐饮业/餐饮业/正餐服务/正餐服务/湖嗦（世纪金源店）/其他中餐烹饪人员/配菜人员/2026.7.20/camera_glove_recording_20260720_125221/camera_1_rgb_depth_001.bag": {
                    "status": "done",
                    "target": "/data/litchi_processed_data/fixture/raw_data",
                    "finished_at": "2026-07-21T09:15:00+08:00",
                },
                "/data/litchi_data/住宿和餐饮业/餐饮业/正餐服务/正餐服务/湖嗦（世纪金源店）/其他中餐烹饪人员/配菜人员/2026.7.20/camera_glove_recording_20260720_125221/camera_1_rgb_depth_002.bag": {
                    "status": "failed",
                    "finished_at": "2026-07-21T10:16:45+08:00",
                },
            }
            (staging / "parse_state.json").write_text(json.dumps(state), encoding="utf-8")
            (staging / "pipeline_status.json").write_text(
                json.dumps(
                    {
                        "phase": "extracting",
                        "ts": datetime.now().isoformat(timespec="seconds"),
                        "context": {
                            "store": "湖嗦（世纪金源店）",
                            "role": "配菜人员",
                            "date": "2026.7.20",
                            "recording": "camera_glove_recording_20260720_125221",
                        },
                        "network": {"phase": "idle"},
                        "extract": {"percent": 50.0, "message": "已完成 4/8：camera_1_rgb_depth_003.bag"},
                    }
                ),
                encoding="utf-8",
            )

            ledger = build_parse_ledger(staging, processed_root=processed_root)

            self.assertIsNotNone(ledger)
            assert ledger is not None
            self.assertEqual(ledger["done"], 1)
            self.assertEqual(ledger["failed"], 1)
            self.assertTrue(ledger["running"])
            self.assertEqual(ledger["phase"], "extracting")
            self.assertEqual(ledger["extractPercent"], 50.0)
            self.assertEqual(
                ledger["current"],
                {"store": "湖嗦（世纪金源店）", "station": "配菜人员", "date": "2026.7.20"},
            )
            self.assertEqual(len(ledger["stations"]), 1)
            self.assertEqual(ledger["stations"][0]["done"], 1)
            self.assertEqual(ledger["stations"][0]["failed"], 1)
            self.assertEqual(ledger["totalDurationMs"], 121_033)
            self.assertEqual(ledger["durationBags"], 1)
            self.assertEqual(ledger["stations"][0]["durationMs"], 121_033)
            self.assertEqual(ledger["stations"][0]["durationBags"], 1)
            self.assertIsNotNone(ledger["statusAt"])
            serialized = str(ledger)
            self.assertNotIn("camera_glove_recording", serialized)
            self.assertNotIn("camera_1_rgb_depth", serialized)
            self.assertNotIn("/data/", serialized)

    def test_parse_ledger_missing_state_returns_none(self) -> None:
        with TemporaryDirectory() as directory:
            self.assertIsNone(build_parse_ledger(Path(directory)))

    def test_public_snapshot_uses_canonical_heshenghui_store_name(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            report = root / "reports" / "柠季" / "workflow_status.json"
            report.parent.mkdir(parents=True)
            report.write_text(
                json.dumps(
                    {
                        "batch": {"metadata": {"store_name": "北京合生汇拧季柠檬茶店"}},
                        "summary": {"bag_counts": {"discovered": 1}},
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            snapshot = build_public_snapshot(root)

            self.assertEqual(snapshot["routes"][0]["store"], "柠季（北京合生汇店）")


if __name__ == "__main__":
    unittest.main()
