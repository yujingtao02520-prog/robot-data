from __future__ import annotations

import csv
import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from program.upload import (
    SUCCESS_MARKER,
    DirectoryFilter,
    DiskTag,
    RecordingInfo,
    UploadInstanceLock,
    UploadLedger,
    UploadPrefs,
    UploadSettings,
    UploadTask,
    bag_transfer_plan,
    build_remote_mkdir_command,
    build_rsync_command,
    classify_rsync_line,
    date_from_recording_name,
    disk_uuid,
    execute_upload_task,
    discover_recordings,
    find_small_bags,
    inspect_recording,
    list_media_disks,
    load_device_station_map,
    normalize_date,
    recognize_device_station,
    remote_directory,
    upload_task_from_row,
)
from program.uploading.models import STATION_BY_ID


class UploadBackendTest(unittest.TestCase):
    def test_ningji_hopson_one_station_uses_beverage_tree(self) -> None:
        station = STATION_BY_ID["9"]
        self.assertEqual(station.name, "北京合生汇拧季柠檬茶店- 切水果人员")
        self.assertEqual(
            station.relative_path,
            "住宿和餐饮业/餐饮业/饮料及冷饮服务/其他饮料及冷饮服务/"
            "北京合生汇拧季柠檬茶店/其他调酒和茶艺人员/切水果人员",
        )

    def test_danma_hangzhou_tea_station_uses_beverage_tree(self) -> None:
        station = STATION_BY_ID["10"]
        self.assertEqual(station.name, "淡马茶室（浙江杭州店）- 切水果煮茶摊位")
        self.assertEqual(
            station.relative_path,
            "住宿和餐饮业/餐饮业/饮料及冷饮服务/其他饮料及冷饮服务/"
            "淡马茶室（浙江杭州店）/其他调酒和茶艺人员/切水果煮茶摊位",
        )

    def test_shenzhen_machine_machining_station_uses_manufacturing_tree(self) -> None:
        station = STATION_BY_ID["11"]
        self.assertEqual(station.name, "深圳机加工- 机床加工人员")
        self.assertEqual(
            station.relative_path,
            "制造业/金属制品业/机械零部件加工/机械零部件加工/"
            "深圳机加工/机械冷加工人员/机床加工人员",
        )

    def test_zhao_shifu_xian_sandwich_station_uses_fast_food_tree(self) -> None:
        station = STATION_BY_ID["12"]
        self.assertEqual(station.name, "赵师傅三明治（陕西西安店）- 三明治制作人员")
        self.assertEqual(
            station.relative_path,
            "住宿和餐饮业/餐饮业/快餐服务/快餐服务/"
            "赵师傅三明治（陕西西安店）/其他西餐烹饪人员/三明治制作人员",
        )

    def test_legacy_backend_imports_point_to_split_modules(self) -> None:
        import program.upload as facade
        from program.uploading.models import UploadTask as ModelUploadTask
        from program.uploading.persistence import UploadLedger as PersistentLedger
        from program.uploading.scanning import discover_recordings as split_discover
        from program.uploading.transport import execute_upload_task as split_execute

        self.assertIs(facade.UploadTask, ModelUploadTask)
        self.assertIs(facade.UploadLedger, PersistentLedger)
        self.assertIs(facade.discover_recordings, split_discover)
        self.assertIs(facade.execute_upload_task, split_execute)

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

    def test_inspection_reads_device_serial_from_intrinsics_json(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            recording = (
                Path(temporary) / "camera_glove_recording_20260801_090000"
            )
            recording.mkdir()
            (recording / "sample.bag").write_bytes(b"bag")
            payload = {
                "schema": "multi_camera_datacollect.orbbec_camera_intrinsics.v1",
                "device": {"serial_number": " cl8l56301e5 "},
            }
            (recording / "camera_1_rgb_depth_001_intrinsics.json").write_text(
                json.dumps(payload),
                encoding="utf-8",
            )

            info = inspect_recording(recording, minimum_bag_bytes=0)

            self.assertEqual(info.device_serials, ("CL8L56301E5",))

    def test_device_mapping_matches_unknown_and_conflicting_serials(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            mapping_path = Path(temporary) / "device-map.json"
            mapping_path.write_text(
                json.dumps(
                    {
                        "mappings": {
                            "camera-a": {"station_id": "2"},
                            "CAMERA-B": "7",
                            "ignored": {"station_id": "99"},
                        }
                    }
                ),
                encoding="utf-8",
            )
            mappings = load_device_station_map(mapping_path)
            self.assertEqual(mappings, {"CAMERA-A": "2", "CAMERA-B": "7"})

            matched = recognize_device_station(
                self._info(device_serials=("camera-a",)), mappings
            )
            self.assertEqual((matched.status, matched.station_id), ("matched", "2"))
            unknown = recognize_device_station(
                self._info(device_serials=("new-camera",)), mappings
            )
            self.assertEqual((unknown.status, unknown.station_id), ("unknown", None))
            conflict = recognize_device_station(
                self._info(device_serials=("camera-a", "camera-b")), mappings
            )
            self.assertEqual((conflict.status, conflict.station_id), ("conflict", None))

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
        self.assertEqual(mkdir[:3], ["ssh", "-p", "2222"])
        self.assertIn("ControlMaster=auto", mkdir)
        self.assertIn("robot@10.0.0.8", mkdir)
        self.assertTrue(mkdir[-1].startswith("mkdir -p -- "))

    def test_progress_output_is_classified(self) -> None:
        parsed = classify_rsync_line(
            "234.12M  45%  52.12MB/s    0:00:03 (xfr#12, to-chk=0/100)"
        )
        self.assertEqual(parsed[:4], ("progress", 45.0, "52.12MB/s", "0:00:03"))
        self.assertEqual(len(parsed), 5)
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

    def test_list_media_disks_detects_mount_points(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "media"
            direct = root / "USB-A"
            user_dir = root / "user"
            nested = user_dir / "USB-B"
            plain = user_dir / "not-a-mount"
            direct.mkdir(parents=True)
            nested.mkdir(parents=True)
            plain.mkdir(parents=True)

            def fake_ismount(path) -> bool:
                return str(path) in {str(direct), str(nested)}

            with patch("program.uploading.scanning.os.path.ismount", side_effect=fake_ismount):
                disks = list_media_disks(root)

            self.assertEqual({disk.label for disk in disks}, {"USB-A", "USB-B"})
            for disk in disks:
                self.assertEqual(disk.path, disk.path.resolve())
                self.assertGreater(disk.total_bytes, 0)

    def test_list_media_disks_empty_when_root_missing(self) -> None:
        self.assertEqual(
            list_media_disks(Path("/nonexistent-media-xyz-123")), []
        )

    def _info(self, **overrides) -> RecordingInfo:
        defaults = dict(
            path=Path("camera_glove_recording_20260727"),
            shoot_date="2026.7.27",
            disk_name="USB",
            bag_count=3,
            small_bag_count=0,
            total_bytes=1024,
        )
        defaults.update(overrides)
        return RecordingInfo(**defaults)

    def test_directory_filter_matches_by_bag_count_size_keyword(self) -> None:
        empty = DirectoryFilter()
        self.assertEqual(empty.matches(self._info()), (True, ""))

        by_bag = DirectoryFilter(min_bag_count=2)
        self.assertTrue(by_bag.matches(self._info(bag_count=3))[0])
        matched, reason = by_bag.matches(self._info(bag_count=1))
        self.assertFalse(matched)
        self.assertIn("Bag 数", reason)

        by_size = DirectoryFilter(min_bytes=2048)
        matched, reason = by_size.matches(self._info(total_bytes=512))
        self.assertFalse(matched)
        self.assertIn("大小", reason)
        self.assertTrue(by_size.matches(self._info(total_bytes=4096))[0])

        by_name = DirectoryFilter(name_keyword="0727")
        self.assertTrue(by_name.matches(self._info())[0])
        matched, reason = by_name.matches(
            self._info(path=Path("camera_glove_recording_20260801"))
        )
        self.assertFalse(matched)
        self.assertIn("名称不含", reason)

    def test_upload_prefs_roundtrip_tag_and_filter(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "reports" / "upload_prefs.json"
            prefs = UploadPrefs(path)
            self.assertEqual(prefs.tag_for(None), DiskTag())
            self.assertEqual(prefs.tag_for("unknown"), DiskTag())

            prefs.set_tag("uuid-1", DiskTag(label="批次A", note="小王"))
            prefs.set_default_filter(
                DirectoryFilter(min_bag_count=2, min_bytes=2048, name_keyword="rec")
            )

            reloaded = UploadPrefs(path)
            self.assertEqual(
                reloaded.tag_for("uuid-1"), DiskTag(label="批次A", note="小王")
            )
            self.assertEqual(
                reloaded.default_filter(),
                DirectoryFilter(min_bag_count=2, min_bytes=2048, name_keyword="rec"),
            )

            reloaded.set_tag("uuid-1", DiskTag())
            self.assertEqual(UploadPrefs(path).tag_for("uuid-1"), DiskTag())

    def test_default_settings_match_old_tui_filter(self) -> None:
        settings = UploadSettings()
        self.assertEqual(settings.remote_root, "/data/litchi_data")
        self.assertEqual(settings.minimum_bag_bytes, 1024**3)
        self.assertTrue(settings.write_success_marker)
        self.assertTrue(settings.use_ssh_control_master)
        self.assertTrue(str(settings.ledger_path).endswith("upload-tool/log/upload_log.csv"))

    def test_selected_upload_scope_does_not_leave_idle_scheduler_running(self) -> None:
        from program.gui.upload.workers import UploadQueueWorker

        with tempfile.TemporaryDirectory() as temporary:
            ledger = UploadLedger(Path(temporary) / "upload.csv")
            tasks = [
                UploadTask(1, Path("/media/test/first"), "1", "2026.7.28"),
                UploadTask(2, Path("/media/test/second"), "2", "2026.7.28"),
            ]
            selected = UploadQueueWorker(
                tasks, UploadSettings(), ledger, approved_ids={1}
            )
            self.assertTrue(selected.selected_only())
            self.assertTrue(selected.task_is_approved(tasks[0]))
            self.assertFalse(selected.task_is_approved(tasks[1]))
            self.assertFalse(selected.selected_scope_finished(set()))

            tasks[0].status = "completed"
            self.assertTrue(selected.selected_scope_finished(set()))
            self.assertEqual(tasks[1].status, "pending")

            all_tasks = UploadQueueWorker(tasks, UploadSettings(), ledger)
            self.assertFalse(all_tasks.selected_only())
            self.assertTrue(all_tasks.task_is_approved(tasks[1]))
            self.assertFalse(all_tasks.selected_scope_finished(set()))

    def test_inspection_counts_bytes_once_and_reads_legacy_marker(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            recording = Path(temporary) / "camera_glove_recording_20260728_101010"
            recording.mkdir()
            (recording / "a.bag").write_bytes(b"x" * 17)
            (recording / "meta.json").write_bytes(b"{}")
            (recording / SUCCESS_MARKER).touch()

            info = inspect_recording(recording, minimum_bag_bytes=0)

            self.assertEqual(info.total_bytes, 19)
            self.assertEqual(info.bag_count, 1)
            self.assertTrue(info.legacy_uploaded)

    def test_manual_arbitrary_directory_uses_fallback_date(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / "现场手工目录"
            source.mkdir()
            (source / "capture.bag").write_bytes(b"bag")

            results = discover_recordings(
                source, 0, include_root=True, fallback_date="2026-07-28"
            )

            self.assertEqual(len(results), 1)
            self.assertEqual(results[0].shoot_date, "2026.7.28")
            self.assertEqual(results[0].path, source.resolve())

    def test_bag_plan_and_executor_reject_all_filtered(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / "camera_glove_recording_20260728_101010"
            source.mkdir()
            (source / "tiny.bag").write_bytes(b"x" * 3)
            all_bags, excluded = bag_transfer_plan(source, 10)
            self.assertEqual(all_bags, ["tiny.bag"])
            self.assertEqual(excluded, ["tiny.bag"])
            task = UploadTask(1, source, "1", "2026.7.28")
            settings = UploadSettings(minimum_bag_bytes=10)
            with patch("program.uploading.transport.shutil.which", return_value="/usr/bin/tool"):
                with self.assertRaisesRegex(RuntimeError, "全部 1 个 Bag"):
                    execute_upload_task(
                        task, settings, update=lambda *_: None,
                        process_changed=lambda *_: None,
                        cancel_event=threading.Event(),
                    )

    def test_executor_rejects_directory_without_bag(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / "camera_glove_recording_20260728_101010"
            source.mkdir()
            (source / "meta.json").write_text("{}")
            task = UploadTask(1, source, "1", "2026.7.28")
            with patch("program.uploading.transport.shutil.which", return_value="/usr/bin/tool"):
                with self.assertRaisesRegex(RuntimeError, "没有 .bag"):
                    execute_upload_task(
                        task, UploadSettings(), update=lambda *_: None,
                        process_changed=lambda *_: None,
                        cancel_event=threading.Event(),
                    )

    def test_successful_upload_writes_legacy_marker(self) -> None:
        class FinishedProcess:
            def wait(self):
                return 0

        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / "camera_glove_recording_20260728_101010"
            source.mkdir()
            (source / "good.bag").write_bytes(b"bag")
            task = UploadTask(1, source, "1", "2026.7.28")
            settings = UploadSettings(minimum_bag_bytes=0, use_ssh_control_master=False)
            with (
                patch("program.uploading.transport.shutil.which", return_value="/usr/bin/tool"),
                patch("program.uploading.transport.subprocess.run", return_value=SimpleNamespace(returncode=0, stdout="")),
                patch("program.uploading.transport.subprocess.Popen", return_value=FinishedProcess()),
                patch("program.uploading.transport.read_process_output", return_value=iter(())),
            ):
                execute_upload_task(
                    task, settings, update=lambda *_: None,
                    process_changed=lambda *_: None, cancel_event=threading.Event(),
                )
            self.assertTrue((source / SUCCESS_MARKER).is_file())

    def test_ledger_merge_reids_collisions_and_skips_duplicates(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            target = UploadLedger(root / "target.csv")
            incoming = UploadLedger(root / "incoming.csv")
            first = UploadTask(1, root / "source-a", "1", "2026.7.28")
            second = UploadTask(1, root / "source-b", "2", "2026.7.28")
            target.upsert(first)
            incoming.upsert(second)

            self.assertEqual(target.merge_from(incoming.path), (1, 0))
            self.assertEqual([row["task_id"] for row in target.rows()], ["1", "2"])
            self.assertEqual(target.merge_from(incoming.path), (0, 1))

    def test_suspicious_all_filtered_completion_is_not_trusted(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            ledger = UploadLedger(Path(temporary) / "log.csv")
            task = UploadTask(1, Path(temporary) / "source", "1", "2026.7.28")
            task.status = "completed"
            task.bag_count = 3
            task.filtered_bags = 3
            ledger.upsert(task)
            self.assertEqual(ledger.completed_paths(), set())

    def test_station_reference_prefers_completed_primary_history(self) -> None:
        from program.gui.upload.page import station_reference_map

        rows = [
            {"task_id": "6", "source_path": "/media/a/session", "station_id": "5", "status": "cancelled", "restored_from": ""},
            {"task_id": "7", "source_path": "/media/a/session", "station_id": "7", "status": "completed", "restored_from": ""},
            {"task_id": "8", "source_path": "/media/a/session", "station_id": "5", "status": "cancelled", "restored_from": "7"},
        ]
        mapping = station_reference_map(rows)
        self.assertEqual(mapping["session"], "7")
        self.assertEqual(mapping[str(Path("/media/a/session").resolve())], "7")

    def test_history_row_restores_as_new_pending_task(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / "camera_glove_recording_20260728_101010"
            source.mkdir()
            row = {
                "task_id": "7", "source_path": str(source),
                "station_id": "3", "shoot_date": "2026.7.28",
                "disk_name": "USB", "comment": "现场批次",
                "bag_count": "2", "source_bytes": "100",
            }
            task = upload_task_from_row(row, 8)
            self.assertEqual(task.task_id, 8)
            self.assertEqual(task.status, "pending")
            self.assertEqual(task.restored_from, "7")
            self.assertEqual(task.station_id, "3")

    def test_single_instance_lock_is_shared_with_old_tui(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "camera_dataset_upload_tui_1000.lock"
            first = UploadInstanceLock(path)
            second = UploadInstanceLock(path)
            self.assertTrue(first.acquire())
            self.assertFalse(second.acquire())
            first.release()
            self.assertTrue(second.acquire())
            second.release()

    def test_disk_uuid_returns_none_when_lsblk_missing(self) -> None:
        with patch("program.uploading.scanning.shutil.which", return_value=None):
            self.assertIsNone(disk_uuid(Path("/media/some-usb")))


if __name__ == "__main__":
    unittest.main()
