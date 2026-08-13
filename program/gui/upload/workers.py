"""上传扫描与可恢复队列线程。

``UploadQueueWorker`` 现为薄壳：调度内核已抽到
:mod:`program.uploading.scheduler.UploadScheduler`，本类用 pyqtSignal 桥接
scheduler 的回调，对 ``UploadPage`` 的信号/方法契约保持不变。
"""
from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import QThread, pyqtSignal

from program.upload import (
    DiskInfo,
    RecordingInfo,
    UploadLedger,
    UploadSettings,
    UploadTask,
    discover_recordings,
)
from program.uploading.scheduler import UploadScheduler


class RecordingScanWorker(QThread):
    succeeded = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(
        self,
        root: Path,
        minimum_bytes: int,
        parent=None,
        *,
        include_root: bool = False,
        fallback_date: str | None = None,
    ) -> None:
        super().__init__(parent)
        self.root = root
        self.minimum_bytes = minimum_bytes
        self.include_root = include_root
        self.fallback_date = fallback_date

    def run(self) -> None:
        try:
            self.succeeded.emit(
                discover_recordings(
                    self.root,
                    self.minimum_bytes,
                    include_root=self.include_root,
                    fallback_date=self.fallback_date,
                )
            )
        except Exception as exc:
            self.failed.emit(str(exc))


class UploadQueueWorker(QThread):
    """上传调度 QThread：薄壳，把调度内核委托给 ``UploadScheduler``。

    保留 ``task_updated`` / ``queue_done`` / ``finished`` 信号以兼容 UploadPage；
    ``finished`` 由 QThread 在 ``run()`` 返回后自动发出，因此 scheduler 的
    ``on_finished`` 回调在此传空操作（仅 upload-daemon 进程用它上报 IPC 事件）。
    """

    task_updated = pyqtSignal(object, str)
    queue_done = pyqtSignal(object)

    def __init__(
        self,
        tasks: list[UploadTask],
        settings: UploadSettings,
        ledger: UploadLedger,
        approved_ids: set[int] | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._scheduler = UploadScheduler(
            tasks,
            settings,
            ledger,
            approved_ids,
            on_update=self.task_updated.emit,
            on_done=self.queue_done.emit,
            on_finished=lambda: None,
        )

    @property
    def scheduler(self) -> UploadScheduler:
        return self._scheduler

    def run(self) -> None:
        self._scheduler.run()

    # ---- 控制方法全部代理到 scheduler，行为与原内联实现一致 ----
    def selected_only(self) -> bool:
        return self._scheduler.selected_only()

    def task_is_approved(self, task: UploadTask) -> bool:
        return self._scheduler.task_is_approved(task)

    def selected_scope_finished(self, in_flight: set[int]) -> bool:
        return self._scheduler.selected_scope_finished(in_flight)

    def clear_cancel(self, task_ids: set[int]) -> None:
        self._scheduler.clear_cancel(task_ids)

    def set_max_parallel(self, value: int) -> None:
        self._scheduler.set_max_parallel(value)

    def pause_all(self) -> None:
        self._scheduler.pause_all()

    def resume_all(self) -> None:
        self._scheduler.resume_all()

    def scheduling_paused(self) -> bool:
        return self._scheduler.scheduling_paused()

    def safe_stop(self) -> None:
        self._scheduler.safe_stop()

    def pause_tasks(self, task_ids: set[int]) -> None:
        self._scheduler.pause_tasks(task_ids)

    def resume_tasks(self, task_ids: set[int]) -> None:
        self._scheduler.resume_tasks(task_ids)

    def cancel_tasks(self, task_ids: set[int]) -> None:
        self._scheduler.cancel_tasks(task_ids)

    def cancel_all(self) -> None:
        self._scheduler.cancel_all()


class CrossDiskScanWorker(QThread):
    succeeded = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, disks: list[DiskInfo], minimum_bytes: int, parent=None) -> None:
        super().__init__(parent)
        self.disks = disks
        self.minimum_bytes = minimum_bytes

    def run(self) -> None:
        rows: list[tuple[DiskInfo, RecordingInfo]] = []
        errors: list[str] = []
        for disk in self.disks:
            try:
                rows.extend(
                    (disk, info)
                    for info in discover_recordings(disk.path, self.minimum_bytes)
                )
            except Exception as exc:
                errors.append(f"{disk.label}: {exc}")
        if rows or not errors:
            self.succeeded.emit(rows)
        else:
            self.failed.emit("；".join(errors))
