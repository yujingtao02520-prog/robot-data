from __future__ import annotations

import os
from pathlib import Path
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication

from program.gui.main_window import MainWindow
from program.gui.report_page import (
    ReportPage,
    ReportWorker,
    default_report_output,
)


class ReportPageTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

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
            worker = ReportWorker(source, output)
            worker.completed.connect(completed.append)
            worker.failed.connect(failed.append)

            worker.run()

            self.assertEqual(failed, [])
            self.assertEqual(completed, [output.resolve()])
            self.assertTrue(output.is_file())
            self.assertIn("机器人数据 · 综合分析报告", output.read_text(encoding="utf-8"))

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
            ],
        )
        self.assertEqual(window.page_stack.count(), 6)
        window.overview_page.navigate_requested.emit("report")
        self.assertEqual(
            window.page_stack.currentIndex(),
            window.page_indices["report"],
        )
        window.close()


if __name__ == "__main__":
    unittest.main()
