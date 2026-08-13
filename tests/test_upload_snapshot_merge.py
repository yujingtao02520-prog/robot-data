"""回归：上传队列在 daemon 快照重建时不得丢失本地未上传任务，GUI 必须向 launcher 上报心跳。

背景 bug：launcher 看门狗对 15s 无心跳的客户端断连（HEARTBEAT_TIMEOUT_SEC），
GUI 从不发心跳 → 周期性被踢重连 → ``_on_snapshot`` 全量覆盖 ``self.tasks``，
用户刚扫描加入、尚未开始上传的队列被清空。
"""
from __future__ import annotations

import json
import os
from types import SimpleNamespace
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication

from program.gui.upload.page import UploadPage
from program.runtime import launcher
from program.runtime.gui_runtime import GUI_HEARTBEAT_INTERVAL_SEC, RuntimeClient
from program.upload import UploadTask


def _task(task_id: int, status: str = "pending") -> UploadTask:
    task = UploadTask(
        task_id=task_id,
        source_path=f"/disk/recording_{task_id:03d}",
        station_id="1",
        shoot_date="2026.8.8",
    )
    task.status = status
    return task


def _snapshot_of(task: UploadTask) -> dict:
    return task.snapshot()


class FakeSocket:
    def __init__(self) -> None:
        self.buffer = b""

    def sendall(self, data: bytes) -> None:
        self.buffer += data


def _make_page_stub(tasks: list[UploadTask]) -> SimpleNamespace:
    return SimpleNamespace(
        tasks=tasks,
        _next_task_id=1,
        _reload_ledger=lambda: None,
        _refresh_queue=lambda: None,
        _refresh_history=lambda: None,
    )


class SnapshotMergeTest(unittest.TestCase):
    """_on_snapshot 合并语义（用 stub 代替真 UploadPage，避免触碰真实台账文件）。"""

    def test_empty_snapshot_keeps_locally_staged_tasks(self) -> None:
        page = _make_page_stub([_task(1), _task(2)])
        UploadPage._on_snapshot(page, {"tasks": []})
        self.assertEqual([t.task_id for t in page.tasks], [1, 2])
        self.assertTrue(all(t.status == "pending" for t in page.tasks))

    def test_snapshot_replaces_daemon_known_tasks_and_keeps_new_local_ones(self) -> None:
        running = _task(1, "running")
        page = _make_page_stub([running, _task(2)])
        UploadPage._on_snapshot(page, {"tasks": [_snapshot_of(running)]})
        self.assertEqual([t.task_id for t in page.tasks], [1, 2])
        self.assertEqual(page.tasks[0].status, "running")

    def test_task_lost_by_daemon_is_marked_interrupted_not_zombie(self) -> None:
        page = _make_page_stub([_task(1, "running")])
        UploadPage._on_snapshot(page, {"tasks": []})
        self.assertEqual(page.tasks[0].status, "interrupted")
        self.assertIn("守护进程", page.tasks[0].error)

    def test_next_task_id_never_collides_after_merge(self) -> None:
        page = _make_page_stub([_task(7)])
        UploadPage._on_snapshot(page, {"tasks": [_snapshot_of(_task(3))]})
        self.assertGreater(page._next_task_id, 7)


class GuiHeartbeatTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_heartbeat_interval_beats_launcher_timeout(self) -> None:
        self.assertLess(GUI_HEARTBEAT_INTERVAL_SEC, launcher.HEARTBEAT_TIMEOUT_SEC)

    def test_send_heartbeat_writes_heartbeat_frame(self) -> None:
        client = RuntimeClient()
        sock = FakeSocket()
        client._sock = sock  # noqa: SLF001
        client._connected = True  # noqa: SLF001
        client._send_heartbeat()  # noqa: SLF001
        frame = json.loads(sock.buffer.decode("utf-8").strip())
        self.assertEqual(frame.get("type"), "heartbeat")

    def test_send_heartbeat_noop_when_disconnected(self) -> None:
        client = RuntimeClient()
        sock = FakeSocket()
        client._sock = sock  # noqa: SLF001
        client._connected = False  # noqa: SLF001
        client._send_heartbeat()  # noqa: SLF001
        self.assertEqual(sock.buffer, b"")


if __name__ == "__main__":
    unittest.main()
