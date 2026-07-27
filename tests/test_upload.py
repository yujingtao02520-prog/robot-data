from __future__ import annotations

import csv
from pathlib import Path
import tempfile
import unittest

from program.upload import (
    UploadLedger,
    UploadSettings,
    UploadTask,
    build_remote_mkdir_command,
    build_rsync_command,
    classify_rsync_line,
    date_from_recording_name,
    discover_recordings,
    find_small_bags,
    normalize_date,
    remote_directory,
)


class UploadBackendTest(unittest.TestCase):
    def test_dates_are_normalized_without_expired_hardcoded_range(self) -> None:
        self.assertEqual(normalize_date("20260727"), "2026.7.27")
        self.assertEqual(normalize_date("2026-07-27"), "2026.7.27")
        self.assertEqual(
            date_from_recording_name("camera_glove_recording_20260727_091500"),
            "2026.7.27",
        )
        self.assertIsNone(normalize_date("2026-02-30"))

    def test_recursive_scan_counts_and_filters_bags(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            recording = (
                root
                / "移动盘"
                / "record"
                / "camera_glove_recording_20260727_091500"
            )
            nested = recording / "camera"
            nested.mkdir(parents=True)
            (nested / "good.bag").write_bytes(b"x" * 20)
            (nested / "bad.bag").write_bytes(b"x" * 5)
            (nested / "metadata.json").write_bytes(b"{}")

            results = discover_recordings(root, minimum_bag_bytes=10)

            self.assertEqual(len(results), 1)
            self.assertEqual(results[0].path, recording.resolve())
            self.assertEqual(results[0].bag_count, 2)
            self.assertEqual(results[0].small_bag_count, 1)
            self.assertEqual(
                find_small_bags(recording, minimum_bag_bytes=10),
                ["camera/bad.bag"],
            )

    def test_command_preserves_old_rsync_resume_semantics(self) -> None:
        task = UploadTask(
            task_id=1,
            source_path=Path("/media/test/camera_glove_recording_20260727_091500"),
            station_id="1",
            shoot_date="2026.7.27",
        )
        settings = UploadSettings(
            server_user="robot",
            server_host="10.0.0.8",
            server_port=2222,
            remote_root="/data/shijijingyuan",
        )

        destination = remote_directory(task, settings)
        command = build_rsync_command(task, settings, ["camera/bad.bag"])
        mkdir = build_remote_mkdir_command(task, settings)

        self.assertTrue(destination.endswith("/出餐人员/2026.7.27/"))
        self.assertIn("--partial", command)
        self.assertIn("--append-verify", command)
        self.assertIn("--exclude=camera/bad.bag", command)
        self.assertEqual(command[-1], f"robot@10.0.0.8:{destination}")
        self.assertEqual(mkdir[:4], ["ssh", "-p", "2222", "robot@10.0.0.8"])

    def test_progress_output_is_classified(self) -> None:
        parsed = classify_rsync_line(
            "234.12M  45%  52.12MB/s    0:00:03 (xfr#12, to-chk=0/100)"
        )
        self.assertEqual(parsed[:4], ("progress", 45.0, "52.12MB/s", "0:00:03"))
        self.assertEqual(classify_rsync_line("camera/a.bag"), ("file", "camera/a.bag"))

    def test_ledger_is_atomic_and_marks_crashed_tasks(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "reports" / "upload_log.csv"
            ledger = UploadLedger(path)
            task = UploadTask(
                task_id=ledger.next_task_id(),
                source_path=Path("/media/test/camera_glove_recording_20260727_091500"),
                station_id="2",
                shoot_date="2026.7.27",
                status="running",
                remote_path="/data/target/",
            )
            ledger.upsert(task)

            reloaded = UploadLedger(path)
            self.assertEqual(reloaded.mark_unfinished_interrupted(), 1)
            row = reloaded.rows()[0]
            self.assertEqual(row["status"], "interrupted")
            self.assertEqual(row["remote_path"], "/data/target/")
            with path.open(encoding="utf-8", newline="") as stream:
                self.assertEqual(len(list(csv.DictReader(stream))), 1)


if __name__ == "__main__":
    unittest.main()
