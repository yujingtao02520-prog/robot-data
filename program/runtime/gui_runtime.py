"""GUI 侧运行时客户端：连接 launcher，把 IPC 事件 re-emit 成 Qt 信号。

设计为与 :class:`UploadQueueWorker` 的信号同构（task_updated/queue_done/finished），
使 :class:`UploadPage` 的槽函数在 Step 7 切换信号源时改动最小。

要点：
- 在后台线程读 socket，按消息类型 emit 信号（Qt 自动跨线程投递到主线程）；
- :meth:`send_command` 带 ``msg_id`` 并等对应 ack（通过 threading.Event，不依赖
  Qt 事件循环），超时返回 None；
- 断线指数退避重连，重连后由调用方重新 ``query_state`` 重建状态。
"""
from __future__ import annotations

import os
import socket
import threading
import time
from typing import Any

from PyQt6.QtCore import QObject, pyqtSignal

from program.runtime.ipc import (
    connect_client,
    new_msg_id,
    recv_messages,
    send_message,
)

# launcher 看门狗按 15s 无心跳剔除客户端（launcher.HEARTBEAT_TIMEOUT_SEC），
# GUI 必须以显著更短的周期上报心跳，否则会被周期性踢掉并重连。
GUI_HEARTBEAT_INTERVAL_SEC = 5.0


