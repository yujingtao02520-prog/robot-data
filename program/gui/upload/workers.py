"""上传扫描与可恢复队列线程。"""
from __future__ import annotations

from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import datetime
from pathlib import Path
import subprocess
import threading
import time

from PyQt6.QtCore import QThread, pyqtSignal

from program.upload import (
    DiskInfo,
    RecordingInfo,
    UploadLedger,
    UploadSettings,
    UploadTask,
    close_ssh_control,
    discover_recordings,
    execute_upload_task,
    remote_directory,
    stop_process,
)


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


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
        # 与页面共享的实时任务列表：运行中追加的任务会被自动调度。
        self.tasks = tasks
        self.settings = settings
        self.ledger = ledger
        # None 表示不限（跑全部待上传和之后新增任务）；
        # 非空集合表示严格只跑显式选中的任务，完成后自动退出调度器。
        self.approved_ids = approved_ids
        self._event_lock = threading.Lock()
        self.events: dict[int, threading.Event] = {}
        self.processes: dict[int, subprocess.Popen] = {}
        self.process_lock = threading.Lock()
        self.last_flush: dict[int, float] = {}
        self._state_lock = threading.Lock()
        self._max_parallel = settings.max_parallel
        self._scheduling_paused = threading.Event()
        self._shutdown = threading.Event()
        self._interrupt_ids: set[int] = set()

    def selected_only(self) -> bool:
        """当前是否为“仅上传选中”模式。"""
        return self.approved_ids is not None

    def task_is_approved(self, task: UploadTask) -> bool:
        """判断待上传任务是否属于本轮明确批准的范围。"""
        return self.approved_ids is None or task.task_id in self.approved_ids

    def selected_scope_finished(self, in_flight: set[int]) -> bool:
        """仅选中模式下，批准任务处理完后不再空转等待。"""
        if self.approved_ids is None or in_flight:
            return False
        return not any(
            task.task_id in self.approved_ids
            and task.status in {"pending", "running", "paused"}
            for task in self.tasks
        )

    def _event_for(self, task_id: int) -> threading.Event:
        """按需创建任务的取消事件，支持运行中新增的任务。"""
        with self._event_lock:
            event = self.events.get(task_id)
            if event is None:
                event = threading.Event()
                self.events[task_id] = event
            return event

    def clear_cancel(self, task_ids: set[int]) -> None:
        """清除取消标记，供重试任务在运行中重新入队。"""
        for task_id in task_ids:
            with self._event_lock:
                event = self.events.get(task_id)
            if event is not None:
                event.clear()

    def _update(self, task: UploadTask, message: str, flush: bool = False) -> None:
        now = time.monotonic()
        if flush or now - self.last_flush.get(task.task_id, 0.0) >= 2:
            self.ledger.upsert(task)
            self.last_flush[task.task_id] = now
        self.task_updated.emit(task.snapshot(), message)

    def _set_process(
        self, task: UploadTask, process: subprocess.Popen | None
    ) -> None:
        with self.process_lock:
            if process is None:
                self.processes.pop(task.task_id, None)
            else:
                self.processes[task.task_id] = process

    def _run_task(self, task: UploadTask) -> dict[str, object]:
        event = self._event_for(task.task_id)
        if event.is_set():
            task.status = "interrupted" if task.task_id in self._interrupt_ids else "cancelled"
            task.ended_at = _now()
            task.error = "安全停止，可从历史恢复" if task.status == "interrupted" else "已取消"
            self._update(task, task.error, True)
            return task.snapshot()
        task.status = "running"
        task.progress = 0
        task.error = ""
        task.started_at = _now()
        task.ended_at = ""
        task.remote_path = remote_directory(task, self.settings)
        self._update(task, "开始上传", True)
        try:
            execute_upload_task(
                task,
                self.settings,
                update=self._update,
                process_changed=self._set_process,
                cancel_event=event,
            )
        except InterruptedError as exc:
            if task.task_id in self._interrupt_ids:
                task.status = "interrupted"
                task.error = "安全停止，可从历史恢复"
            else:
                task.status = "cancelled"
                task.error = str(exc)
        except Exception as exc:
            task.status = "failed"
            task.error = str(exc)
        else:
            task.status = "completed"
            task.progress = 100
        task.ended_at = _now()
        message = "上传成功" if task.status == "completed" else task.error
        self._update(task, message or "上传未完成", True)
        return task.snapshot()

    def run(self) -> None:
        """像旧 TUI 一样持续驻留调度，直到用户执行安全停止。"""
        results: list[dict[str, object]] = []
        in_flight: set[int] = set()
        futures: dict = {}
        try:
            with ThreadPoolExecutor(max_workers=8) as pool:
                while not self._shutdown.is_set():
                    with self._state_lock:
                        limit = self._max_parallel
                    capacity = limit - len(in_flight)
                    if capacity > 0 and not self._scheduling_paused.is_set():
                        for task in list(self.tasks):
                            if capacity <= 0:
                                break
                            if task.status != "pending" or task.task_id in in_flight:
                                continue
                            if not self.task_is_approved(task):
                                continue
                            in_flight.add(task.task_id)
                            future = pool.submit(self._run_task, task)
                            futures[future] = task.task_id
                            capacity -= 1
                    if futures:
                        done, _pending = wait(
                            tuple(futures),
                            return_when=FIRST_COMPLETED,
                            timeout=0.25,
                        )
                        for future in done:
                            task_id = futures.pop(future)
                            in_flight.discard(task_id)
                            try:
                                results.append(future.result())
                            except Exception as exc:
                                results.append({"status": "failed", "error": str(exc)})
                    else:
                        self._shutdown.wait(0.25)
                    if self.selected_scope_finished(in_flight):
                        self._shutdown.set()
                for future, task_id in list(futures.items()):
                    try:
                        results.append(future.result())
                    except Exception as exc:
                        results.append({"task_id": task_id, "status": "failed", "error": str(exc)})
        finally:
            close_ssh_control(self.settings)
            self.queue_done.emit(results)

    def set_max_parallel(self, value: int) -> None:
        with self._state_lock:
            self._max_parallel = max(1, min(8, int(value)))

    def pause_all(self) -> None:
        self._scheduling_paused.set()
        self.pause_tasks({task.task_id for task in self.tasks if task.status == "running"})

    def resume_all(self) -> None:
        self.resume_tasks({task.task_id for task in self.tasks if task.status == "paused"})
        self._scheduling_paused.clear()

    def scheduling_paused(self) -> bool:
        return self._scheduling_paused.is_set()

    def safe_stop(self) -> None:
        """复刻 q：未完成任务标记中断，终止进程并结束调度器。"""
        self._scheduling_paused.set()
        unfinished = {
            task.task_id
            for task in self.tasks
            if task.status in {"pending", "running", "paused"}
        }
        self._interrupt_ids.update(unfinished)
        for task in self.tasks:
            if task.task_id not in unfinished:
                continue
            self._event_for(task.task_id).set()
            if task.status == "pending":
                task.status = "interrupted"
                task.error = "安全停止，可从历史恢复"
                task.ended_at = _now()
                self._update(task, task.error, True)
        with self.process_lock:
            processes = list(self.processes.values())
        for process in processes:
            try:
                stop_process(process)
            except Exception:
                pass
        self._shutdown.set()

    def _control(self, task_ids: set[int], pause: bool) -> None:
        tasks = {task.task_id: task for task in self.tasks}
        with self.process_lock:
            selected = {
                task_id: self.processes.get(task_id) for task_id in task_ids
            }
        for task_id, process in selected.items():
            task = tasks.get(task_id)
            expected = "running" if pause else "paused"
            if task is None or process is None or task.status != expected:
                continue
            try:
                stop_process(process, pause=pause)
                task.status = "paused" if pause else "running"
                self._update(task, "已暂停" if pause else "继续上传", True)
            except Exception as exc:
                task.error = f"控制任务失败：{exc}"
                self._update(task, task.error, True)

    def pause_tasks(self, task_ids: set[int]) -> None:
        self._control(task_ids, True)

    def resume_tasks(self, task_ids: set[int]) -> None:
        self._control(task_ids, False)

    def cancel_tasks(self, task_ids: set[int]) -> None:
        tasks_by_id = {task.task_id: task for task in self.tasks}
        for task_id in task_ids:
            task = tasks_by_id.get(task_id)
            if task is None or task.status not in {"pending", "running", "paused"}:
                continue
            self._event_for(task_id).set()
            if task.status == "pending":
                task.status = "cancelled"
                task.ended_at = _now()
                task.error = "已取消"
                self._update(task, "任务已取消", True)
        with self.process_lock:
            processes = [
                self.processes[task_id]
                for task_id in task_ids
                if task_id in self.processes
            ]
        for process in processes:
            try:
                stop_process(process)
            except Exception:
                pass

    def cancel_all(self) -> None:
        self.cancel_tasks({task.task_id for task in self.tasks})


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


