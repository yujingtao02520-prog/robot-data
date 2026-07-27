from __future__ import annotations

from dataclasses import fields
import json
import threading
from pathlib import Path

from PyQt6.QtCore import Qt, QThread, QTimer, pyqtSignal
from PyQt6.QtGui import QCloseEvent
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHeaderView,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from program.batch_config import BatchConfig
from program.extractor import ExtractOptions, extract_many, output_directory_for_bag
from program.gui.data_viewer import DataViewerPage
from program.gui.overview_page import OverviewPage
from program.gui.report_page import ReportPage
from program.gui.upload_page import UploadPage
from program.gui.workflow_page import WorkflowPage
from program.task_queue import (
    ExtractionTask,
    discover_tasks,
    load_task_queue,
    save_task_queue,
    tasks_from_bags,
)


class QueueExtractWorker(QThread):
    task_started = pyqtSignal(int)
    progress = pyqtSignal(int, str, object)
    bag_succeeded = pyqtSignal(int, str, object)
    task_succeeded = pyqtSignal(int, object)
    task_failed = pyqtSignal(int, str)
    queue_succeeded = pyqtSignal(object)
    stopped = pyqtSignal(str)

    def __init__(
        self,
        tasks: list[tuple[int, ExtractionTask]],
        options: ExtractOptions,
        batch_config: BatchConfig | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.tasks = tasks
        self.options = options
        self.batch_config = batch_config
        self.cancel_event = threading.Event()
        self.pause_event = threading.Event()

    def pause(self) -> None:
        self.pause_event.set()

    def resume(self) -> None:
        self.pause_event.clear()

    def is_paused(self) -> bool:
        return self.pause_event.is_set()

    def cancel(self) -> None:
        self.cancel_event.set()
        self.pause_event.clear()

    def run(self) -> None:
        summaries: list[dict] = []
        for row_index, task in self.tasks:
            if self.cancel_event.is_set():
                self.stopped.emit("任务队列已停止")
                return
            self.task_started.emit(row_index)
            completed = 0
            bag_count = max(1, len(task.bags))

            def emit_progress(message: str, fraction: float | None) -> None:
                if isinstance(fraction, (float, int)):
                    if self.options.bag_workers == 1:
                        mapped = min(1.0, (completed + float(fraction)) / bag_count)
                    else:
                        mapped = min(1.0, float(fraction))
                else:
                    mapped = None
                self.progress.emit(row_index, message, mapped)

            def bag_completed(bag_path: Path, manifest: dict) -> None:
                nonlocal completed
                completed += 1
                self.bag_succeeded.emit(
                    row_index,
                    str(bag_path.resolve()),
                    manifest,
                )
                self.progress.emit(
                    row_index,
                    f"已完成 {completed}/{bag_count} 个 Bag",
                    completed / bag_count,
                )

            try:
                results = extract_many(
                    task.bags,
                    task.output_dir,
                    self.options,
                    batch_config=self.batch_config,
                    progress=emit_progress,
                    cancel_event=self.cancel_event,
                    pause_event=self.pause_event,
                    bag_completed=bag_completed,
                )
            except InterruptedError:
                self.stopped.emit("任务队列已停止")
                return
            except Exception as exc:
                message = str(exc)
                summaries.append(
                    {"row": row_index, "status": "failed", "error": message}
                )
                self.task_failed.emit(row_index, message)
                continue

            summaries.append(
                {"row": row_index, "status": "succeeded", "results": results}
            )
            self.task_succeeded.emit(row_index, results)

        self.queue_succeeded.emit(summaries)


class MainWindow(QMainWindow):
    STATUS_TEXT = {
        "pending": "等待",
        "queued": "已排队",
        "running": "处理中",
        "succeeded": "完成",
        "failed": "失败",
        "stopped": "已停止",
    }

    def __init__(self) -> None:
        super().__init__()
        self.worker: QueueExtractWorker | None = None
        self.batch_config: BatchConfig | None = None
        self.tasks: list[ExtractionTask] = []
        self._refreshing_table = False
        self._run_total = 0
        self._run_completed = 0
        self._active_weights: dict[int, int] = {}
        self._row_progress_targets: dict[int, float] = {}
        self._row_progress_display: dict[int, float] = {}
        self._progress_target = 0.0
        self._progress_display = 0.0
        self._smooth_timer = QTimer(self)
        self._smooth_timer.setInterval(35)
        self._smooth_timer.timeout.connect(self._smooth_progress_tick)
        self._smooth_timer.start()
        self.setWindowTitle("机器人 RGB-D + IMU 数据工作台")
        self.resize(1480, 900)
        self._build_ui()
        self._apply_style()

    def _build_ui(self) -> None:
        root = QWidget(self)
        root_layout = QHBoxLayout(root)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        sidebar = QFrame(root)
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(235)
        sidebar_layout = QVBoxLayout(sidebar)
        sidebar_layout.setContentsMargins(16, 22, 16, 18)
        sidebar_layout.setSpacing(10)

        brand = QLabel("数据处理工作台", sidebar)
        brand.setObjectName("sidebarTitle")
        sidebar_layout.addWidget(brand)
        brand_note = QLabel("模块化全流程管理", sidebar)
        brand_note.setObjectName("sidebarSubtitle")
        sidebar_layout.addWidget(brand_note)

        self.navigation = QListWidget(sidebar)
        self.navigation.setObjectName("navigation")
        self.navigation.setSpacing(4)
        sidebar_layout.addWidget(self.navigation, 1)

        safety = QLabel(
            "输入数据默认只读\n报告与处理结果写入指定输出目录",
            sidebar,
        )
        safety.setObjectName("sidebarFootnote")
        safety.setWordWrap(True)
        sidebar_layout.addWidget(safety)
        root_layout.addWidget(sidebar)

        self.page_stack = QStackedWidget(root)
        root_layout.addWidget(self.page_stack, 1)
        self.page_indices: dict[str, int] = {}

        self.overview_page = OverviewPage(parent=self)
        self.overview_page.navigate_requested.connect(self._navigate_to)
        pages = (
            ("overview", "项目总览", self.overview_page),
            ("upload", "00  数据上传", self._build_upload_page()),
            ("workflow", "01  全流程调度", self._build_workflow_page()),
            ("extract", "02  D2C 批量解析", self._build_extract_page()),
            ("report", "03  综合统计报告", self._build_report_page()),
            ("viewer", "04  结果查看", self._build_viewer_page()),
        )
        for key, label, page in pages:
            self.page_indices[key] = self.page_stack.addWidget(page)
            self.navigation.addItem(label)

        self.navigation.currentRowChanged.connect(self.page_stack.setCurrentIndex)
        self.navigation.setCurrentRow(0)
        self.setCentralWidget(root)

    def _navigate_to(self, page_key: str) -> None:
        index = self.page_indices.get(page_key)
        if index is not None:
            self.navigation.setCurrentRow(index)

    def _build_upload_page(self) -> UploadPage:
        self.upload_page = UploadPage(parent=self)
        self.upload_page.navigate_requested.connect(self._navigate_to)
        return self.upload_page

    def _build_workflow_page(self) -> WorkflowPage:
        self.workflow_page = WorkflowPage(parent=self)
        return self.workflow_page

    def _build_report_page(self) -> ReportPage:
        self.report_page = ReportPage(parent=self)
        return self.report_page

    def _build_viewer_page(self) -> DataViewerPage:
        return DataViewerPage(default_output_dir=Path("out put"), parent=self)

    def _build_extract_page(self) -> QWidget:
        root = QWidget(self)
        layout = QVBoxLayout(root)
        layout.setContentsMargins(22, 18, 22, 18)
        layout.setSpacing(10)

        title = QLabel("RGB-D + IMU 批量任务队列", root)
        title.setObjectName("title")
        layout.addWidget(title)
        subtitle = QLabel(
            "每个输入目录拥有独立输出目录；队列顺序执行，避免手工逐个启动。",
            root,
        )
        subtitle.setObjectName("subtitle")
        layout.addWidget(subtitle)

        default_output_row = QHBoxLayout()
        default_output_row.addWidget(QLabel("批量输出根目录（可选）", root))
        self.output_edit = QLineEdit(root)
        self.output_edit.setPlaceholderText(
            "留空：在每个输入目录同级生成 <目录名>_align_v3"
        )
        default_output_row.addWidget(self.output_edit, 1)
        self.output_button = QPushButton("选择…", root)
        self.output_button.clicked.connect(self._choose_output)
        default_output_row.addWidget(self.output_button)
        layout.addLayout(default_output_row)

        queue_buttons = QHBoxLayout()
        self.add_button = QPushButton("选择 Bag 添加任务…", root)
        self.add_button.clicked.connect(self._add_bags)
        queue_buttons.addWidget(self.add_button)
        self.folder_button = QPushButton("扫描根目录批量添加…", root)
        self.folder_button.clicked.connect(self._add_data_folder)
        queue_buttons.addWidget(self.folder_button)
        self.edit_output_button = QPushButton("修改选中输出…", root)
        self.edit_output_button.clicked.connect(self._edit_selected_output)
        queue_buttons.addWidget(self.edit_output_button)
        self.remove_button = QPushButton("移除选中任务", root)
        self.remove_button.clicked.connect(self._remove_selected)
        queue_buttons.addWidget(self.remove_button)
        self.clear_button = QPushButton("清空队列", root)
        self.clear_button.clicked.connect(self._clear_tasks)
        queue_buttons.addWidget(self.clear_button)
        self.load_queue_button = QPushButton("加载队列…", root)
        self.load_queue_button.clicked.connect(self._load_queue)
        queue_buttons.addWidget(self.load_queue_button)
        self.save_queue_button = QPushButton("保存队列…", root)
        self.save_queue_button.clicked.connect(self._save_queue)
        queue_buttons.addWidget(self.save_queue_button)
        queue_buttons.addStretch(1)
        layout.addLayout(queue_buttons)

        self.task_table = QTableWidget(0, 5, root)
        self.task_table.setHorizontalHeaderLabels(
            ["状态", "输入目录", "输出目录", "Bag 数量", "任务进度"]
        )
        self.task_table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.task_table.setSelectionMode(
            QAbstractItemView.SelectionMode.ExtendedSelection
        )
        self.task_table.setAlternatingRowColors(True)
        self.task_table.setMinimumHeight(230)
        self.task_table.verticalHeader().setVisible(False)
        header = self.task_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        self.task_table.itemChanged.connect(self._task_item_changed)
        layout.addWidget(self.task_table)

        settings_row = QHBoxLayout()
        self.batch_config_button = QPushButton("配置批次（可选）…", root)
        self.batch_config_button.clicked.connect(self._open_batch_config)
        settings_row.addWidget(self.batch_config_button)
        self.clear_batch_button = QPushButton("不指定批次", root)
        self.clear_batch_button.clicked.connect(self._clear_batch_config)
        settings_row.addWidget(self.clear_batch_button)
        self.batch_info_label = QLabel("未指定批次（按任务输出目录归档）", root)
        self.batch_info_label.setObjectName("subtitle")
        settings_row.addWidget(self.batch_info_label, 1)
        layout.addLayout(settings_row)

        form = QFormLayout()
        self.chunk_spin = QSpinBox(root)
        self.chunk_spin.setRange(10, 120)
        self.chunk_spin.setValue(30)
        self.chunk_spin.setSuffix(" 帧/块")
        form.addRow("Aligned Depth 分块", self.chunk_spin)

        self.delta_spin = QSpinBox(root)
        self.delta_spin.setRange(1, 1000)
        self.delta_spin.setValue(50)
        self.delta_spin.setSuffix(" ms")
        form.addRow("最大匹配误差", self.delta_spin)

        self.playback_rate_combo = QComboBox(root)
        for rate in (1.0, 2.0, 4.0):
            label = f"{rate:g}×"
            if rate > 1.0:
                label += "（实验，需验证完整性）"
            self.playback_rate_combo.addItem(label, rate)
        self.playback_rate_combo.setCurrentIndex(0)
        form.addRow("Bag 回放倍率", self.playback_rate_combo)

        self.worker_spin = QSpinBox(root)
        self.worker_spin.setRange(1, 4)
        self.worker_spin.setValue(1)
        self.worker_spin.setSuffix(" 个 Bag 进程")
        form.addRow("单任务 Bag 并发", self.worker_spin)

        self.imu_check = QCheckBox("导出 ACCEL + GYRO 到 imu.csv", root)
        self.imu_check.setChecked(True)
        form.addRow("相机 IMU", self.imu_check)

        safe_summary = QLabel(
            "完整性优先建议：1× 回放、单任务 Bag 并发 1；任务队列仍可批量无人值守运行。",
            root,
        )
        safe_summary.setWordWrap(True)
        form.addRow("安全模式", safe_summary)
        layout.addLayout(form)

        action_row = QHBoxLayout()
        self.status_label = QLabel("就绪", root)
        action_row.addWidget(self.status_label, 1)
        self.pause_button = QPushButton("暂停", root)
        self.pause_button.setEnabled(False)
        self.pause_button.clicked.connect(self._toggle_pause)
        action_row.addWidget(self.pause_button)
        self.cancel_button = QPushButton("停止队列", root)
        self.cancel_button.setEnabled(False)
        self.cancel_button.clicked.connect(self._stop)
        action_row.addWidget(self.cancel_button)
        self.start_button = QPushButton("开始全部任务", root)
        self.start_button.setObjectName("primaryButton")
        self.start_button.clicked.connect(self._start)
        action_row.addWidget(self.start_button)
        layout.addLayout(action_row)

        self.progress_stage_label = QLabel("整体进度", root)
        self.progress_stage_label.setObjectName("subtitle")
        layout.addWidget(self.progress_stage_label)
        self.progress_bar = QProgressBar(root)
        self.progress_bar.setRange(0, 1000)
        self.progress_bar.setValue(0)
        self.progress_bar.setFormat("0.0%")
        layout.addWidget(self.progress_bar)

        self.log = QPlainTextEdit(root)
        self.log.setReadOnly(True)
        self.log.setPlaceholderText("任务队列日志")
        self.log.setMinimumHeight(145)
        layout.addWidget(self.log, 1)
        return root

    def _apply_style(self) -> None:
        self.setStyleSheet(
            """
            QMainWindow { background: #f4f6f8; }
            QWidget { color: #20252b; font-size: 14px; }
            QLabel#title { color: #14233b; font-size: 25px; font-weight: 700; }
            QLabel#subtitle { color: #66717f; }
            QFrame#sidebar {
                background: #17243a;
                border-right: 1px solid #0f1a2b;
            }
            QLabel#sidebarTitle {
                color: white;
                font-size: 20px;
                font-weight: 700;
                padding: 2px 4px;
            }
            QLabel#sidebarSubtitle, QLabel#sidebarFootnote {
                color: #9eabc0;
                padding: 0 4px;
            }
            QListWidget#navigation {
                background: transparent;
                border: 0;
                outline: 0;
                padding-top: 14px;
            }
            QListWidget#navigation::item {
                color: #c9d2df;
                border-radius: 7px;
                padding: 12px 11px;
                margin: 2px 0;
            }
            QListWidget#navigation::item:hover {
                color: white;
                background: #223551;
            }
            QListWidget#navigation::item:selected {
                color: white;
                background: #2563eb;
                font-weight: 600;
            }
            QFrame#flowPanel {
                background: #e8efff;
                border: 1px solid #c8d8ff;
                border-radius: 8px;
            }
            QLabel#flowStep {
                color: #1e3a68;
                font-weight: 600;
                padding: 8px 5px;
            }
            QLabel#flowArrow {
                color: #2563eb;
                font-size: 20px;
                font-weight: 700;
            }
            QLabel#sectionHint {
                color: #475569;
                background: #fff7e6;
                border: 1px solid #f1d59c;
                border-radius: 7px;
                padding: 9px 12px;
            }
            QFrame#moduleCard {
                background: white;
                border: 1px solid #d8e0e8;
                border-radius: 10px;
            }
            QLabel#moduleNumber {
                color: white;
                background: #2563eb;
                border-radius: 6px;
                padding: 5px 8px;
                font-weight: 700;
            }
            QLabel#moduleTitle {
                color: #14233b;
                font-size: 18px;
                font-weight: 700;
            }
            QLabel#moduleScope { color: #3e4b5c; font-weight: 600; }
            QLabel#moduleMeta { color: #66717f; }
            QTableWidget, QLineEdit, QPlainTextEdit, QSpinBox, QDoubleSpinBox, QComboBox {
                background: white; border: 1px solid #cfd7df; border-radius: 5px; padding: 5px;
            }
            QTableWidget { gridline-color: #e4e9ef; }
            QProgressBar { background: #e4e9ef; border: 0; border-radius: 7px; height: 15px; text-align: center; }
            QProgressBar::chunk { background: #2563eb; border-radius: 7px; }
            QPushButton { background: #e8edf3; border: 1px solid #cbd4df; border-radius: 5px; padding: 7px 12px; }
            QPushButton#primaryButton { color: white; background: #2563eb; border-color: #2563eb; font-weight: 600; }
            QPushButton:disabled { color: #8b95a1; background: #edf0f3; }
            """
        )

    def _optional_output_base(self) -> Path | None:
        value = self.output_edit.text().strip()
        return Path(value).expanduser().resolve() if value else None

    def _add_bags(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self, "选择 Orbbec Bag", "", "Orbbec Bag (*.bag)"
        )
        if paths:
            self._add_task_objects(
                tasks_from_bags(
                    [Path(path) for path in paths],
                    self._optional_output_base(),
                )
            )

    def _add_data_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "选择待扫描根目录", "")
        if not folder:
            return
        tasks = discover_tasks(Path(folder), self._optional_output_base())
        if not tasks:
            QMessageBox.warning(self, "没有 Bag", "所选目录中没有找到可用 .bag 文件。")
            return
        self._add_task_objects(tasks)

    def _add_task_objects(self, new_tasks: list[ExtractionTask]) -> None:
        existing_by_source = {task.source_dir: task for task in self.tasks}
        added = 0
        merged = 0
        for task in new_tasks:
            existing = existing_by_source.get(task.source_dir)
            if existing is None:
                self.tasks.append(task)
                existing_by_source[task.source_dir] = task
                added += 1
            else:
                existing.bags = tuple(sorted(set(existing.bags) | set(task.bags)))
                if existing.status in {"succeeded", "failed", "stopped"}:
                    existing.status = "pending"
                    existing.progress = 0.0
                    existing.error = ""
                merged += 1
        self.tasks.sort(key=lambda task: str(task.source_dir))
        self._refresh_task_table()
        self.log.appendPlainText(
            f"任务队列更新：新增 {added} 个，合并 {merged} 个，共 {len(self.tasks)} 个任务。"
        )

    def _refresh_task_table(self) -> None:
        self._refreshing_table = True
        self._row_progress_targets.clear()
        self._row_progress_display.clear()
        self.task_table.setRowCount(len(self.tasks))
        for row, task in enumerate(self.tasks):
            status_item = QTableWidgetItem(self.STATUS_TEXT.get(task.status, task.status))
            source_item = QTableWidgetItem(str(task.source_dir))
            output_item = QTableWidgetItem(str(task.output_dir))
            count_item = QTableWidgetItem(str(len(task.bags)))
            for item in (status_item, source_item, count_item):
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.task_table.setItem(row, 0, status_item)
            self.task_table.setItem(row, 1, source_item)
            self.task_table.setItem(row, 2, output_item)
            self.task_table.setItem(row, 3, count_item)
            progress = QProgressBar(self.task_table)
            progress.setRange(0, 1000)
            value = max(0.0, min(1.0, float(task.progress)))
            progress.setValue(round(value * 1000))
            progress.setFormat(f"{value * 100:.1f}%")
            self.task_table.setCellWidget(row, 4, progress)
            self._row_progress_targets[row] = value
            self._row_progress_display[row] = value
        self._refreshing_table = False

    def _task_item_changed(self, item: QTableWidgetItem) -> None:
        if self._refreshing_table or item.column() != 2:
            return
        if 0 <= item.row() < len(self.tasks):
            value = item.text().strip()
            if value:
                self.tasks[item.row()].output_dir = Path(value).expanduser().resolve()

    def _selected_rows(self) -> list[int]:
        return sorted({index.row() for index in self.task_table.selectedIndexes()})

    def _edit_selected_output(self) -> None:
        rows = self._selected_rows()
        if len(rows) != 1:
            QMessageBox.information(self, "选择任务", "请只选择一个任务后修改输出目录。")
            return
        row = rows[0]
        current = str(self.tasks[row].output_dir)
        selected = QFileDialog.getExistingDirectory(self, "选择该任务输出目录", current)
        if selected:
            self.tasks[row].output_dir = Path(selected).expanduser().resolve()
            self._refresh_task_table()

    def _remove_selected(self) -> None:
        for row in reversed(self._selected_rows()):
            self.tasks.pop(row)
        self._refresh_task_table()

    def _clear_tasks(self) -> None:
        self.tasks.clear()
        self._row_progress_targets.clear()
        self._row_progress_display.clear()
        self._refresh_task_table()
        self._set_overall_target(0.0)

    def _choose_output(self) -> None:
        selected = QFileDialog.getExistingDirectory(
            self, "选择批量输出根目录", self.output_edit.text().strip()
        )
        if selected:
            self.output_edit.setText(selected)

    def _current_options(self) -> ExtractOptions:
        if self.batch_config is not None:
            base = self.batch_config.extraction_options
            values = {
                field.name: getattr(base, field.name)
                for field in fields(ExtractOptions)
                if hasattr(base, field.name)
            }
        else:
            values = {}
        values.update(
            {
                "depth_chunk_frames": self.chunk_spin.value(),
                "max_match_delta_ms": float(self.delta_spin.value()),
                "playback_rate": float(self.playback_rate_combo.currentData()),
                "bag_workers": self.worker_spin.value(),
                "write_imu": self.imu_check.isChecked(),
            }
        )
        return ExtractOptions(**values)

    def _queue_defaults(self) -> dict:
        options = self._current_options()
        return {
            "playback_rate": options.playback_rate,
            "bag_workers": options.bag_workers,
            "depth_chunk_frames": options.depth_chunk_frames,
            "max_match_delta_ms": options.max_match_delta_ms,
            "write_imu": options.write_imu,
        }

    def _save_queue(self) -> None:
        if not self.tasks:
            QMessageBox.information(self, "空队列", "当前没有可保存的任务。")
            return
        selected, _ = QFileDialog.getSaveFileName(
            self,
            "保存任务队列",
            "configs/task_queue.json",
            "JSON 文件 (*.json)",
        )
        if not selected:
            return
        path = Path(selected)
        if path.suffix.lower() != ".json":
            path = path.with_suffix(".json")
        try:
            save_task_queue(path, self.tasks, defaults=self._queue_defaults())
        except Exception as exc:
            QMessageBox.critical(self, "保存失败", str(exc))
            return
        self.log.appendPlainText(f"任务队列已保存：{path}")

    def _load_queue(self) -> None:
        selected, _ = QFileDialog.getOpenFileName(
            self, "加载任务队列", "configs", "JSON 文件 (*.json)"
        )
        if not selected:
            return
        try:
            tasks, defaults = load_task_queue(Path(selected))
        except Exception as exc:
            QMessageBox.critical(self, "加载失败", str(exc))
            return
        self.tasks = tasks
        if "playback_rate" in defaults:
            index = self.playback_rate_combo.findData(float(defaults["playback_rate"]))
            if index >= 0:
                self.playback_rate_combo.setCurrentIndex(index)
        if "bag_workers" in defaults:
            self.worker_spin.setValue(int(defaults["bag_workers"]))
        if "depth_chunk_frames" in defaults:
            self.chunk_spin.setValue(int(defaults["depth_chunk_frames"]))
        if "max_match_delta_ms" in defaults:
            self.delta_spin.setValue(int(defaults["max_match_delta_ms"]))
        if "write_imu" in defaults:
            self.imu_check.setChecked(bool(defaults["write_imu"]))
        self._refresh_task_table()
        self.log.appendPlainText(f"已加载 {len(tasks)} 个任务：{selected}")

    def _set_running(self, running: bool) -> None:
        for widget in (
            self.add_button,
            self.folder_button,
            self.edit_output_button,
            self.remove_button,
            self.clear_button,
            self.load_queue_button,
            self.save_queue_button,
            self.batch_config_button,
            self.clear_batch_button,
            self.output_button,
            self.output_edit,
            self.chunk_spin,
            self.delta_spin,
            self.playback_rate_combo,
            self.worker_spin,
            self.imu_check,
            self.start_button,
            self.task_table,
        ):
            widget.setEnabled(not running)
        self.pause_button.setEnabled(running)
        self.cancel_button.setEnabled(running)
        if not running:
            self.pause_button.setText("暂停")

    def _has_succeeded_output(
        self,
        bag_path: Path,
        output_root: Path,
        options: ExtractOptions,
    ) -> bool:
        bag_dir = output_directory_for_bag(bag_path, output_root, self.batch_config)
        manifest_path = bag_dir / "manifest.json"
        try:
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, TypeError, ValueError):
            return False
        if data.get("status") != "succeeded":
            return False
        integrity = data.get("frame_integrity") or {}
        if integrity.get("status") != "no_detected_gaps":
            return False
        outputs = data.get("outputs") or {}
        rgb_name = outputs.get("rgb_directory")
        depth_name = outputs.get("aligned_depth_directory")
        if not rgb_name or not (bag_dir / rgb_name).is_dir():
            return False
        if not depth_name or not (bag_dir / depth_name).is_dir():
            return False
        if options.write_rgb_video:
            video_name = outputs.get("rgb_video")
            if not video_name or not (bag_dir / video_name).is_file():
                return False
        if options.write_imu:
            imu_name = outputs.get("imu_csv")
            if not imu_name or not (bag_dir / imu_name).is_file():
                return False
        input_bag = data.get("input_bag")
        return bool(input_bag) and (
            Path(input_bag).expanduser().resolve() == bag_path.expanduser().resolve()
        )

    def _start(self) -> None:
        if not self.tasks:
            QMessageBox.warning(self, "没有任务", "请先添加至少一个输入任务。")
            return
        config_errors = self.batch_config.validate() if self.batch_config else []
        if config_errors:
            QMessageBox.warning(self, "批次配置不完整", "\n".join(config_errors))
            return
        options = self._current_options()
        if options.playback_rate > 1.0 or options.bag_workers > 1:
            answer = QMessageBox.question(
                self,
                "完整性风险确认",
                "当前设置可能增加丢帧风险。正式完整数据建议 1× 回放、Bag 并发 1。\n\n仍按当前设置继续吗？",
            )
            if answer != QMessageBox.StandardButton.Yes:
                return

        output_dirs = [task.output_dir for task in self.tasks]
        if len(set(output_dirs)) != len(output_dirs):
            QMessageBox.warning(self, "输出目录重复", "不同任务不能使用相同输出目录。")
            return

        run_tasks: list[tuple[int, ExtractionTask]] = []
        self._active_weights.clear()
        self._row_progress_targets.clear()
        self._row_progress_display.clear()
        self.log.clear()
        for row, task in enumerate(self.tasks):
            missing_inputs = [path for path in task.bags if not path.is_file()]
            if missing_inputs:
                task.status = "failed"
                task.error = f"输入不存在：{missing_inputs[0]}"
                self._set_task_status(row, "failed", task.error)
                continue
            pending = [
                bag
                for bag in task.bags
                if not self._has_succeeded_output(bag, task.output_dir, options)
            ]
            skipped = len(task.bags) - len(pending)
            if skipped:
                self.log.appendPlainText(
                    f"[{task.task_id}] 已跳过 {skipped} 个完整且成功的 Bag。"
                )
            if not pending:
                task.status = "succeeded"
                task.progress = 1.0
                self._set_task_status(row, "succeeded")
                self._set_task_progress_target(row, 1.0)
                continue
            queued = ExtractionTask(
                task_id=task.task_id,
                source_dir=task.source_dir,
                output_dir=task.output_dir,
                bags=tuple(pending),
                status="queued",
            )
            task.status = "queued"
            task.progress = 0.0
            task.error = ""
            run_tasks.append((row, queued))
            self._active_weights[row] = len(pending)
            self._set_task_status(row, "queued")
            self._set_task_progress_target(row, 0.0)

        if not run_tasks:
            self.status_label.setText("所有任务均已完成或没有可运行输入")
            self._set_overall_target(1.0)
            return

        self._run_total = sum(len(task.bags) for _, task in run_tasks)
        self._run_completed = 0
        self._progress_display = 0.0
        self._set_overall_target(0.0)
        self.status_label.setText(
            f"队列运行中：{len(run_tasks)} 个任务，{self._run_total} 个 Bag"
        )
        self._set_running(True)
        self.worker = QueueExtractWorker(
            run_tasks,
            options,
            self.batch_config,
            self,
        )
        self.worker.task_started.connect(self._on_task_started)
        self.worker.progress.connect(self._on_progress)
        self.worker.bag_succeeded.connect(self._on_bag_succeeded)
        self.worker.task_succeeded.connect(self._on_task_succeeded)
        self.worker.task_failed.connect(self._on_task_failed)
        self.worker.queue_succeeded.connect(self._on_queue_success)
        self.worker.stopped.connect(self._on_stopped)
        self.worker.finished.connect(self._on_finished)
        self.worker.start()

    def _set_task_status(self, row: int, status: str, error: str = "") -> None:
        if not (0 <= row < len(self.tasks)):
            return
        task = self.tasks[row]
        task.status = status
        task.error = error
        item = self.task_table.item(row, 0)
        if item is not None:
            item.setText(self.STATUS_TEXT.get(status, status))
            item.setToolTip(error)

    def _set_task_progress_target(self, row: int, fraction: float) -> None:
        value = max(0.0, min(1.0, float(fraction)))
        self._row_progress_targets[row] = value
        if row not in self._row_progress_display:
            self._row_progress_display[row] = value
        if 0 <= row < len(self.tasks):
            self.tasks[row].progress = value
        if self._active_weights:
            total = sum(self._active_weights.values())
            weighted = sum(
                self._row_progress_targets.get(index, 0.0) * weight
                for index, weight in self._active_weights.items()
            )
            self._set_overall_target(weighted / total if total else 0.0)

    def _set_overall_target(self, fraction: float) -> None:
        self._progress_target = max(0.0, min(1000.0, float(fraction) * 1000.0))

    @staticmethod
    def _approach(current: float, target: float) -> float:
        difference = target - current
        if abs(difference) < 0.3:
            return target
        step = max(0.5, abs(difference) * 0.09)
        return current + step if difference > 0 else current - step

    def _smooth_progress_tick(self) -> None:
        self._progress_display = self._approach(
            self._progress_display,
            self._progress_target,
        )
        self.progress_bar.setValue(round(self._progress_display))
        self.progress_bar.setFormat(f"{self._progress_display / 10:.1f}%")
        for row, target in list(self._row_progress_targets.items()):
            current = self._row_progress_display.get(row, 0.0)
            current = self._approach(current * 1000.0, target * 1000.0) / 1000.0
            self._row_progress_display[row] = current
            widget = self.task_table.cellWidget(row, 4)
            if isinstance(widget, QProgressBar):
                widget.setValue(round(current * 1000))
                widget.setFormat(f"{current * 100:.1f}%")

    def _toggle_pause(self) -> None:
        if self.worker is None:
            return
        if self.worker.is_paused():
            self.worker.resume()
            self.pause_button.setText("暂停")
            self.status_label.setText("正在继续任务队列…")
            self.log.appendPlainText("▶ 已请求继续")
        else:
            self.worker.pause()
            self.pause_button.setText("继续")
            self.status_label.setText("正在暂停…")
            self.log.appendPlainText("⏸ 已请求暂停，等待当前写入安全结束")

    def _stop(self) -> None:
        if self.worker is not None:
            self.status_label.setText("正在停止任务队列…")
            self.pause_button.setEnabled(False)
            self.cancel_button.setEnabled(False)
            self.worker.cancel()

    def _on_task_started(self, row: int) -> None:
        self._set_task_status(row, "running")
        task = self.tasks[row]
        self.status_label.setText(f"正在处理：{task.source_dir.name}")
        self.progress_stage_label.setText(f"当前任务：{task.source_dir.name}")
        self.log.appendPlainText(f"▶ 开始任务：{task.source_dir} → {task.output_dir}")

    def _on_progress(self, row: int, message: str, fraction: object) -> None:
        task_name = self.tasks[row].source_dir.name if 0 <= row < len(self.tasks) else str(row)
        self.log.appendPlainText(f"[{task_name}] {message}")
        if message.startswith("IMU：") or "导出完整 IMU" in message:
            stage = "IMU"
        elif "RGB 视频" in message or "生成 RGB 视频" in message:
            stage = "RGB 视频编码"
        else:
            stage = "RGB-D 对齐与导出"
        self.progress_stage_label.setText(f"当前任务：{task_name}｜{stage}")
        if message.startswith("已暂停：") or "已暂停 IMU" in message:
            self.status_label.setText("已暂停")
        elif message.startswith("继续解析：") or "继续 IMU" in message:
            self.status_label.setText(f"正在处理：{task_name}")
        if isinstance(fraction, (float, int)):
            self._set_task_progress_target(row, float(fraction))

    def _on_bag_succeeded(self, row: int, bag_path: str, manifest: object) -> None:
        self._run_completed += 1
        frames = int(manifest.get("matched_frames", 0)) if isinstance(manifest, dict) else 0
        self.log.appendPlainText(
            f"✓ {Path(bag_path).name} 完成（{frames} 对 RGB-D 帧），总计 {self._run_completed}/{self._run_total}"
        )

    def _on_task_succeeded(self, row: int, results: object) -> None:
        self._set_task_status(row, "succeeded")
        self._set_task_progress_target(row, 1.0)
        count = len(results) if isinstance(results, list) else 0
        self.log.appendPlainText(f"✓ 任务完成：{self.tasks[row].source_dir.name}（{count} 个 Bag）")

    def _on_task_failed(self, row: int, message: str) -> None:
        self._set_task_status(row, "failed", message)
        self._set_task_progress_target(row, 1.0)
        self.log.appendPlainText(f"✗ 任务失败：{self.tasks[row].source_dir.name}：{message}")

    def _on_queue_success(self, summaries: object) -> None:
        del summaries
        failed = sum(task.status == "failed" for task in self.tasks)
        succeeded = sum(task.status == "succeeded" for task in self.tasks)
        self._set_overall_target(1.0)
        if failed:
            self.status_label.setText(f"队列完成：{succeeded} 成功，{failed} 失败")
        else:
            self.status_label.setText(f"队列完成：{succeeded} 个任务全部成功")
        self.progress_stage_label.setText("整体进度完成")
        self.log.appendPlainText(f"队列结束：成功 {succeeded}，失败 {failed}。")

    def _on_stopped(self, message: str) -> None:
        self.status_label.setText("队列已停止")
        self.progress_stage_label.setText("已停止；完成结果保留")
        self.log.appendPlainText(message + "；已完成任务保留，未完成任务可重新开始。")
        for row, task in enumerate(self.tasks):
            if task.status in {"running", "queued"}:
                self._set_task_status(row, "stopped")

    def _open_batch_config(self) -> None:
        from program.gui.batch_config_dialog import BatchConfigDialog

        dialog = BatchConfigDialog(self)
        if self.batch_config:
            dialog.set_config(self.batch_config)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.batch_config = dialog.get_config()
            self._update_batch_info_display()

    def _clear_batch_config(self) -> None:
        self.batch_config = None
        self._update_batch_info_display()

    def _update_batch_info_display(self) -> None:
        if not self.batch_config:
            self.batch_info_label.setText("未指定批次（按任务输出目录归档）")
            self.batch_info_label.setStyleSheet("color: #66717f; font-style: italic;")
            return
        metadata = self.batch_config.metadata
        info_parts = []
        if metadata.store_name:
            info_parts.append(f"📌 {metadata.store_name}")
        if metadata.location_code:
            info_parts.append(f"📍 {metadata.location_code}")
        elif metadata.store_name:
            info_parts.append("📍 未指定工位")
        if metadata.collection_date:
            info_parts.append(f"📅 {metadata.collection_date}")
        if metadata.operator:
            info_parts.append(f"👤 {metadata.operator}")
        if metadata.device_group_id:
            info_parts.append(f"🔧 {metadata.device_group_id}")
        self.batch_info_label.setText(
            " | ".join(info_parts) if info_parts else f"批次: {self.batch_config.batch_id}"
        )
        self.batch_info_label.setStyleSheet("color: #2563eb; font-weight: 500;")
        options = self.batch_config.extraction_options
        self.chunk_spin.setValue(options.depth_chunk_frames)
        self.delta_spin.setValue(int(options.max_match_delta_ms))
        rate_index = self.playback_rate_combo.findData(float(options.playback_rate))
        if rate_index >= 0:
            self.playback_rate_combo.setCurrentIndex(rate_index)
        self.worker_spin.setValue(int(options.bag_workers))
        self.imu_check.setChecked(bool(options.write_imu))

    def _on_finished(self) -> None:
        self._set_running(False)
        worker = self.worker
        self.worker = None
        if worker is not None:
            worker.deleteLater()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self.upload_page.is_running():
            QMessageBox.information(
                self,
                "数据上传中",
                "请先取消上传任务，并等待 rsync 安全结束后再关闭窗口。",
            )
            event.ignore()
            return
        if self.report_page.is_running():
            QMessageBox.information(
                self,
                "报告扫描中",
                "请等待当前只读扫描和报告写入完成后再关闭窗口。",
            )
            event.ignore()
            return
        if self.workflow_page.is_running():
            QMessageBox.information(
                self,
                "全流程运行中",
                "请等待当前阶段安全结束后再关闭窗口。",
            )
            event.ignore()
            return
        if self.worker is not None and self.worker.isRunning():
            QMessageBox.information(
                self,
                "任务运行中",
                "请先停止任务队列，并等待当前写入安全结束。",
            )
            event.ignore()
            return
        event.accept()


def run_gui() -> int:
    import sys

    app = QApplication(sys.argv)
    app.setApplicationName("Robot RGB-D Batch Processor")
    window = MainWindow()
    window.show()
    return app.exec()
