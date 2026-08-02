from __future__ import annotations

import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication

from program.gui.upload.dialogs import CrossDiskDialog, DiskDetailDialog
from program.gui.upload.page import UploadPage
from program.upload import (
    DirectoryFilter,
    DiskInfo,
    RecordingInfo,
    UploadPrefs,
    UploadTask,
)


class UploadQueueVisibilityTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def _fixture(self, root: Path) -> tuple[DiskInfo, RecordingInfo, str]:
        recording = root / "camera_glove_recording_20260801_101010"
        recording.mkdir()
        info = RecordingInfo(recording, "2026.8.1", "TEST", 1, 0, 3)
        return DiskInfo(root, "TEST", 100, 50), info, str(recording.resolve())

    def test_cross_disk_marks_current_queue_item_and_disables_it(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            disk, info, path_key = self._fixture(Path(temporary))
            dialog = CrossDiskDialog(
                [],
                set(),
                0,
                DirectoryFilter(),
                queued={path_key},
            )
            if dialog.worker is not None:
                dialog.worker.wait(1000)
            dialog._loaded([(disk, info)])

            self.assertEqual(dialog.table.item(0, 6).text(), "已加入队列")
            selector = dialog.table.item(0, 0)
            self.assertEqual(selector.checkState(), Qt.CheckState.Unchecked)
            self.assertFalse(selector.flags() & Qt.ItemFlag.ItemIsEnabled)
            self.assertFalse(dialog.table.cellWidget(0, 8).isEnabled())
            self.assertIn("已加入队列 1", dialog.status.text())
            dialog.close()

    def test_single_disk_marks_current_queue_item_and_disables_it(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            disk, info, path_key = self._fixture(root)
            dialog = DiskDetailDialog(
                disk,
                UploadPrefs(root / "prefs.json"),
                set(),
                0,
                queued={path_key},
            )
            if dialog._worker is not None:
                dialog._worker.wait(1000)
            dialog._recordings = [info]
            dialog._apply_filter()

            self.assertEqual(dialog.table.item(0, 5).text(), "已加入队列")
            selector = dialog.table.item(0, 0)
            self.assertEqual(selector.checkState(), Qt.CheckState.Unchecked)
            self.assertFalse(selector.flags() & Qt.ItemFlag.ItemIsEnabled)
            self.assertFalse(dialog.table.cellWidget(0, 7).isEnabled())
            self.assertIn("已加入队列 1", dialog.scan_label.text())
            dialog.close()

    def test_disk_combo_keeps_selection_and_shows_queue_count_after_refresh(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            disk_a_root = root / "disk-a"
            disk_b_root = root / "disk-b"
            disk_a_root.mkdir()
            disk_b_root.mkdir()
            recording = disk_a_root / "camera_glove_recording_20260801_101010"
            recording.mkdir()
            disks = [
                DiskInfo(disk_a_root, "DISK-A", 100, 50),
                DiskInfo(disk_b_root, "DISK-B", 200, 150),
            ]
            with (
                patch("program.gui.upload.page.list_media_disks", return_value=[]),
                patch(
                    "program.gui.upload.page.LEGACY_LOG_PATH",
                    root / "upload_log.csv",
                ),
            ):
                page = UploadPage()
            page.tasks = [UploadTask(1, recording, "1", "2026.8.1")]

            with patch(
                "program.gui.upload.page.list_media_disks", return_value=disks
            ):
                page._refresh_disk_combo()
                disk_b_value = str(disk_b_root.resolve())
                page.disk_combo.setCurrentIndex(page.disk_combo.findData(disk_b_value))
                page._refresh_disk_combo()

            self.assertEqual(page.disk_combo.currentData(), disk_b_value)
            disk_a_index = page.disk_combo.findData(str(disk_a_root.resolve()))
            disk_b_index = page.disk_combo.findData(disk_b_value)
            self.assertIn("✓ 已加入队列 1 个", page.disk_combo.itemText(disk_a_index))
            self.assertIn("未加入队列", page.disk_combo.itemText(disk_b_index))
            self.assertEqual(
                page.disk_combo.itemData(disk_a_index, Qt.ItemDataRole.ToolTipRole),
                str(recording.resolve()),
            )
            page.close()


if __name__ == "__main__":
    unittest.main()
