"""现场录制数据上传的图形界面。"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
import os
from pathlib import Path
import subprocess
import threading
import time

from PyQt6.QtCore import QThread, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from program.upload import (
    STATIONS,
    RecordingInfo,
    UploadLedger,
    UploadSettings,
    UploadTask,
    discover_recordings,
    execute_upload_task,
    format_size,
    normalize_date,
    remote_directory,
    stop_process,
)


PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


class RecordingScanWorker(QThread):
    succeeded = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, root: Path, minimum_bytes: int, parent=None) -> None:
        super().__init__(parent)
        self.root = root
        self.minimum_bytes = minimum_bytes

    def run(self) -> None:
        try:
            self.succeeded.emit(discover_recordings(self.root, self.minimum_bytes))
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
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.tasks = tasks
        self.settings = settings
        self.ledger = ledger
        self.events = {task.task_id: threading.Event() for task in tasks}
        self.processes: dict[int, subprocess.Popen] = {}
        self.process_lock = threading.Lock()
        self.last_flush: dict[int, float] = {}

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
        event = self.events[task.task_id]
        if event.is_set():
            task.status = "cancelled"
            task.ended_at = _now()
            self._update(task, "任务已取消", True)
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
        results: list[dict[str, object]] = []
        with ThreadPoolExecutor(max_workers=self.settings.max_parallel) as pool:
            futures = [pool.submit(self._run_task, task) for task in self.tasks]
            for future in as_completed(futures):
                try:
                    results.append(future.result())
                except Exception as exc:
                    results.append({"status": "failed", "error": str(exc)})
        self.queue_done.emit(results)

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
        for task_id in task_ids:
            if task_id in self.events:
                self.events[task_id].set()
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
        self.cancel_tasks(set(self.events))


class UploadPage(QWidget):
    navigate_requested = pyqtSignal(str)
    STATUS_TEXT = {
        "pending": "等待",
        "running": "上传中",
        "paused": "已暂停",
        "completed": "完成",
        "failed": "失败",
        "cancelled": "已取消",
        "interrupted": "异常中断",
    }

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.tasks: list[UploadTask] = []
        self.scan_worker: RecordingScanWorker | None = None
        self.worker: UploadQueueWorker | None = None
        self._next_task_id = 1
        self._build_ui()
        self._load_ledger(mark_interrupted=True)

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 18, 22, 18)
        layout.setSpacing(10)
        title = QLabel("00 数据上传与入库", self)
        title.setObjectName("title")
        layout.addWidget(title)
        subtitle = QLabel(
            "扫描现场录制目录，按摊位归类上传；小 Bag 自动排除，rsync 支持续传，"
            "全过程写入 CSV 台账。现场源盘保持只读。",
            self,
        )
        subtitle.setObjectName("subtitle")
        subtitle.setWordWrap(True)
        layout.addWidget(subtitle)
        layout.addWidget(self._build_settings())
        self.tabs = QTabWidget(self)
        self.tabs.addTab(self._build_queue_tab(), "上传队列")
        self.tabs.addTab(self._build_history_tab(), "历史台账")
        layout.addWidget(self.tabs, 1)

    def _build_settings(self) -> QGroupBox:
        group = QGroupBox("上传目标与归类", self)
        layout = QVBoxLayout(group)
        form = QFormLayout()
        server = QHBoxLayout()
        self.user_edit = QLineEdit(os.environ.get("RSYNC_SERVER_USER", "user"))
        self.user_edit.setMaximumWidth(120)
        server.addWidget(QLabel("用户"))
        server.addWidget(self.user_edit)
        self.host_edit = QLineEdit(
            os.environ.get("RSYNC_SERVER_HOST", "192.168.10.59")
        )
        server.addWidget(QLabel("地址"))
        server.addWidget(self.host_edit, 1)
        self.port_spin = QSpinBox(self)
        self.port_spin.setRange(1, 65535)
        self.port_spin.setValue(int(os.environ.get("RSYNC_SERVER_PORT", "22")))
        server.addWidget(QLabel("端口"))
        server.addWidget(self.port_spin)
        form.addRow("SSH 服务器", server)
        self.remote_edit = QLineEdit(
            os.environ.get("RSYNC_REMOTE_ROOT", "/data/shijijingyuan")
        )
        form.addRow("服务器文件树", self.remote_edit)
        classify = QHBoxLayout()
        self.station_combo = QComboBox(self)
        for station in STATIONS:
            self.station_combo.addItem(station.name, station.station_id)
        classify.addWidget(self.station_combo, 2)
        classify.addWidget(QLabel("日期覆盖"))
        self.date_edit = QLineEdit(self)
        self.date_edit.setPlaceholderText("留空：从录制目录名读取")
        classify.addWidget(self.date_edit, 1)
        form.addRow("新任务归类", classify)
        self.comment_edit = QLineEdit(self)
        self.comment_edit.setPlaceholderText("可选：批次、采集人员或现场备注")
        form.addRow("任务备注", self.comment_edit)
        layout.addLayout(form)
        options = QHBoxLayout()
        options.addWidget(QLabel("过滤小于"))
        self.minimum_spin = QDoubleSpinBox(self)
        self.minimum_spin.setRange(0, 100)
        self.minimum_spin.setDecimals(2)
        self.minimum_spin.setValue(float(os.environ.get("UPLOAD_BAG_MIN_GB", "1")))
        self.minimum_spin.setSuffix(" GiB 的 Bag")
        options.addWidget(self.minimum_spin)
        options.addWidget(QLabel("并发"))
        self.parallel_spin = QSpinBox(self)
        self.parallel_spin.setRange(1, 8)
        self.parallel_spin.setValue(2)
        options.addWidget(self.parallel_spin)
        options.addWidget(QLabel("台账"))
        self.ledger_edit = QLineEdit(
            str((PROJECT_ROOT / "reports" / "upload_log.csv").resolve())
        )
        self.ledger_edit.editingFinished.connect(self._load_ledger)
        options.addWidget(self.ledger_edit, 1)
        self.ledger_button = QPushButton("选择…", self)
        self.ledger_button.clicked.connect(self._choose_ledger)
        options.addWidget(self.ledger_button)
        layout.addLayout(options)
        return group

    def _build_queue_tab(self) -> QWidget:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        buttons = QHBoxLayout()
        self.add_button = QPushButton("添加录制目录…", page)
        self.add_button.clicked.connect(self._choose_recording)
        buttons.addWidget(self.add_button)
        self.scan_button = QPushButton("扫描根目录…", page)
        self.scan_button.clicked.connect(self._choose_root)
        buttons.addWidget(self.scan_button)
        self.media_button = QPushButton("扫描移动硬盘 /media", page)
        self.media_button.clicked.connect(self._scan_media)
        buttons.addWidget(self.media_button)
        self.remove_button = QPushButton("移除选中", page)
        self.remove_button.clicked.connect(self._remove_selected)
        buttons.addWidget(self.remove_button)
        buttons.addStretch(1)
        self.scan_status = QLabel("尚未扫描", page)
        self.scan_status.setObjectName("subtitle")
        buttons.addWidget(self.scan_status)
        layout.addLayout(buttons)
        self.queue_table = QTableWidget(0, 8, page)
        self.queue_table.setHorizontalHeaderLabels(
            ["状态", "录制目录", "日期", "摊位", "Bag", "源数据", "进度", "当前文件"]
        )
        self.queue_table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.queue_table.setSelectionMode(
            QAbstractItemView.SelectionMode.ExtendedSelection
        )
        self.queue_table.setEditTriggers(
            QAbstractItemView.EditTrigger.NoEditTriggers
        )
        self.queue_table.setAlternatingRowColors(True)
        self.queue_table.verticalHeader().setVisible(False)
        header = self.queue_table.horizontalHeader()
        for column in (0, 2, 4, 5, 6):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        for column in (1, 3, 7):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.queue_table, 1)
        actions = QHBoxLayout()
        self.retry_button = QPushButton("重试失败任务", page)
        self.retry_button.clicked.connect(self._retry_failed)
        actions.addWidget(self.retry_button)
        self.pause_button = QPushButton("暂停选中", page)
        self.pause_button.clicked.connect(self._pause)
        actions.addWidget(self.pause_button)
        self.resume_button = QPushButton("继续选中", page)
        self.resume_button.clicked.connect(self._resume)
        actions.addWidget(self.resume_button)
        self.cancel_button = QPushButton("取消选中", page)
        self.cancel_button.clicked.connect(self._cancel)
        actions.addWidget(self.cancel_button)
        actions.addStretch(1)
        next_button = QPushButton("下一步：全流程调度", page)
        next_button.clicked.connect(lambda: self.navigate_requested.emit("workflow"))
        actions.addWidget(next_button)
        self.start_button = QPushButton("开始选中 / 全部待上传", page)
        self.start_button.setObjectName("primaryButton")
        self.start_button.clicked.connect(self._start)
        actions.addWidget(self.start_button)
        layout.addLayout(actions)
        self.log = QPlainTextEdit(page)
        self.log.setReadOnly(True)
        self.log.setMaximumHeight(120)
        self.log.setPlaceholderText("扫描和上传日志")
        layout.addWidget(self.log)
        self._set_control_buttons(False)
        return page

    def _build_history_tab(self) -> QWidget:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        row = QHBoxLayout()
        note = QLabel("台账记录输入、归类、耗时、传输量和异常。", page)
        note.setObjectName("subtitle")
        row.addWidget(note, 1)
        refresh = QPushButton("刷新台账", page)
        refresh.clicked.connect(self._refresh_history)
        row.addWidget(refresh)
        open_button = QPushButton("打开 CSV", page)
        open_button.clicked.connect(self._open_ledger)
        row.addWidget(open_button)
        layout.addLayout(row)
        self.history_table = QTableWidget(0, 8, page)
        self.history_table.setHorizontalHeaderLabels(
            ["ID", "状态", "录制目录", "摊位", "日期", "开始时间", "耗时/秒", "异常"]
        )
        self.history_table.setEditTriggers(
            QAbstractItemView.EditTrigger.NoEditTriggers
        )
        self.history_table.setAlternatingRowColors(True)
        self.history_table.verticalHeader().setVisible(False)
        header = self.history_table.horizontalHeader()
        for column in (0, 1, 4, 5, 6):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        for column in (2, 3, 7):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.history_table)
        return page

    def _minimum_bytes(self) -> int:
        return int(self.minimum_spin.value() * 1024**3)

    def _settings(self) -> UploadSettings:
        settings = UploadSettings(
            server_user=self.user_edit.text().strip(),
            server_host=self.host_edit.text().strip(),
            server_port=self.port_spin.value(),
            remote_root=self.remote_edit.text().strip(),
            minimum_bag_bytes=self._minimum_bytes(),
            max_parallel=self.parallel_spin.value(),
            ledger_path=Path(self.ledger_edit.text().strip()),
        )
        settings.validate()
        return settings

    def _choose_recording(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "选择录制目录", "")
        if path:
            self._scan(Path(path))

    def _choose_root(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "选择待扫描根目录", "")
        if path:
            self._scan(Path(path))

    def _scan_media(self) -> None:
        user = os.environ.get("USER") or os.environ.get("LOGNAME") or ""
        root = Path("/media") / user
        if not root.is_dir():
            QMessageBox.warning(self, "未找到移动硬盘", f"目录不存在：{root}")
        else:
            self._scan(root)

    def _scan(self, root: Path) -> None:
        if self.scan_worker is not None and self.scan_worker.isRunning():
            return
        self.scan_status.setText(f"正在扫描：{root}")
        self._set_scan_buttons(False)
        self.scan_worker = RecordingScanWorker(root, self._minimum_bytes(), self)
        self.scan_worker.succeeded.connect(self._scan_succeeded)
        self.scan_worker.failed.connect(self._scan_failed)
        self.scan_worker.finished.connect(self._scan_finished)
        self.scan_worker.start()

    def _scan_succeeded(self, payload: object) -> None:
        recordings = payload if isinstance(payload, list) else []
        override_text = self.date_edit.text().strip()
        override = normalize_date(override_text) if override_text else None
        if override_text and not override:
            QMessageBox.warning(self, "日期无效", "日期覆盖无效，本次使用目录名日期。")
        station_id = str(self.station_combo.currentData())
        existing = {str(task.source_path.resolve()) for task in self.tasks}
        completed = self.ledger.completed_paths()
        added = duplicate = done = 0
        for info in recordings:
            if not isinstance(info, RecordingInfo):
                continue
            source = str(info.path.resolve())
            if source in existing:
                duplicate += 1
                continue
            if source in completed:
                done += 1
                continue
            self.tasks.append(
                UploadTask(
                    task_id=self._next_task_id,
                    source_path=info.path,
                    station_id=station_id,
                    shoot_date=override or info.shoot_date,
                    disk_name=info.disk_name,
                    comment=self.comment_edit.text().strip(),
                    bag_count=info.bag_count,
                    source_bytes=info.total_bytes,
                    filtered_bags=info.small_bag_count,
                )
            )
            self._next_task_id += 1
            existing.add(source)
            added += 1
        self._refresh_queue()
        self.scan_status.setText(f"新增 {added} · 重复 {duplicate} · 已完成 {done}")
        self.log.appendPlainText(
            f"扫描发现 {len(recordings)} 个录制目录，新增 {added} 个任务。"
        )

    def _scan_failed(self, message: str) -> None:
        self.scan_status.setText("扫描失败")
        QMessageBox.critical(self, "扫描失败", message)

    def _scan_finished(self) -> None:
        self._set_scan_buttons(True)
        worker = self.scan_worker
        self.scan_worker = None
        if worker:
            worker.deleteLater()

    def _set_scan_buttons(self, enabled: bool) -> None:
        for widget in (self.add_button, self.scan_button, self.media_button):
            widget.setEnabled(enabled)

    def _selected_rows(self) -> set[int]:
        return {index.row() for index in self.queue_table.selectedIndexes()}

    def _selected_ids(self) -> set[int]:
        return {
            self.tasks[row].task_id
            for row in self._selected_rows()
            if 0 <= row < len(self.tasks)
        }

    def _remove_selected(self) -> None:
        if self.is_running():
            return
        for row in sorted(self._selected_rows(), reverse=True):
            self.tasks.pop(row)
        self._refresh_queue()

    def _retry_failed(self) -> None:
        selected = self._selected_rows()
        for row, task in enumerate(self.tasks):
            if task.status in {"failed", "cancelled", "interrupted"} and (
                not selected or row in selected
            ):
                task.status = "pending"
                task.progress = 0
                task.error = ""
                task.current_file = ""
        self._refresh_queue()

    def _start(self) -> None:
        if self.is_running():
            return
        try:
            settings = self._settings()
        except Exception as exc:
            QMessageBox.warning(self, "上传配置无效", str(exc))
            return
        selected = self._selected_rows()
        runnable = [
            task
            for row, task in enumerate(self.tasks)
            if task.status == "pending" and (not selected or row in selected)
        ]
        if not runnable:
            QMessageBox.information(self, "没有任务", "请先扫描并添加录制目录。")
            return
        try:
            for task in runnable:
                task.validate()
        except Exception as exc:
            QMessageBox.warning(self, "任务无效", str(exc))
            return
        self.ledger = UploadLedger(settings.ledger_path)
        self._set_running(True)
        self.log.appendPlainText(
            f"开始上传 {len(runnable)} 个任务，并发数 {settings.max_parallel}。"
        )
        self.worker = UploadQueueWorker(runnable, settings, self.ledger, self)
        self.worker.task_updated.connect(self._task_updated)
        self.worker.queue_done.connect(self._queue_done)
        self.worker.finished.connect(self._worker_finished)
        self.worker.start()

    def _set_running(self, running: bool) -> None:
        settings = (
            self.user_edit,
            self.host_edit,
            self.port_spin,
            self.remote_edit,
            self.station_combo,
            self.date_edit,
            self.comment_edit,
            self.minimum_spin,
            self.parallel_spin,
            self.ledger_edit,
            self.ledger_button,
            self.add_button,
            self.scan_button,
            self.media_button,
            self.remove_button,
            self.retry_button,
            self.start_button,
        )
        for widget in settings:
            widget.setEnabled(not running)
        self._set_control_buttons(running)

    def _set_control_buttons(self, enabled: bool) -> None:
        for widget in (self.pause_button, self.resume_button, self.cancel_button):
            widget.setEnabled(enabled)

    def _task_updated(self, payload: object, message: str) -> None:
        if not isinstance(payload, dict):
            return
        task_id = int(payload.get("task_id", 0))
        task = next((task for task in self.tasks if task.task_id == task_id), None)
        if task is None:
            return
        for key in (
            "status", "progress", "speed", "eta", "transferred",
            "transferred_bytes", "current_file", "error", "filtered_bags",
            "started_at", "ended_at", "remote_path",
        ):
            if key in payload:
                setattr(task, key, payload[key])
        self._refresh_row(self.tasks.index(task))
        if message:
            self.log.appendPlainText(f"[{task.source_path.name}] {message}")

    def _queue_done(self, payload: object) -> None:
        results = payload if isinstance(payload, list) else []
        counts = {
            status: sum(1 for row in results if row.get("status") == status)
            for status in ("completed", "failed", "cancelled")
        }
        message = (
            f"队列结束：完成 {counts['completed']}，失败 {counts['failed']}，"
            f"取消 {counts['cancelled']}。"
        )
        self.scan_status.setText(message)
        self.log.appendPlainText(message)
        self._refresh_history()

    def _worker_finished(self) -> None:
        self._set_running(False)
        worker = self.worker
        self.worker = None
        if worker:
            worker.deleteLater()

    def _pause(self) -> None:
        if self.worker:
            ids = self._selected_ids() or {
                task.task_id for task in self.tasks if task.status == "running"
            }
            self.worker.pause_tasks(ids)

    def _resume(self) -> None:
        if self.worker:
            ids = self._selected_ids() or {
                task.task_id for task in self.tasks if task.status == "paused"
            }
            self.worker.resume_tasks(ids)

    def _cancel(self) -> None:
        if not self.worker:
            return
        ids = self._selected_ids()
        if not ids:
            QMessageBox.information(self, "选择任务", "请先选择要取消的任务。")
            return
        self.worker.cancel_tasks(ids)

    def _refresh_queue(self) -> None:
        self.queue_table.setRowCount(len(self.tasks))
        for row in range(len(self.tasks)):
            self._refresh_row(row)

    def _refresh_row(self, row: int) -> None:
        task = self.tasks[row]
        filtered = f" / 过滤 {task.filtered_bags}" if task.filtered_bags else ""
        values = (
            self.STATUS_TEXT.get(task.status, task.status),
            str(task.source_path),
            task.shoot_date,
            task.station.name,
            f"{task.bag_count}{filtered}",
            format_size(task.source_bytes),
        )
        for column, value in enumerate(values):
            item = self.queue_table.item(row, column) or QTableWidgetItem()
            item.setText(str(value))
            if column == 0:
                item.setToolTip(task.error)
            self.queue_table.setItem(row, column, item)
        progress = self.queue_table.cellWidget(row, 6)
        if not isinstance(progress, QProgressBar):
            progress = QProgressBar(self.queue_table)
            progress.setRange(0, 1000)
            self.queue_table.setCellWidget(row, 6, progress)
        progress.setValue(round(float(task.progress) * 10))
        progress.setFormat(f"{float(task.progress):.1f}%")
        current = f"{task.speed} · {task.current_file}" if task.speed else task.current_file
        item = self.queue_table.item(row, 7) or QTableWidgetItem()
        item.setText(current)
        self.queue_table.setItem(row, 7, item)

    def _choose_ledger(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "选择上传台账", self.ledger_edit.text(), "CSV 文件 (*.csv)"
        )
        if path:
            selected = Path(path)
            if selected.suffix.lower() != ".csv":
                selected = selected.with_suffix(".csv")
            self.ledger_edit.setText(str(selected.resolve()))
            self._load_ledger()

    def _load_ledger(self, mark_interrupted: bool = False) -> None:
        value = self.ledger_edit.text().strip()
        if not value:
            return
        self.ledger = UploadLedger(Path(value))
        if mark_interrupted:
            count = self.ledger.mark_unfinished_interrupted()
            if count:
                self.log.appendPlainText(f"已标记 {count} 个上次异常中断的任务。")
        self._next_task_id = max(self._next_task_id, self.ledger.next_task_id())
        self._refresh_history()

    def _refresh_history(self) -> None:
        rows = list(reversed(self.ledger.rows()))
        self.history_table.setRowCount(len(rows))
        for row_number, row in enumerate(rows):
            values = (
                row.get("task_id", ""),
                self.STATUS_TEXT.get(row.get("status", ""), row.get("status", "")),
                row.get("source_path", ""),
                row.get("station_name", ""),
                row.get("shoot_date", ""),
                row.get("started_at", ""),
                row.get("duration_sec", ""),
                row.get("error", ""),
            )
            for column, value in enumerate(values):
                self.history_table.setItem(
                    row_number, column, QTableWidgetItem(str(value))
                )

    def _open_ledger(self) -> None:
        if not self.ledger.path.is_file():
            QMessageBox.information(
                self, "台账尚未生成", f"文件不存在：{self.ledger.path}"
            )
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.ledger.path)))

    def is_running(self) -> bool:
        return self.worker is not None and self.worker.isRunning()

    def cancel_all(self) -> None:
        if self.worker:
            self.worker.cancel_all()
