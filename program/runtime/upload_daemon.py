"""上传守护进程：把 ``UploadScheduler`` 跑在独立进程，经 launcher 与 GUI 通信。

daemon 是上传台账的**唯一写入者**；GUI 通过 launcher 中继的 ``upload.*`` 命令
驱动 scheduler，daemon 把 scheduler 的回调（task_updated / queue_done /
scheduler_finished）转成 IPC 事件回传。rsync 子进程句柄锁在 daemon 进程内，
GUI 重启不影响在途上传。

精细 rsync 孤儿清理（state 文件 + /proc 校验）见 Step 9；此处启动时仅在
首次拿到台账后调用 ``mark_unfinished_interrupted``，把上轮残留的
running/paused/pending 标记为 interrupted。
"""
from __future__ import annotations

import os
import signal
import socket
import threading
from pathlib import Path
from typing import Any, Callable

from program.runtime.ipc import (
    close_socket,
    connect_client,
    recv_messages,
    send_ack,
    send_message,
)
from program.upload import UploadInstanceLock, UploadLedger, UploadSettings, UploadTask
from program.uploading.scheduler import UploadScheduler

HEARTBEAT_INTERVAL = 5.0


class UploadDaemon:
    """持有一个 UploadScheduler，通过 socket 收命令、发事件。"""

    def __init__(self, sock: socket.socket, *, generation: str = "") -> None:
        self._sock = sock
        self._generation = generation
        self._send_lock = threading.Lock()
        self._instance_lock = UploadInstanceLock()
        self.ledger: UploadLedger | None = None
        self.scheduler: UploadScheduler | None = None
        self._sched_lock = threading.Lock()
        self._stop = threading.Event()

    # ------------------------------------------------------------------ #
    def run(self) -> None:
        if not self._instance_lock.acquire():
            self._send_event("upload.log", {"level": "error", "message": "另一个上传实例已在运行（单例锁被占）"})
            close_socket(self._sock)
            return
        self._send("hello", {"client": "upload", "pid": os.getpid(), "generation": self._generation})
        threading.Thread(target=self._heartbeat_loop, daemon=True).start()
        try:
            for msg in recv_messages(self._sock):
                if self._stop.is_set():
                    break
                try:
                    self._dispatch(msg)
                except Exception as exc:  # noqa: BLE001 — 单条命令异常不应拖垮 daemon
                    self._send_event("upload.log", {"level": "error", "message": f"命令处理异常：{exc}"})
        finally:
            self._shutdown()

    def _shutdown(self) -> None:
        self._stop.set()
        sched = self.scheduler
        if sched is not None:
            try:
                sched.safe_stop()
            except Exception:  # noqa: BLE001
                pass
        try:
            self._instance_lock.release()
        except Exception:  # noqa: BLE001
            pass
        close_socket(self._sock)

    # ------------------------------------------------------------------ #
    def _heartbeat_loop(self) -> None:
        while not self._stop.wait(HEARTBEAT_INTERVAL):
            try:
                self._send("heartbeat", {"from": "upload", "pid": os.getpid()})
            except OSError:
                self._stop.set()
                return

    # ------------------------------------------------------------------ #
    def _dispatch(self, msg: dict[str, Any]) -> None:
        typ = msg.get("type", "")
        data = msg.get("data") or {}
        msg_id = msg.get("msg_id")
        handler = self._COMMANDS.get(typ)
        if handler is None:
            if msg_id:
                send_ack(self._sock, "upload", msg_id, ok=False, error=f"未知命令：{typ}")
            return
        try:
            result = handler(self, data) or {}
            if msg_id:
                send_ack(self._sock, "upload", msg_id, ok=True, data=result)
        except Exception as exc:  # noqa: BLE001
            if msg_id:
                send_ack(self._sock, "upload", msg_id, ok=False, error=str(exc))

    def _require_scheduler(self) -> UploadScheduler:
        sched = self.scheduler
        if sched is None:
            raise RuntimeError("上传调度尚未启动")
        return sched

    # ---- 命令实现 ----
    def _cmd_start_queue(self, data: dict[str, Any]) -> dict[str, Any]:
        settings = UploadSettings.from_dict(data["settings"])
        tasks = [UploadTask.from_snapshot(s) for s in data.get("tasks", [])]
        approved = set(data["approved_ids"]) if data.get("approved_ids") else None
        with self._sched_lock:
            if self.ledger is None:
                self.ledger = UploadLedger(settings.ledger_path)
                try:
                    self.ledger.mark_unfinished_interrupted()
                except Exception:  # noqa: BLE001
                    pass
            scheduler = UploadScheduler(
                tasks,
                settings,
                self.ledger,
                approved,
                on_update=lambda snap, m: self._send_event(
                    "upload.task_updated", {"task": snap, "message": m}
                ),
                on_done=lambda res: self._send_event("upload.queue_done", {"results": res}),
                on_finished=lambda: self._send_event("upload.scheduler_finished", {}),
            )
            self.scheduler = scheduler
        threading.Thread(target=self._run_scheduler, args=(scheduler,), daemon=True).start()
        return {"started": True}

    def _run_scheduler(self, scheduler: UploadScheduler) -> None:
        try:
            scheduler.run()
        except Exception as exc:  # noqa: BLE001
            self._send_event("upload.log", {"level": "error", "message": f"scheduler 异常：{exc}"})

    def _cmd_query_state(self, _data: dict[str, Any]) -> dict[str, Any]:
        sched = self.scheduler
        if sched is None:
            return {
                "tasks": [], "worker_alive": False, "scheduling_paused": False,
                "selected_only": False, "max_parallel": 2, "approved_ids": None,
            }
        return {
            "tasks": [t.snapshot() for t in sched.tasks],
            "worker_alive": True,
            "scheduling_paused": sched.scheduling_paused(),
            "selected_only": sched.selected_only(),
            "max_parallel": sched._max_parallel,  # noqa: SLF001 — 同包内部访问
            "approved_ids": sorted(sched.approved_ids) if sched.approved_ids else None,
        }

    def _cmd_add_task(self, data: dict[str, Any]) -> dict[str, Any]:
        sched = self._require_scheduler()
        task = UploadTask.from_snapshot(data["task"])
        sched.tasks.append(task)
        if self.ledger is not None:
            self.ledger.upsert(task)
        return {"task_id": task.task_id}

    def _cmd_remove_tasks(self, data: dict[str, Any]) -> dict[str, Any]:
        sched = self._require_scheduler()
        ids = set(data.get("task_ids", []))
        sched.tasks[:] = [t for t in sched.tasks if t.task_id not in ids]
        return {"removed": len(ids)}

    def _cmd_retry(self, data: dict[str, Any]) -> dict[str, Any]:
        sched = self._require_scheduler()
        if data.get("task_ids"):
            ids = set(data["task_ids"])
        else:
            ids = {t.task_id for t in sched.tasks if t.status in {"failed", "cancelled", "interrupted"}}
        sched.clear_cancel(ids)
        return {"retried": len(ids)}

    def _cmd_pause(self, data): self._require_scheduler().pause_tasks(set(data.get("task_ids", []))); return {}
    def _cmd_resume(self, data): self._require_scheduler().resume_tasks(set(data.get("task_ids", []))); return {}
    def _cmd_pause_all(self, _data): self._require_scheduler().pause_all(); return {}
    def _cmd_resume_all(self, _data): self._require_scheduler().resume_all(); return {}
    def _cmd_cancel(self, data): self._require_scheduler().cancel_tasks(set(data.get("task_ids", []))); return {}
    def _cmd_cancel_all(self, _data): self._require_scheduler().cancel_all(); return {}
    def _cmd_safe_stop(self, _data): self._require_scheduler().safe_stop(); return {}

    def _cmd_set_max_parallel(self, data: dict[str, Any]) -> dict[str, Any]:
        self._require_scheduler().set_max_parallel(int(data["value"]))
        return {}

    def _cmd_merge_ledger(self, data: dict[str, Any]) -> dict[str, Any]:
        if self.ledger is None:
            return {"added": 0, "skipped": 0}
        added, skipped = self.ledger.merge_from(Path(data["source_path"]))
        return {"added": added, "skipped": skipped}

    _COMMANDS = {
        "upload.start_queue": _cmd_start_queue,
        "upload.query_state": _cmd_query_state,
        "upload.add_task": _cmd_add_task,
        "upload.remove_tasks": _cmd_remove_tasks,
        "upload.retry": _cmd_retry,
        "upload.pause": _cmd_pause,
        "upload.resume": _cmd_resume,
        "upload.pause_all": _cmd_pause_all,
        "upload.resume_all": _cmd_resume_all,
        "upload.cancel": _cmd_cancel,
        "upload.cancel_all": _cmd_cancel_all,
        "upload.safe_stop": _cmd_safe_stop,
        "upload.set_max_parallel": _cmd_set_max_parallel,
        "upload.merge_ledger": _cmd_merge_ledger,
    }

    # ------------------------------------------------------------------ #
    def _send(self, typ: str, data: dict[str, Any]) -> None:
        with self._send_lock:
            send_message(self._sock, typ, "upload", data)

    def _send_event(self, typ: str, data: dict[str, Any]) -> None:
        try:
            self._send(typ, data)
        except OSError:
            self._stop.set()


def run_upload_daemon(
    *,
    socket_path_arg: str | None = None,
    generation: str = "",
    log_path: str | None = None,
) -> int:
    """upload-daemon 进程入口。正常由 launcher spawn，不直接手动运行。"""
    sock = connect_client(socket_path_arg)
    daemon = UploadDaemon(sock, generation=generation)

    def _on_signal(_signum: int, _frame: Any) -> None:
        daemon._stop.set()
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _on_signal)
        except (ValueError, OSError):
            pass
    daemon.run()
    return 0
