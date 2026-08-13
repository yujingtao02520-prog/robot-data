"""数据上传页面：只负责界面状态与用户操作编排。"""
from __future__ import annotations

from datetime import datetime
import os
from pathlib import Path

from PyQt6.QtCore import QItemSelectionModel, Qt, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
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
    DEFAULT_DEVICE_STATION_MAP_PATH,
    STATIONS,
    STATION_BY_ID,
    DirectoryFilter,
    DiskInfo,
    RecordingInfo,
    LEGACY_LOG_PATH,
    UploadInstanceLock,
    UploadLedger,
    UploadPrefs,
    UploadSettings,
    UploadTask,
    format_size,
    load_device_station_map,
    list_media_disks,
    normalize_date,
    recognize_device_station,
    upload_task_from_row,
)
from program.gui.upload.dialogs import CrossDiskDialog, DiskDetailDialog
from program.gui.upload.ntfs_dialog import NtfsRepairDialog
from program.gui.upload.workers import RecordingScanWorker, UploadQueueWorker


PROJECT_ROOT = Path(__file__).resolve().parents[3]


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def station_reference_map(rows: list[dict[str, str]]) -> dict[str, str]:
    """按来源路径/目录名选择最可信的历史摊位映射。"""
    choices: dict[str, tuple[tuple[int, int, int], str]] = {}
    status_priority = {"completed": 3, "failed": 2, "interrupted": 2, "cancelled": 1}
    for row in rows:
        station_id = str(row.get("station_id", ""))
        source_value = row.get("source_path", "")
        if station_id not in STATION_BY_ID or not source_value:
            continue
        try:
            task_id = int(row.get("task_id") or 0)
        except (TypeError, ValueError):
            task_id = 0
        score = (
            status_priority.get(row.get("status", ""), 0),
            1 if not row.get("restored_from") else 0,
            task_id,
        )
        source = Path(source_value).expanduser()
        for key in (str(source.resolve()), source.name):
            if key not in choices or score > choices[key][0]:
                choices[key] = (score, station_id)
    return {key: value[1] for key, value in choices.items()}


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
        self.runtime_client = None  # 由 MainWindow 注入；可用时优先走 daemon
        self._daemon_running = False
        self._next_task_id = 1
        self._upload_lock = UploadInstanceLock()
        self._history_rows: list[dict[str, str]] = []
        self.prefs = UploadPrefs(PROJECT_ROOT / "reports" / "upload_prefs.json")
        self._disks: list[DiskInfo] = []
        self._build_ui()
        self._refresh_disk_combo()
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
            "全过程写入 CSV 台账，并可兼容旧 TUI 的 .upload_success 标记。",
            self,
        )
        subtitle.setObjectName("subtitle")
        subtitle.setWordWrap(True)
        layout.addWidget(subtitle)
        layout.addWidget(self._build_settings())
        dashboard = QGroupBox("上传调度状态", self)
        dashboard_layout = QHBoxLayout(dashboard)
        self.summary_label = QLabel("总数 0 · 上传 0 · 排队 0 · 完成 0 · 失败 0 · 暂停 0", dashboard)
        self.summary_label.setObjectName("moduleScope")
        dashboard_layout.addWidget(self.summary_label, 1)
        self.scheduler_label = QLabel("调度未启动", dashboard)
        self.scheduler_label.setObjectName("subtitle")
        dashboard_layout.addWidget(self.scheduler_label)
        layout.addWidget(dashboard)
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
            os.environ.get("RSYNC_REMOTE_ROOT", "/data/litchi_data")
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
        self.parallel_spin.valueChanged.connect(self._parallel_changed)
        options.addWidget(self.parallel_spin)
        self.marker_check = QCheckBox("写入旧 .upload_success", self)
        self.marker_check.setChecked(os.environ.get("UPLOAD_WRITE_SUCCESS_MARKER", "1") != "0")
        self.marker_check.setToolTip("复刻旧 TUI：上传成功后在源目录写入 .upload_success。取消勾选可保持源盘只读。")
        options.addWidget(self.marker_check)
        options.addWidget(QLabel("台账"))
        self.ledger_edit = QLineEdit(
            str(LEGACY_LOG_PATH.expanduser().resolve())
        )
        self.ledger_edit.editingFinished.connect(self._load_ledger)
        options.addWidget(self.ledger_edit, 1)
        self.ledger_button = QPushButton("选择…", self)
        self.ledger_button.clicked.connect(self._choose_ledger)
        options.addWidget(self.ledger_button)
        layout.addLayout(options)
        identity_row = QHBoxLayout()
        identity_note = QLabel(
            "设备号自动归类：扫描 JSON 后自动选择店铺/摊位；未知或冲突项可在预览表中人工修改。",
            self,
        )
        identity_note.setObjectName("subtitle")
        identity_row.addWidget(identity_note, 1)
        identity_button = QPushButton("打开设备映射 JSON", self)
        identity_button.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(DEFAULT_DEVICE_STATION_MAP_PATH)))
        )
        identity_row.addWidget(identity_button)
        layout.addLayout(identity_row)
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
        self.media_button = QPushButton("跨盘批量选择…", page)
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
        disk_bar = QHBoxLayout()
        disk_bar.addWidget(QLabel("U盘：", page))
        self.disk_combo = QComboBox(page)
        self.disk_combo.setMinimumWidth(280)
        disk_bar.addWidget(self.disk_combo, 1)
        self.refresh_disk_button = QPushButton("刷新盘列表", page)
        self.refresh_disk_button.clicked.connect(self._refresh_disk_combo)
        disk_bar.addWidget(self.refresh_disk_button)
        self.ntfs_repair_button = QPushButton("修复未挂载NTFS盘…", page)
        self.ntfs_repair_button.clicked.connect(self._open_ntfs_repair)
        disk_bar.addWidget(self.ntfs_repair_button)
        self.scan_disk_button = QPushButton("扫描选中U盘", page)
        self.scan_disk_button.clicked.connect(self._scan_selected_disk)
        disk_bar.addWidget(self.scan_disk_button)
        layout.addLayout(disk_bar)
        view_bar = QHBoxLayout()
        view_bar.addWidget(QLabel("队列显示：", page))
        self.queue_filter_combo = QComboBox(page)
        self.queue_filter_combo.addItem("待上传 / 上传中", "actionable")
        self.queue_filter_combo.addItem("仅等待", "pending")
        self.queue_filter_combo.addItem("异常任务", "problem")
        self.queue_filter_combo.addItem("已完成", "completed")
        self.queue_filter_combo.addItem("全部任务", "all")
        self.queue_filter_combo.currentIndexChanged.connect(self._apply_queue_filter)
        view_bar.addWidget(self.queue_filter_combo)
        self.select_pending_button = QPushButton("选中全部待上传", page)
        self.select_pending_button.clicked.connect(self._select_all_pending)
        view_bar.addWidget(self.select_pending_button)
        self.clear_selection_button = QPushButton("清除选择", page)
        view_bar.addWidget(self.clear_selection_button)
        view_bar.addStretch(1)
        self.queue_view_label = QLabel("显示 0 / 0", page)
        self.queue_view_label.setObjectName("subtitle")
        view_bar.addWidget(self.queue_view_label)
        layout.addLayout(view_bar)
        self.queue_table = QTableWidget(0, 12, page)
        self.clear_selection_button.clicked.connect(self.queue_table.clearSelection)
        self.queue_table.setHorizontalHeaderLabels(
            ["ID", "状态", "录制目录", "日期", "摊位", "Bag", "源数据",
             "进度", "速度", "已传 / ETA", "当前文件", "备注 / 错误"]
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
        for column in (0, 1, 3, 5, 6, 7, 8, 9):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        for column in (2, 4, 10, 11):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.queue_table, 1)
        actions = QHBoxLayout()
        self.retry_button = QPushButton("重试失败 / 取消 / 中断", page)
        self.retry_button.setToolTip(
            "把失败、已取消、异常中断的任务重置为待上传重新排队"
            "（rsync 续传，不重传已完成部分）。不选行=恢复全部，选中=仅恢复选中。"
        )
        self.retry_button.clicked.connect(self._retry_failed)
        actions.addWidget(self.retry_button)
        self.pause_button = QPushButton("暂停选中", page)
        self.pause_button.setToolTip("暂停选中的运行中任务（不选=暂停全部运行中）。")
        self.pause_button.clicked.connect(self._pause)
        actions.addWidget(self.pause_button)
        self.resume_button = QPushButton("继续选中", page)
        self.resume_button.setToolTip("恢复已暂停的任务，原上传进程接续运行（不选=继续全部已暂停）。")
        self.resume_button.clicked.connect(self._resume)
        actions.addWidget(self.resume_button)
        self.pause_all_button = QPushButton("全部暂停", page)
        self.pause_all_button.clicked.connect(self._pause_all)
        actions.addWidget(self.pause_all_button)
        self.resume_all_button = QPushButton("全部恢复", page)
        self.resume_all_button.clicked.connect(self._resume_all)
        actions.addWidget(self.resume_all_button)
        self.cancel_button = QPushButton("取消选中", page)
        self.cancel_button.setToolTip("取消选中任务：运行中的终止进程，待上传的标记为已取消。")
        self.cancel_button.clicked.connect(self._cancel)
        actions.addWidget(self.cancel_button)
        actions.addStretch(1)
        next_button = QPushButton("下一步：全流程调度", page)
        next_button.clicked.connect(lambda: self.navigate_requested.emit("workflow"))
        actions.addWidget(next_button)
        self.start_selected_button = QPushButton("仅上传选中", page)
        self.start_selected_button.setToolTip(
            "只运行表格中明确选中的待上传任务；处理完后自动退出本轮调度。"
        )
        self.start_selected_button.clicked.connect(self._start_selected)
        actions.addWidget(self.start_selected_button)
        self.start_button = QPushButton("开始全部待上传", page)
        self.start_button.setObjectName("primaryButton")
        self.start_button.setToolTip(
            "忽略表格选择，运行全部待上传任务；运行中新增任务也会自动进入队列。"
        )
        self.start_button.clicked.connect(self._start_all)
        actions.addWidget(self.start_button)
        self.safe_stop_button = QPushButton("安全停止调度", page)
        self.safe_stop_button.setToolTip("复刻 TUI 的 q：未完成任务标记为中断，之后可从历史恢复。")
        self.safe_stop_button.clicked.connect(self._safe_stop)
        actions.addWidget(self.safe_stop_button)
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
        import_button = QPushButton("合并其他/旧台账…", page)
        import_button.clicked.connect(self._import_ledger)
        row.addWidget(import_button)
        restore_button = QPushButton("恢复选中", page)
        restore_button.clicked.connect(self._restore_selected_history)
        row.addWidget(restore_button)
        restore_all_button = QPushButton("恢复全部可用失败/中断", page)
        restore_all_button.clicked.connect(self._restore_all_history)
        row.addWidget(restore_all_button)
        layout.addLayout(row)
        self.history_table = QTableWidget(0, 11, page)
        self.history_table.setHorizontalHeaderLabels(
            ["ID", "状态", "录制目录", "摊位", "日期", "开始时间",
             "耗时/秒", "已传", "备注", "恢复自", "异常"]
        )
        self.history_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.history_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.history_table.setEditTriggers(
            QAbstractItemView.EditTrigger.NoEditTriggers
        )
        self.history_table.setAlternatingRowColors(True)
        self.history_table.verticalHeader().setVisible(False)
        header = self.history_table.horizontalHeader()
        for column in (0, 1, 4, 5, 6, 7, 9):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        for column in (2, 3, 8, 10):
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
            write_success_marker=self.marker_check.isChecked(),
        )
        settings.validate()
        return settings

    # ---- daemon 运行时（runtime_client 可用时优先；不可用回退本地 worker）----
    def _runtime_ready(self) -> bool:
        client = self.runtime_client
        return client is not None and getattr(client, "is_connected", False)

    def _daemon_command(self, type_, data=None, *, timeout=5.0):
        if not self._runtime_ready():
            return None
        return self.runtime_client.send_command(type_, data or {}, timeout=timeout)

    def _on_snapshot(self, data: dict) -> None:
        """daemon 的 query_state/重连快照：合并重建 tasks 镜像。

        daemon 返回的任务以其为准；本地已加入但尚未送入 daemon 的任务必须保留，
        否则每次重连（launcher 心跳剔除、launcher 重启等）都会把用户刚扫描
        加入的队列清空。daemon 侧已丢失的非 pending 任务标记为 interrupted，
        避免留下永远等不到状态更新的僵尸行。
        """
        daemon_tasks = [UploadTask.from_snapshot(s) for s in (data or {}).get("tasks", [])]
        daemon_ids = {task.task_id for task in daemon_tasks}
        kept: list[UploadTask] = []
        for task in self.tasks:
            if task.task_id in daemon_ids:
                continue
            if task.status != "pending":
                task.status = "interrupted"
                task.error = task.error or "上传守护进程已丢失该任务，请移除后重新加入队列"
            kept.append(task)
        self.tasks = daemon_tasks + kept
        if self.tasks:
            self._next_task_id = max(self._next_task_id, max(t.task_id for t in self.tasks) + 1)
        self._reload_ledger()
        self._refresh_queue()
        self._refresh_history()

    def _reload_ledger(self) -> None:
        try:
            self.ledger.reload()
        except Exception:
            pass

    def _choose_recording(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "选择录制目录", "")
        if not path:
            return
        source = Path(path)
        fallback = normalize_date(self.date_edit.text().strip()) if self.date_edit.text().strip() else None
        if not fallback:
            import re as _re
            match = _re.search(r"(20\d{6})", source.name)
            fallback = normalize_date(match.group(1)) if match else None
        if not fallback:
            value, accepted = QInputDialog.getText(
                self,
                "输入拍摄日期",
                "该目录名没有日期，请输入 YYYYMMDD 或 YYYY-MM-DD：",
            )
            if not accepted:
                return
            fallback = normalize_date(value)
            if fallback is None:
                QMessageBox.warning(self, "日期无效", "无法识别拍摄日期。")
                return
        self._scan(source, include_root=True, fallback_date=fallback)

    def _choose_root(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "选择待扫描根目录", "")
        if path:
            self._scan(Path(path))

    def _queued_paths(self) -> set[str]:
        return {str(task.source_path.resolve()) for task in self.tasks}

    def _known_station_references(self) -> dict[str, str]:
        references = station_reference_map(self.ledger.rows())
        legacy_project = PROJECT_ROOT / "reports" / "upload_log.csv"
        if legacy_project.resolve() != self.ledger.path:
            # 项目旧台账保存了 GUI 改版前的摊位分配，作为迁移时的优先参考。
            references.update(station_reference_map(UploadLedger(legacy_project).rows()))
        return references

    def _scan_media(self) -> None:
        disks = list_media_disks()
        if not disks:
            QMessageBox.warning(
                self, "未找到移动硬盘", "未检测到 /media 下的挂载盘，可使用“添加录制目录”。"
            )
            return
        dialog = CrossDiskDialog(
            disks,
            self.ledger.completed_paths(),
            self._minimum_bytes(),
            self.prefs.default_filter(),
            queued=self._queued_paths(),
            default_station_id=str(self.station_combo.currentData()),
            known_stations=self._known_station_references(),
            device_station_map=load_device_station_map(),
            parent=self,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        added, duplicate, done = self._add_recordings(
            dialog.selected, station_by_path=dialog.selected_stations
        )
        self.scan_status.setText(f"跨盘新增 {added} · 重复 {duplicate} · 已完成 {done}")
        self.log.appendPlainText(
            f"跨 {len(disks)} 个U盘选择 {len(dialog.selected)} 个目录，新增 {added}。"
        )

    def _task_paths_on_disk(self, disk: DiskInfo) -> list[str]:
        root = disk.path.resolve()
        paths: list[str] = []
        for task in self.tasks:
            source = task.source_path.resolve()
            try:
                source.relative_to(root)
            except ValueError:
                continue
            paths.append(str(source))
        return paths

    def _refresh_disk_combo(
        self, _checked: bool = False, *, update_status: bool = True
    ) -> None:
        """刷新移动盘并保留当前选择，同时显示每块盘已加入的任务数。"""
        previous = self.disk_combo.currentData()
        self.disk_combo.clear()
        self.disk_combo.addItem("（请选择U盘）", None)
        disks = list_media_disks()
        self._disks = disks
        for disk in disks:
            task_paths = self._task_paths_on_disk(disk)
            queue_text = (
                f"✓ 已加入队列 {len(task_paths)} 个" if task_paths else "未加入队列"
            )
            label = (
                f"{queue_text} · {disk.label} · 总 {format_size(disk.total_bytes)}"
                f" · 可用 {format_size(disk.free_bytes)}"
            )
            self.disk_combo.addItem(label, str(disk.path))
            if task_paths:
                self.disk_combo.setItemData(
                    self.disk_combo.count() - 1,
                    "\n".join(task_paths),
                    Qt.ItemDataRole.ToolTipRole,
                )
        if previous:
            previous_index = self.disk_combo.findData(previous)
            if previous_index >= 0:
                self.disk_combo.setCurrentIndex(previous_index)

        if update_status:
            if disks:
                queued_disks = sum(
                    bool(self._task_paths_on_disk(disk)) for disk in disks
                )
                self.scan_status.setText(
                    f"检测到 {len(disks)} 个U盘 · {queued_disks} 个已有队列任务"
                )
            else:
                self.scan_status.setText("未检测到已挂载U盘")

    def _open_ntfs_repair(self) -> None:
        if self.is_running():
            QMessageBox.information(
                self, "上传正在运行", "请先安全停止上传任务，再检查或修复移动盘。"
            )
            return
        if self.scan_worker is not None and self.scan_worker.isRunning():
            QMessageBox.information(
                self, "扫描正在运行", "请等待当前磁盘扫描结束后再执行修复。"
            )
            return
        dialog = NtfsRepairDialog(self)
        dialog.exec()
        self._refresh_disk_combo()
        if dialog.successful_mounts:
            self.log.appendPlainText(
                "NTFS修复完成并挂载：" + "、".join(dialog.successful_mounts)
            )

    def _scan_selected_disk(self) -> None:
        path_value = self.disk_combo.currentData()
        if not path_value:
            QMessageBox.information(
                self,
                "选择U盘",
                "请先在下拉框选择一个U盘，或点“刷新盘列表”检测。",
            )
            return
        disk = next(
            (item for item in self._disks if str(item.path) == str(path_value)), None
        )
        if disk is None:
            QMessageBox.warning(
                self, "U盘失效", "该U盘已不在列表中，请刷新盘列表后重试。"
            )
            return
        dialog = DiskDetailDialog(
            disk,
            self.prefs,
            self.ledger.completed_paths(),
            self._minimum_bytes(),
            self,
            queued=self._queued_paths(),
            default_station_id=str(self.station_combo.currentData()),
            known_stations=self._known_station_references(),
            device_station_map=load_device_station_map(),
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        recordings = dialog.selected_recordings()
        tag = dialog.tag()
        added, duplicate, done = self._add_recordings(
            recordings,
            comment_override=tag.as_comment() or None,
            station_by_path=dialog.selected_stations(),
        )
        self.scan_status.setText(f"新增 {added} · 重复 {duplicate} · 已完成 {done}")
        self.log.appendPlainText(
            f"从 {disk.label} 勾选 {len(recordings)} 个目录，新增 {added} 个任务。"
        )
        if not added and recordings:
            QMessageBox.information(
                self,
                "无新增任务",
                f"勾选的 {len(recordings)} 个目录均已加入队列（重复 {duplicate}）"
                f"或已上传完成（{done}），无新增任务。",
            )

    def _scan(
        self,
        root: Path,
        *,
        include_root: bool = False,
        fallback_date: str | None = None,
    ) -> None:
        if self.scan_worker is not None and self.scan_worker.isRunning():
            return
        self.scan_status.setText(f"正在扫描：{root}")
        self._set_scan_buttons(False)
        self.scan_worker = RecordingScanWorker(
            root,
            self._minimum_bytes(),
            self,
            include_root=include_root,
            fallback_date=fallback_date,
        )
        self.scan_worker.succeeded.connect(self._scan_succeeded)
        self.scan_worker.failed.connect(self._scan_failed)
        self.scan_worker.finished.connect(self._scan_finished)
        self.scan_worker.start()

    def _add_recordings(
        self,
        recordings: list[RecordingInfo],
        comment_override: str | None = None,
        station_by_path: dict[str, str] | None = None,
    ) -> tuple[int, int, int]:
        """把扫描到的录制目录去重后加入队列，返回 (新增, 重复, 已完成)。

        comment_override 非空时作为任务备注（来自 U 盘标签），否则用页面上方备注框。
        """
        override_text = self.date_edit.text().strip()
        override = normalize_date(override_text) if override_text else None
        if override_text and not override:
            QMessageBox.warning(self, "日期无效", "日期覆盖无效，本次使用目录名日期。")
        default_station_id = str(self.station_combo.currentData())
        station_by_path = station_by_path or {}
        device_station_map = load_device_station_map()
        comment = comment_override or self.comment_edit.text().strip()
        if self._runtime_ready():
            self._reload_ledger()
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
            if source in completed or info.legacy_uploaded:
                done += 1
                continue
            station_id = station_by_path.get(source)
            if station_id not in STATION_BY_ID:
                recognition = recognize_device_station(info, device_station_map)
                station_id = recognition.station_id or default_station_id
            task = UploadTask(
                    task_id=self._next_task_id,
                    source_path=info.path,
                    station_id=station_id,
                    shoot_date=override or info.shoot_date,
                    disk_name=info.disk_name,
                    comment=comment,
                    bag_count=info.bag_count,
                    source_bytes=info.total_bytes,
                    filtered_bags=info.small_bag_count,
                )
            self.tasks.append(task)
            if self._runtime_ready():
                if self._daemon_running:
                    self._daemon_command("upload.add_task", {"task": task.snapshot()})
            else:
                self.ledger.upsert(task)
            self._next_task_id += 1
            existing.add(source)
            added += 1
        self._refresh_queue()
        self._refresh_disk_combo(update_status=False)
        return added, duplicate, done

    def _scan_succeeded(self, payload: object) -> None:
        recordings = payload if isinstance(payload, list) else []
        added, duplicate, done = self._add_recordings(recordings)
        self.scan_status.setText(f"新增 {added} · 重复 {duplicate} · 已完成 {done}")
        self.log.appendPlainText(
            f"扫描发现 {len(recordings)} 个录制目录，新增 {added} 个任务。"
        )
        if not added and recordings:
            QMessageBox.information(
                self,
                "无新增任务",
                f"本次扫描的 {len(recordings)} 个录制目录均已加入队列"
                f"（重复 {duplicate}）或已上传完成（{done}），无新增任务。",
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
        for widget in (
            self.add_button,
            self.scan_button,
            self.media_button,
            self.scan_disk_button,
            self.refresh_disk_button,
        ):
            widget.setEnabled(enabled)

    def _selected_rows(self) -> set[int]:
        return {index.row() for index in self.queue_table.selectedIndexes()}

    def _selected_ids(self) -> set[int]:
        return {
            self.tasks[row].task_id
            for row in self._selected_rows()
            if 0 <= row < len(self.tasks)
        }

    def _select_all_pending(self) -> None:
        pending_index = self.queue_filter_combo.findData("pending")
        if pending_index >= 0:
            self.queue_filter_combo.setCurrentIndex(pending_index)
        self.queue_table.clearSelection()
        flags = (
            QItemSelectionModel.SelectionFlag.Select
            | QItemSelectionModel.SelectionFlag.Rows
        )
        selection_model = self.queue_table.selectionModel()
        for row, task in enumerate(self.tasks):
            if task.status == "pending":
                selection_model.select(self.queue_table.model().index(row, 0), flags)
        self.scan_status.setText(
            f"已选中 {sum(task.status == 'pending' for task in self.tasks)} 个待上传任务"
        )

    def _remove_selected(self) -> None:
        if self.is_running():
            return
        if self._runtime_ready():
            ids = [self.tasks[row].task_id for row in self._selected_rows()]
            self._daemon_command("upload.remove_tasks", {"task_ids": ids})
            self.tasks[:] = [t for t in self.tasks if t.task_id not in ids]
            self._refresh_queue()
            self._refresh_disk_combo(update_status=False)
            self._refresh_history()
            return
        for row in sorted(self._selected_rows(), reverse=True):
            task = self.tasks.pop(row)
            task.status = "cancelled"
            task.error = "从队列移除"
            task.ended_at = _now()
            self.ledger.upsert(task)
        self._refresh_queue()
        self._refresh_disk_combo(update_status=False)
        self._refresh_history()

    def _retry_failed(self) -> None:
        selected = self._selected_rows()
        if self._runtime_ready():
            ids = [self.tasks[row].task_id for row in selected] if selected else None
            self._daemon_command("upload.retry", {"task_ids": ids})
            for row, task in enumerate(self.tasks):
                if task.status in {"failed", "cancelled", "interrupted"} and (
                    not selected or row in selected
                ):
                    task.status = "pending"
                    task.progress = 0
                    task.error = ""
                    task.current_file = ""
                    task.ended_at = ""
            self._refresh_queue()
            return
        retried: list[int] = []
        for row, task in enumerate(self.tasks):
            if task.status in {"failed", "cancelled", "interrupted"} and (
                not selected or row in selected
            ):
                task.status = "pending"
                task.progress = 0
                task.error = ""
                task.current_file = ""
                task.ended_at = ""
                self.ledger.upsert(task)
                retried.append(task.task_id)
        if retried and self.worker is not None:
            self.worker.clear_cancel(set(retried))
        self._refresh_queue()

    def _start_all(self, _checked: bool = False) -> None:
        self._start(selected_only=False)

    def _start_selected(self, _checked: bool = False) -> None:
        self._start(selected_only=True)

    def _start(self, *, selected_only: bool = False) -> None:
        if self.is_running():
            return
        selected_pending = {
            self.tasks[row].task_id
            for row in self._selected_rows()
            if 0 <= row < len(self.tasks)
            and not self.queue_table.isRowHidden(row)
            and self.tasks[row].status == "pending"
        }
        pending = [task for task in self.tasks if task.status == "pending"]
        if selected_only and not selected_pending:
            QMessageBox.information(
                self, "没有选中待上传任务",
                "请先选中一条或多条“等待”任务，或使用“开始全部待上传”。",
            )
            return
        approved_ids = selected_pending if selected_only else None
        scope = selected_pending if selected_only else {task.task_id for task in pending}
        if not scope:
            QMessageBox.information(self, "没有任务", "当前没有待上传任务。")
            return
        if self._runtime_ready():
            try:
                settings = self._settings()
            except Exception as exc:
                QMessageBox.warning(self, "上传配置无效", str(exc))
                return
            self._set_running(True)
            self._daemon_running = True
            mode = "仅上传选中" if selected_only else "全部待上传"
            result = self._daemon_command("upload.start_queue", {
                "settings": settings.to_dict(),
                "tasks": [t.snapshot() for t in self.tasks if t.status == "pending"],
                "approved_ids": sorted(approved_ids) if approved_ids else None,
            })
            if not (isinstance(result, dict) and result.get("ok")):
                self._daemon_running = False
                self._set_running(False)
                QMessageBox.critical(self, "启动失败", "上传守护进程未响应或拒绝启动。")
                return
            self.log.appendPlainText(f"开始{mode}：已交给上传守护进程。")
            self.scheduler_label.setText(f"调度启动中 · {mode}")
            self._update_dashboard()
            return
        if not self._upload_lock.acquire():
            QMessageBox.critical(
                self, "已有上传管理器运行",
                "旧 upload-tui 或另一个 GUI 正在上传。为避免重复写入，本次不会启动。",
            )
            return
        try:
            settings = self._settings()
        except Exception as exc:
            self._upload_lock.release()
            QMessageBox.warning(self, "上传配置无效", str(exc))
            return
        self.ledger = UploadLedger(settings.ledger_path)
        self._set_running(True)
        mode = "仅上传选中" if selected_only else "全部待上传"
        suffix = (
            "所选任务处理完后会自动结束本轮调度。"
            if selected_only
            else "运行中可继续扫描U盘添加任务，新任务会自动排队。"
        )
        self.log.appendPlainText(
            f"开始{mode}：本轮 {len(scope)} 个任务，并发数 {settings.max_parallel}。{suffix}"
        )
        self.worker = UploadQueueWorker(
            self.tasks, settings, self.ledger, approved_ids, self
        )
        self.worker.task_updated.connect(self._task_updated)
        self.worker.queue_done.connect(self._queue_done)
        self.worker.finished.connect(self._worker_finished)
        self.worker.start()
        self.scheduler_label.setText(f"调度启动中 · {mode}")
        self._update_dashboard()

    def _set_running(self, running: bool) -> None:
        # 运行中只锁住已固化进运行配置的项；扫描/添加/归类输入保持可用，便于继续排队。
        locked = (
            self.user_edit,
            self.host_edit,
            self.port_spin,
            self.remote_edit,
            self.minimum_spin,
            self.marker_check,
            self.ledger_edit,
            self.ledger_button,
            self.remove_button,
            self.ntfs_repair_button,
            self.start_selected_button,
            self.start_button,
        )
        for widget in locked:
            widget.setEnabled(not running)
        self._set_control_buttons(running)

    def _set_control_buttons(self, enabled: bool) -> None:
        for widget in (
            self.pause_button, self.resume_button, self.pause_all_button,
            self.resume_all_button, self.cancel_button, self.safe_stop_button,
        ):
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
        self._apply_queue_filter()
        self._update_dashboard()
        if message:
            self.log.appendPlainText(f"[{task.source_path.name}] {message}")

    def _queue_done(self, payload: object) -> None:
        results = payload if isinstance(payload, list) else []
        counts = {
            status: sum(
                1 for result in results
                if isinstance(result, dict) and result.get("status") == status
            )
            for status in ("completed", "failed", "cancelled", "interrupted")
        }
        remaining = sum(task.status == "pending" for task in self.tasks)
        message = (
            f"本轮结束：完成 {counts['completed']}，失败 {counts['failed']}，"
            f"取消 {counts['cancelled']}，中断 {counts['interrupted']}；"
            f"仍待上传 {remaining}。"
        )
        self.scan_status.setText(message)
        self.log.appendPlainText(message)
        self._refresh_history()

    def _worker_finished(self) -> None:
        self._set_running(False)
        self._daemon_running = False
        worker = self.worker
        self.worker = None
        self._upload_lock.release()
        self.scheduler_label.setText("调度已停止")
        self._update_dashboard()
        if worker:
            worker.deleteLater()

    def _pause(self) -> None:
        if self._runtime_ready():
            ids = self._selected_ids() or {t.task_id for t in self.tasks if t.status == "running"}
            self._daemon_command("upload.pause", {"task_ids": list(ids)})
            return
        if self.worker:
            ids = self._selected_ids() or {
                task.task_id for task in self.tasks if task.status == "running"
            }
            self.worker.pause_tasks(ids)

    def _resume(self) -> None:
        if self._runtime_ready():
            ids = self._selected_ids() or {t.task_id for t in self.tasks if t.status == "paused"}
            self._daemon_command("upload.resume", {"task_ids": list(ids)})
            return
        if self.worker:
            ids = self._selected_ids() or {
                task.task_id for task in self.tasks if task.status == "paused"
            }
            self.worker.resume_tasks(ids)

    def _pause_all(self) -> None:
        if self._runtime_ready():
            self._daemon_command("upload.pause_all", {})
            self.scheduler_label.setText("调度已暂停")
            self._update_dashboard()
            return
        if self.worker:
            self.worker.pause_all()
            self.scheduler_label.setText("调度已暂停")
            self._update_dashboard()

    def _resume_all(self) -> None:
        if self._runtime_ready():
            self._daemon_command("upload.resume_all", {})
            self.scheduler_label.setText("调度运行中")
            self._update_dashboard()
            return
        if self.worker:
            self.worker.resume_all()
            self.scheduler_label.setText("调度运行中")
            self._update_dashboard()

    def _safe_stop(self) -> None:
        if self._runtime_ready():
            self.scheduler_label.setText("正在安全停止…")
            self._daemon_command("upload.safe_stop", {})
            return
        if self.worker:
            self.scheduler_label.setText("正在安全停止…")
            self.worker.safe_stop()

    def _parallel_changed(self, value: int) -> None:
        if self._runtime_ready():
            self._daemon_command("upload.set_max_parallel", {"value": value})
            self.log.appendPlainText(f"并发上限已调整为 {value}")
            self._update_dashboard()
            return
        if self.worker:
            self.worker.set_max_parallel(value)
            self.log.appendPlainText(f"并发上限已调整为 {value}")
        self._update_dashboard()

    def _cancel(self) -> None:
        if self._runtime_ready():
            ids = self._selected_ids()
            if not ids:
                QMessageBox.information(self, "选择任务", "请先选择要取消的任务。")
                return
            self._daemon_command("upload.cancel", {"task_ids": list(ids)})
            return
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
        self._apply_queue_filter()
        self._update_dashboard()

    def _apply_queue_filter(self, _index: int | None = None) -> None:
        mode = self.queue_filter_combo.currentData()
        visible = 0
        for row, task in enumerate(self.tasks):
            if mode == "pending":
                show = task.status == "pending"
            elif mode == "actionable":
                show = task.status in {"pending", "running", "paused"}
            elif mode == "problem":
                show = task.status in {"failed", "interrupted", "cancelled"}
            elif mode == "completed":
                show = task.status == "completed"
            else:
                show = True
            self.queue_table.setRowHidden(row, not show)
            visible += int(show)
        self.queue_view_label.setText(f"显示 {visible} / {len(self.tasks)}")

    def _refresh_row(self, row: int) -> None:
        task = self.tasks[row]
        filtered = f" / 过滤 {task.filtered_bags}" if task.filtered_bags else ""
        detail = task.error or task.comment
        if task.restored_from:
            detail = f"{detail} · " if detail else ""
            detail += f"恢复自 #{task.restored_from}"
        values = (
            task.task_id,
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
            if column == 1:
                item.setToolTip(task.error)
            self.queue_table.setItem(row, column, item)
        progress = self.queue_table.cellWidget(row, 7)
        if not isinstance(progress, QProgressBar):
            progress = QProgressBar(self.queue_table)
            progress.setRange(0, 1000)
            self.queue_table.setCellWidget(row, 7, progress)
        progress.setValue(round(float(task.progress) * 10))
        progress.setFormat(f"{float(task.progress):.1f}%")
        tail_values = (
            task.speed or "--",
            f"{task.transferred or '--'} / {task.eta or '--'}",
            task.current_file,
            detail,
        )
        for column, value in zip((8, 9, 10, 11), tail_values):
            item = self.queue_table.item(row, column) or QTableWidgetItem()
            item.setText(str(value))
            self.queue_table.setItem(row, column, item)

    def _update_dashboard(self) -> None:
        counts = {status: 0 for status in self.STATUS_TEXT}
        for task in self.tasks:
            counts[task.status] = counts.get(task.status, 0) + 1
        pending = counts.get("pending", 0)
        running = counts.get("running", 0)
        paused = counts.get("paused", 0)
        self.summary_label.setText(
            f"总数 {len(self.tasks)} · 上传 {running} · "
            f"待上传 {pending} · 完成 {counts.get('completed', 0)} · "
            f"失败 {counts.get('failed', 0)} · 暂停 {paused} · "
            f"中断 {counts.get('interrupted', 0)}"
        )
        endpoint = (
            f"{self.user_edit.text()}@{self.host_edit.text()}:{self.port_spin.value()}"
        )
        if self.worker:
            if self.worker.scheduling_paused():
                state = f"调度已暂停 · 上传 {running} · 待上传 {pending}"
            elif running:
                mode = "仅选中" if self.worker.selected_only() else "全部队列"
                state = f"正在上传 · {mode} · {running} 个运行 · {pending} 个等待"
            elif self.worker.selected_only() and pending:
                state = f"所选任务已处理 · 其余待上传 {pending} · 正在结束本轮"
            elif pending:
                state = f"正在分配任务 · 待上传 {pending}"
            else:
                state = "调度空闲 · 队列已清空（新增任务会自动上传）"
            self.scheduler_label.setText(
                f"{state} · 并发 {self.parallel_spin.value()} · {endpoint}"
            )
        elif pending:
            self.scheduler_label.setText(f"调度已停止 · 待上传 {pending} · {endpoint}")
        elif self.tasks:
            self.scheduler_label.setText(f"调度已停止 · 队列已清空 · {endpoint}")
        else:
            self.scheduler_label.setText("调度未启动 · 暂无待上传任务")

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
        self._history_rows = list(reversed(self.ledger.rows()))
        self.history_table.setRowCount(len(self._history_rows))
        for row_number, row in enumerate(self._history_rows):
            status = row.get("status", "")
            if status == "completed" and self.ledger._all_bags_were_filtered(row):
                status_text = "完成？全 Bag 被过滤，需复核"
            else:
                status_text = self.STATUS_TEXT.get(status, status)
            try:
                transferred_bytes = int(row.get("transferred_bytes") or 0)
            except (TypeError, ValueError):
                transferred_bytes = 0
            values = (
                row.get("task_id", ""),
                status_text,
                row.get("source_path", ""),
                row.get("station_name", ""),
                row.get("shoot_date", ""),
                row.get("started_at", ""),
                row.get("duration_sec", ""),
                row.get("transferred_text", "") or format_size(transferred_bytes),
                row.get("comment", ""),
                row.get("restored_from", ""),
                row.get("error", ""),
            )
            for column, value in enumerate(values):
                self.history_table.setItem(
                    row_number, column, QTableWidgetItem(str(value))
                )

    def _selected_history_rows(self) -> list[dict[str, str]]:
        indices = sorted({index.row() for index in self.history_table.selectedIndexes()})
        return [self._history_rows[index] for index in indices if 0 <= index < len(self._history_rows)]

    def _restore_history_rows(self, rows: list[dict[str, str]], *, recoverable_only: bool) -> None:
        if self._runtime_ready():
            self._reload_ledger()
        existing = {str(task.source_path.resolve()) for task in self.tasks}
        completed = self.ledger.completed_paths()
        added = skipped = corrected = 0
        station_references = self._known_station_references()
        suggestions: list[str] = []
        for row in rows:
            source = Path(row.get("source_path", "")).expanduser()
            known = station_references.get(str(source.resolve())) or station_references.get(source.name)
            current = row.get("station_id", "")
            if known and known != current and current in STATION_BY_ID:
                suggestions.append(
                    f"{source.name}: {STATION_BY_ID[current].name} → {STATION_BY_ID[known].name}"
                )
        apply_station_corrections = False
        if suggestions:
            preview = "\n".join(suggestions[:6])
            if len(suggestions) > 6:
                preview += f"\n…另有 {len(suggestions) - 6} 条"
            answer = QMessageBox.question(
                self, "恢复摊位核对",
                f"旧项目台账中发现 {len(suggestions)} 条不同的摊位映射：\n\n{preview}"
                "\n\n是否按旧台账映射修正后恢复？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
            apply_station_corrections = answer == QMessageBox.StandardButton.Yes
        for row in rows:
            status = row.get("status", "")
            if status == "completed" or (recoverable_only and status not in {"failed", "interrupted"}):
                skipped += 1
                continue
            source = Path(row.get("source_path", "")).expanduser()
            try:
                resolved = str(source.resolve())
            except OSError:
                skipped += 1
                continue
            if not source.is_dir() or resolved in existing or resolved in completed:
                skipped += 1
                continue
            restored_row = dict(row)
            known_station = station_references.get(resolved) or station_references.get(source.name)
            if (
                apply_station_corrections
                and known_station
                and known_station != restored_row.get("station_id")
            ):
                restored_row["station_id"] = known_station
                restored_row["station_name"] = STATION_BY_ID[known_station].name
                corrected += 1
            try:
                task = upload_task_from_row(restored_row, self._next_task_id)
            except (OSError, TypeError, ValueError):
                skipped += 1
                continue
            self.tasks.append(task)
            if self._runtime_ready():
                if self._daemon_running:
                    self._daemon_command("upload.add_task", {"task": task.snapshot()})
            else:
                self.ledger.upsert(task)
            self._next_task_id += 1
            existing.add(resolved)
            added += 1
        self._refresh_queue()
        self._refresh_disk_combo(update_status=False)
        self._refresh_history()
        self.tabs.setCurrentIndex(0)
        self.log.appendPlainText(
            f"历史恢复：新增 {added}，跳过 {skipped}，按旧台账修正摊位 {corrected}。"
        )
        if added and (self.worker or self._daemon_running):
            self.scheduler_label.setText("调度运行中 · 已加入恢复任务")

    def _restore_selected_history(self) -> None:
        rows = self._selected_history_rows()
        if not rows:
            QMessageBox.information(self, "选择历史任务", "请先选择一条或多条历史任务。")
            return
        self._restore_history_rows(rows, recoverable_only=False)

    def _restore_all_history(self) -> None:
        self._restore_history_rows(self._history_rows, recoverable_only=True)

    def _import_ledger(self) -> None:
        default = PROJECT_ROOT / "reports" / "upload_log.csv"
        path, _ = QFileDialog.getOpenFileName(
            self, "合并旧 TUI 或其他 GUI 台账", str(default), "CSV 文件 (*.csv)"
        )
        if not path:
            return
        if self._runtime_ready():
            result = self._daemon_command("upload.merge_ledger", {"source_path": path})
            added = result.get("added", 0) if isinstance(result, dict) else 0
            skipped = result.get("skipped", 0) if isinstance(result, dict) else 0
            self._reload_ledger()
            self._next_task_id = max(self._next_task_id, self.ledger.next_task_id())
            self._refresh_history()
            QMessageBox.information(self, "台账合并完成", f"新增 {added} 条，重复跳过 {skipped} 条。")
            return
        try:
            added, skipped = self.ledger.merge_from(Path(path))
        except Exception as exc:
            QMessageBox.critical(self, "台账合并失败", str(exc))
            return
        self._next_task_id = max(self._next_task_id, self.ledger.next_task_id())
        self._refresh_history()
        QMessageBox.information(self, "台账合并完成", f"新增 {added} 条，重复跳过 {skipped} 条。")

    def _open_ledger(self) -> None:
        if not self.ledger.path.is_file():
            QMessageBox.information(
                self, "台账尚未生成", f"文件不存在：{self.ledger.path}"
            )
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.ledger.path)))

    def is_running(self) -> bool:
        if self._runtime_ready():
            return self._daemon_running
        return self.worker is not None and self.worker.isRunning()

    def cancel_all(self) -> None:
        if self._runtime_ready():
            self._daemon_command("upload.cancel_all", {})
            return
        if self.worker:
            self.worker.cancel_all()

    def safe_stop_and_wait(self, timeout_ms: int = 5000) -> bool:
        if self._runtime_ready():
            if not self._daemon_running:
                return True
            self._daemon_command("upload.safe_stop", {})
            import time as _time
            deadline = _time.time() + timeout_ms / 1000.0
            while _time.time() < deadline:
                state = self._daemon_command("upload.query_state", timeout=1.0)
                if isinstance(state, dict) and not state.get("worker_alive", False):
                    return True
                _time.sleep(0.2)
            return False
        if not self.worker:
            return True
        self.worker.safe_stop()
        stopped = self.worker.wait(timeout_ms)
        if stopped:
            self._upload_lock.release()
        return stopped