class RuntimeClient(QObject):
    task_updated = pyqtSignal(object, str)      # (snapshot dict, message)
    queue_done = pyqtSignal(object)             # (list[snapshot])
    scheduler_finished = pyqtSignal()
    module_status = pyqtSignal(object)          # ({"modules": [...], "launcher_pid": int})
    snapshot_ready = pyqtSignal(object)         # query_state 的 ack.data，用于重建表格
    log = pyqtSignal(str, str)                  # (level, message)
    connected_changed = pyqtSignal(bool)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._sock: socket.socket | None = None
        self._reader: threading.Thread | None = None
        self._reconnector: threading.Thread | None = None
        self._heartbeater: threading.Thread | None = None
        self._send_lock = threading.Lock()
        self._acks_lock = threading.Lock()
        self._pending_acks: dict[str, dict[str, Any]] = {}
        self._connected = False
        self._stop = threading.Event()

    # ------------------------------------------------------------------ #
    @property
    def is_connected(self) -> bool:
        return self._connected

    def connect_to_launcher(self, *, timeout: float = 8.0) -> bool:
        """确保 launcher 在跑并连接。失败返回 False（调用方进降级模式）。"""
        from program.runtime.launcher import ensure_launcher

        if not ensure_launcher(timeout=timeout):
            self.connected_changed.emit(False)
            return False
        return self._open_connection()

    def stop(self) -> None:
        self._stop.set()
        sock = self._sock
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    # ------------------------------------------------------------------ #
    def _open_connection(self) -> bool:
        try:
            self._sock = connect_client()
        except OSError:
            self._schedule_reconnect()
            return False
        self._set_connected(True)
        self._hello()
        self._ensure_heartbeater()
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()
        self._sync_state()
        return True

    # ------------------------------------------------------------------ #
    def _ensure_heartbeater(self) -> None:
        if self._heartbeater is not None and self._heartbeater.is_alive():
            return
        self._heartbeater = threading.Thread(target=self._heartbeat_loop, daemon=True)
        self._heartbeater.start()

    def _heartbeat_loop(self) -> None:
        while not self._stop.wait(GUI_HEARTBEAT_INTERVAL_SEC):
            self._send_heartbeat()

    def _send_heartbeat(self) -> None:
        if not self._connected or self._sock is None:
            return
        try:
            self._send("heartbeat", {"from": "gui"})
        except OSError:
            pass  # 读循环会统一走断线重连

    def _hello(self) -> None:
        self._send("hello", {"client": "gui", "pid": os.getpid()})

    def _sync_state(self) -> None:
        """连上/重连后向 daemon 拉一次 snapshot，驱动 GUI 重建镜像。"""
        data = self.send_command("upload.query_state", timeout=3.0)
        if isinstance(data, dict) and data.get("ok", True):
            self.snapshot_ready.emit(data)

    def _read_loop(self) -> None:
        sock = self._sock
        try:
            for msg in recv_messages(sock):
                if self._stop.is_set():
                    break
                self._dispatch(msg)
        except OSError:
            pass
        finally:
            self._on_disconnect()

    def _on_disconnect(self) -> None:
        self._set_connected(False)
        # 唤醒所有等待 ack 的调用方
        with self._acks_lock:
            pending = list(self._pending_acks.values())
            self._pending_acks.clear()
        for entry in pending:
            entry["event"].set()
        if not self._stop.is_set():
            self._schedule_reconnect()

    def _set_connected(self, value: bool) -> None:
        changed = self._connected != value
        self._connected = value
        if changed:
            self.connected_changed.emit(value)

    # ------------------------------------------------------------------ #
    def _schedule_reconnect(self) -> None:
        if self._stop.is_set():
            return
        if self._reconnector is not None and self._reconnector.is_alive():
            return
        self._reconnector = threading.Thread(target=self._reconnect_loop, daemon=True)
        self._reconnector.start()

    def _reconnect_loop(self) -> None:
        delay = 0.2
        while not self._stop.is_set():
            time.sleep(delay)
            if self._stop.is_set():
                return
            try:
                self._sock = connect_client()
            except OSError:
                delay = min(delay * 2, 2.0)
                continue
            self._set_connected(True)
            self._hello()
            self._ensure_heartbeater()
            self._reader = threading.Thread(target=self._read_loop, daemon=True)
            self._reader.start()
            self._sync_state()
            return

    # ------------------------------------------------------------------ #
    def _dispatch(self, msg: dict[str, Any]) -> None:
        typ = msg.get("type", "")
        data = msg.get("data") or {}
        if typ == "upload.task_updated":
            self.task_updated.emit(data.get("task"), data.get("message", ""))
        elif typ == "upload.queue_done":
            self.queue_done.emit(data.get("results"))
        elif typ == "upload.scheduler_finished":
            self.scheduler_finished.emit()
        elif typ == "module_status":
            self.module_status.emit(data)
        elif typ == "upload.log":
            self.log.emit(data.get("level", "info"), data.get("message", ""))
        elif typ == "ack":
            with self._acks_lock:
                entry = self._pending_acks.pop(msg.get("in_reply_to"), None)
            if entry is not None:
                entry["result"] = data
                entry["event"].set()

    # ------------------------------------------------------------------ #
    def send_command(
        self,
        type_: str,
        data: dict[str, Any] | None = None,
        *,
        timeout: float = 5.0,
    ) -> dict[str, Any] | None:
        """发命令并等 ack。返回 ack.data（含 ``ok`` 字段）；未连接/超时返回 None。"""
        if not self._connected or self._sock is None:
            return None
        msg_id = new_msg_id()
        event = threading.Event()
        entry: dict[str, Any] = {"event": event, "result": None}
        with self._acks_lock:
            self._pending_acks[msg_id] = entry
        try:
            self._send(type_, data or {}, msg_id=msg_id)
        except OSError:
            with self._acks_lock:
                self._pending_acks.pop(msg_id, None)
            return None
        if not event.wait(timeout):
            with self._acks_lock:
                self._pending_acks.pop(msg_id, None)
            return None
        return entry.get("result")

    def query_upload_state(self, *, timeout: float = 5.0) -> dict[str, Any] | None:
        """便捷：取 upload.snapshot（daemon 的 query_state ack.data）。"""
        return self.send_command("upload.query_state", timeout=timeout)

    # ------------------------------------------------------------------ #
    def _send(self, type_: str, data: dict[str, Any], *, msg_id: str | None = None) -> None:
        sock = self._sock
        if sock is None:
            return
        with self._send_lock:
            send_message(sock, type_, "gui", data, msg_id=msg_id)
