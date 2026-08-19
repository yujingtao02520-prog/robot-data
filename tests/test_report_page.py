from __future__ import annotations

import os
from pathlib import Path
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication

from program.gui.extract_page import ExtractPage
from program.gui.main_window import MainWindow
from program.gui.upload.dialogs import CrossDiskDialog, DiskDetailDialog
from program.upload import DirectoryFilter, DiskInfo, RecordingInfo, UploadPrefs
from program.gui.report_page import (
    ReportPage,
    ReportWorker,
    default_report_output,
)


class ReportPageTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_cross_disk_dialog_keeps_per_recording_station(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            recording = root / "camera_glove_recording_20260728_101010"
            recording.mkdir()
            disk = DiskInfo(root, "TEST", 100, 50)
            info = RecordingInfo(recording, "2026.7.28", "TEST", 1, 0, 3)
            dialog = CrossDiskDialog(
                [], set(), 0, DirectoryFilter(),
                default_station_id="5", known_stations={recording.name: "4"},
            )
            if dialog.worker is not None:
                dialog.worker.wait(1000)
            dialog._loaded([(disk, info)])
            combo = dialog.table.cellWidget(0, 8)
            self.assertEqual(str(combo.currentData()), "4")
            combo.setCurrentIndex(combo.findData("6"))
            dialog._accept()
            self.assertEqual(dialog.selected_stations[str(recording.resolve())], "6")
            dialog.close()

    def test_disk_detail_dialog_constructs_after_module_split(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            recording = root / "camera_glove_recording_20260728_101010"
            recording.mkdir()
            (recording / "a.bag").write_bytes(b"bag")
            dialog = DiskDetailDialog(
                DiskInfo(root, "TEST", 100, 50),
                UploadPrefs(root / "prefs.json"),
                set(),
                0,
            )
            self.assertEqual(dialog.windowTitle(), "U 盘详情：TEST")
            dialog.close()

    def test_default_output_distinguishes_legacy_and_standard_roots(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            legacy = root / "legacy"
            standard = root / "standard"
            legacy.mkdir()
            standard.mkdir()
            (legacy / "analyze.py").write_text(
                f'ROOT = "{standard}"\n',
                encoding="utf-8",
            )

            self.assertEqual(
                default_report_output(legacy),
                legacy / "report_current.html",
            )
            self.assertEqual(
                default_report_output(standard),
                standard / "reports" / "report.html",
            )

    def test_worker_generates_report_without_blocking_gui_contract(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "server"
            bag = source / "raw" / "测试店_测试摊位" / "2026-07-27" / "session" / "a.bag"
            bag.parent.mkdir(parents=True)
            bag.write_bytes(b"bag")
            output = root / "result.html"
            completed: list[Path] = []
            failed: list[str] = []
            worker = ReportWorker(source, output, auto_reload_seconds=30)
            worker.completed.connect(completed.append)
            worker.failed.connect(failed.append)

            worker.run()

            self.assertEqual(failed, [])
            self.assertEqual(completed, [output.resolve()])
            self.assertTrue(output.is_file())
            html = output.read_text(encoding="utf-8")
            self.assertIn("机器人数据 · 综合分析报告", html)
            self.assertIn('<meta http-equiv="refresh" content="30"/>', html)

    def test_page_exposes_non_overlapping_live_refresh_controls(self) -> None:
        page = ReportPage()
        self.assertFalse(page.live_refresh_check.isChecked())
        self.assertFalse(page._live_timer.isActive())
        self.assertEqual(page.refresh_interval_spin.value(), 60)

        class BusyWorker:
            @staticmethod
            def isRunning() -> bool:
                return True

        page.worker = BusyWorker()
        page._live_refresh_tick()
        self.assertTrue(page._refresh_pending)
        self.assertIn("已排队", page.status_label.text())
        page.worker = None
        page.close()

    def test_page_updates_default_output_when_source_changes(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary)
            page = ReportPage()
            page._set_source(source)

            self.assertEqual(
                page.output_edit.text(),
                str(source.resolve() / "reports" / "report.html"),
            )
            self.assertFalse(page.is_running())
            page.close()


    def test_main_window_exposes_clear_module_navigation(self) -> None:
        window = MainWindow()
        labels = [
            window.navigation.item(index).text()
            for index in range(window.navigation.count())
        ]

        self.assertEqual(
            labels,
            [
                "项目总览",
                "00  数据上传",
                "01  全流程调度",
                "02  D2C 批量解析",
                "03  综合统计报告",
                "04  结果查看",
                "05  服务器回流解析",
            ],
        )
        self.assertEqual(window.page_stack.count(), 7)
        self.assertIsInstance(window.extract_page, ExtractPage)
        self.assertEqual(window.upload_page.__class__.__module__, "program.gui.upload.page")
        window.overview_page.navigate_requested.emit("report")
        self.assertEqual(
            window.page_stack.currentIndex(),
            window.page_indices["report"],
        )
        window.close()


if __name__ == "__main__":
    unittest.main()
