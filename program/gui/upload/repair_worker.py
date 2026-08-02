"""NTFS 修复后台线程。"""
from __future__ import annotations

from PyQt6.QtCore import QThread, pyqtSignal

from program.upload import repair_ntfs_volume


class NtfsRepairWorker(QThread):
    """串行修复选中的 NTFS 卷；管理员授权窗口由 pkexec 提供。"""

    message = pyqtSignal(str)
    volume_finished = pyqtSignal(str, bool, str)
    repair_done = pyqtSignal(object)

    def __init__(self, uuids: list[str], parent=None) -> None:
        super().__init__(parent)
        self.uuids = list(dict.fromkeys(str(value).strip() for value in uuids if value))

    def run(self) -> None:
        results: list[dict[str, object]] = []
        for uuid in self.uuids:
            try:
                result = repair_ntfs_volume(
                    uuid,
                    progress=lambda text, current=uuid: self.message.emit(
                        f"[{current}] {text}"
                    ),
                )
            except Exception as exc:
                detail = str(exc)
                results.append({"uuid": uuid, "success": False, "error": detail})
                self.volume_finished.emit(uuid, False, detail)
            else:
                results.append(
                    {"uuid": uuid, "success": True, "mountpoint": result.mountpoint}
                )
                self.volume_finished.emit(uuid, True, result.mountpoint)
        self.repair_done.emit(results)
