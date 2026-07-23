from __future__ import annotations

import json
import threading
from pathlib import Path

from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtGui import QCloseEvent
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from program.batch_config import BatchConfig
from program.extractor import (
    ExtractOptions,
    extract_many,
    find_intrinsics_file,
    output_directory_for_bag,
)
from program.gui.data_viewer import DataViewerPage


class ExtractWorker(QThread):
    progress = pyqtSignal(str, object)
    bag_succeeded = pyqtSignal(str, object)
    succeeded = pyqtSignal(object)
    stopped = pyqtSignal(str)
    failed = pyqtSignal(str)

    def __init__(
        self,
        bags: list[Path],
        output_dir: Path,
        options: ExtractOptions,
        batch_config: BatchConfig | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.bags = bags
        self.output_dir = output_dir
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
        try:
            result = extract_many(
                self.bags,
                self.output_dir,
                self.options,
                batch_config=self.batch_config,
                progress=lambda message, fraction: self.progress.emit(message, fraction),
                cancel_event=self.cancel_event,
                pause_event=self.pause_event,
                bag_completed=lambda bag_path, manifest: self.bag_succeeded.emit(
                    str(bag_path.resolve()), manifest
                ),
            )
        except InterruptedError:
            self.stopped.emit("任务已停止")
        except Exception as exc:
            self.failed.emit(str(exc))
        else:
            self.succeeded.emit(result)


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.worker: ExtractWorker | None = None
        self.batch_config: BatchConfig | None = None
        self._run_total = 0
        self._run_completed = 0
        self.setWindowTitle("机器人 RGB-D 数据解析器")
        self.resize(1280, 760)
        self._build_ui()
        self._apply_style()

    def _build_ui(self) -> None:
        tabs = QTabWidget(self)
        tabs.addTab(self._build_extract_page(), "数据解析")
        tabs.addTab(self._build_viewer_page(), "数据查看")
        self.setCentralWidget(tabs)

    def _build_viewer_page(self) -> DataViewerPage:
        # 默认指向项目已有的解析输出目录，便于直接浏览已解析数据
        return DataViewerPage(default_output_dir=Path("out put"), parent=self)

    def _build_extract_page(self) -> QWidget:
        root = QWidget(self)
        layout = QVBoxLayout(root)
        layout.setContentsMargins(24, 22, 24, 22)
        layout.setSpacing(12)

        title = QLabel("RGB-D 数据包解析与匹配", root)
        title.setObjectName("title")
        layout.addWidget(title)
        subtitle = QLabel(
            "固定使用 D2C：输出原始质量 JPEG、对齐到 RGB 的 Depth NPZ 和 RGB 视频。",
            root,
        )
        subtitle.setObjectName("subtitle")
        layout.addWidget(subtitle)

        row = QHBoxLayout()
        self.add_button = QPushButton("选择 Bag…", root)
        self.add_button.clicked.connect(self._add_bags)
        row.addWidget(self.add_button)
        self.folder_button = QPushButton("选择数据文件夹…", root)
        self.folder_button.clicked.connect(self._add_data_folder)
        row.addWidget(self.folder_button)
        self.remove_button = QPushButton("移除选中", root)
        self.remove_button.clicked.connect(self._remove_selected)
        row.addWidget(self.remove_button)
        self.clear_button = QPushButton("清空", root)
        self.clear_button.clicked.connect(lambda: self.bag_list.clear())
        row.addWidget(self.clear_button)
        self.batch_config_button = QPushButton("配置批次（可选）…", root)
        self.batch_config_button.clicked.connect(self._open_batch_config)
        row.addWidget(self.batch_config_button)
        self.clear_batch_button = QPushButton("不指定批次", root)
        self.clear_batch_button.clicked.connect(self._clear_batch_config)
        row.addWidget(self.clear_batch_button)
        row.addStretch(1)
        layout.addLayout(row)

        self.bag_list = QListWidget(root)
        self.bag_list.setMinimumHeight(130)
        layout.addWidget(self.bag_list)

        # 批次信息显示区域
        self.batch_info_label = QLabel("未指定批次（按 Bag 名归档）", root)
        self.batch_info_label.setObjectName("subtitle")
        self.batch_info_label.setStyleSheet("color: #66717f; font-style: italic;")
        layout.addWidget(self.batch_info_label)

        form = QFormLayout()
        output_row = QHBoxLayout()
        self.output_edit = QLineEdit(root)
        self.output_edit.setPlaceholderText("选择解析结果输出目录")
        output_row.addWidget(self.output_edit, 1)
        self.output_button = QPushButton("选择…", root)
        self.output_button.clicked.connect(self._choose_output)
        output_row.addWidget(self.output_button)
        form.addRow("输出目录", output_row)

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
            self.playback_rate_combo.addItem(f"{rate:g}×", rate)
        self.playback_rate_combo.setCurrentIndex(1)
        form.addRow("Bag 回放倍率", self.playback_rate_combo)

        self.worker_spin = QSpinBox(root)
        self.worker_spin.setRange(1, 4)
        self.worker_spin.setValue(2)
        self.worker_spin.setSuffix(" 个进程")
        form.addRow("Bag 并发", self.worker_spin)

        self.imu_check = QCheckBox("导出 ACCEL + GYRO 到 imu.csv", root)
        self.imu_check.setChecked(True)
        form.addRow("相机 IMU", self.imu_check)

        d2c_summary = QLabel(
            "固定 D2C：JPEG + aligned Depth NPZ + RGB 视频；可附加完整 IMU CSV",
            root,
        )
        d2c_summary.setWordWrap(True)
        form.addRow("输出模式", d2c_summary)
        layout.addLayout(form)

        action_row = QHBoxLayout()
        self.status_label = QLabel("就绪", root)
        action_row.addWidget(self.status_label, 1)
        self.pause_button = QPushButton("暂停", root)
        self.pause_button.setEnabled(False)
        self.pause_button.clicked.connect(self._toggle_pause)
        action_row.addWidget(self.pause_button)
        self.cancel_button = QPushButton("停止任务", root)
        self.cancel_button.setEnabled(False)
        self.cancel_button.clicked.connect(self._stop)
        action_row.addWidget(self.cancel_button)
        self.start_button = QPushButton("开始解析", root)
        self.start_button.setObjectName("primaryButton")
        self.start_button.clicked.connect(self._start)
        action_row.addWidget(self.start_button)
        layout.addLayout(action_row)

        self.progress_bar = QProgressBar(root)
        self.progress_bar.setRange(0, 100)
        layout.addWidget(self.progress_bar)
        self.log = QPlainTextEdit(root)
        self.log.setReadOnly(True)
        self.log.setPlaceholderText("处理日志")
        layout.addWidget(self.log, 1)
        return root

    def _apply_style(self) -> None:
        self.setStyleSheet(
            """
            QMainWindow { background: #f4f6f8; }
            QWidget { color: #20252b; font-size: 14px; }
            QLabel#title { color: #14233b; font-size: 26px; font-weight: 700; }
            QLabel#subtitle { color: #66717f; }
            QListWidget, QLineEdit, QPlainTextEdit, QSpinBox {
                background: white; border: 1px solid #cfd7df; border-radius: 5px; padding: 6px;
            }
            QPushButton { background: #e8edf3; border: 1px solid #cbd4df; border-radius: 5px; padding: 7px 14px; }
            QPushButton#primaryButton { color: white; background: #2563eb; border-color: #2563eb; font-weight: 600; }
            QPushButton:disabled { color: #8b95a1; background: #edf0f3; }
            """
        )

    def _add_bags(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(self, "选择 Orbbec Bag", "", "Orbbec Bag (*.bag)")
        self._add_paths([Path(path) for path in paths])

    def _add_data_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "选择原始数据文件夹", "")
        if not folder:
            return
        root = Path(folder)
        paths = sorted(root.rglob("*.bag"))
        if not paths:
            QMessageBox.warning(self, "没有 Bag", "所选文件夹中没有找到 .bag 文件。")
            return
        self._add_paths(paths)

    @staticmethod
    def _bag_path_for_item(item: QListWidgetItem) -> Path:
        stored_path = item.data(Qt.ItemDataRole.UserRole)
        return Path(stored_path or item.text())

    def _remove_bag_path(self, bag_path: Path) -> None:
        resolved = bag_path.expanduser().resolve()
        for index in range(self.bag_list.count()):
            item = self.bag_list.item(index)
            if self._bag_path_for_item(item).expanduser().resolve() == resolved:
                self.bag_list.takeItem(index)
                return

    def _add_paths(self, paths: list[Path]) -> None:
        existing = {
            str(self._bag_path_for_item(self.bag_list.item(index)))
            for index in range(self.bag_list.count())
        }
        paired = 0
        missing = 0
        for path in paths:
            resolved = str(path.expanduser().resolve())
            if resolved not in existing:
                item = QListWidgetItem(resolved)
                item.setData(Qt.ItemDataRole.UserRole, resolved)
                self.bag_list.addItem(item)
                existing.add(resolved)
            if find_intrinsics_file(Path(resolved)) is not None:
                paired += 1
            else:
                missing += 1
        if paths and not self.output_edit.text().strip():
            self.output_edit.setText(str(paths[0].expanduser().resolve().parent / "parsed"))
        self.log.appendPlainText(
            f"已加入 {len(paths)} 个 Bag；相机参数 JSON 已配对 {paired} 个，缺失 {missing} 个。"
        )

    def _remove_selected(self) -> None:
        for item in self.bag_list.selectedItems():
            self.bag_list.takeItem(self.bag_list.row(item))

    def _choose_output(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "选择输出目录", self.output_edit.text().strip())
        if path:
            self.output_edit.setText(path)

    def _set_running(self, running: bool) -> None:
        for widget in (
            self.add_button,
            self.folder_button,
            self.remove_button,
            self.clear_button,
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
            self.bag_list,
        ):
            widget.setEnabled(not running)
        self.pause_button.setEnabled(running)
        self.cancel_button.setEnabled(running)
        if not running:
            self.pause_button.setText("暂停")

    def _has_succeeded_output(self, bag_path: Path, output_root: Path) -> bool:
        manifest_path = (
            output_directory_for_bag(bag_path, output_root, self.batch_config)
            / "manifest.json"
        )
        try:
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, TypeError, ValueError):
            return False
        if data.get("status") != "succeeded":
            return False
        outputs = data.get("outputs") or {}
        if not outputs.get("rgb_directory"):
            return False
        if not outputs.get("aligned_depth_directory"):
            return False
        write_rgb_video = (
            self.batch_config.extraction_options.write_rgb_video
            if self.batch_config is not None
            else True
        )
        if write_rgb_video and not outputs.get("rgb_video"):
            return False
        write_imu = self.imu_check.isChecked()
        if write_imu and not outputs.get("imu_csv"):
            return False
        input_bag = data.get("input_bag")
        if not input_bag:
            return False
        return Path(input_bag).expanduser().resolve() == bag_path.expanduser().resolve()

    def _start(self) -> None:
        bags = [self._bag_path_for_item(self.bag_list.item(i)) for i in range(self.bag_list.count())]
        if not bags:
            QMessageBox.warning(self, "没有输入", "请至少选择一个 .bag 文件。")
            return
        config_errors = self.batch_config.validate() if self.batch_config else []
        if config_errors:
            QMessageBox.warning(
                self,
                "批次配置不完整",
                "\n".join(config_errors),
            )
            return
        if self.batch_config is not None:
            options = self.batch_config.extraction_options
            options.depth_chunk_frames = self.chunk_spin.value()
            options.max_match_delta_ms = float(self.delta_spin.value())
            options.playback_rate = float(self.playback_rate_combo.currentData())
            options.bag_workers = self.worker_spin.value()
            options.write_imu = self.imu_check.isChecked()
        else:
            options = ExtractOptions(
                depth_chunk_frames=self.chunk_spin.value(),
                max_match_delta_ms=float(self.delta_spin.value()),
                playback_rate=float(self.playback_rate_combo.currentData()),
                bag_workers=self.worker_spin.value(),
                write_imu=self.imu_check.isChecked(),
            )

        output_text = self.output_edit.text().strip()
        if not output_text:
            QMessageBox.warning(self, "没有输出目录", "请选择输出目录。")
            return
        output_dir = Path(output_text).expanduser().resolve()
        output_dir.mkdir(parents=True, exist_ok=True)

        self.log.clear()
        completed_bags = [
            bag_path
            for bag_path in bags
            if self._has_succeeded_output(bag_path, output_dir)
        ]
        for bag_path in completed_bags:
            self._remove_bag_path(bag_path)
            self.log.appendPlainText(f"✓ 已有成功结果，自动跳过：{bag_path.name}")
        bags = [bag_path for bag_path in bags if bag_path not in completed_bags]
        if not bags:
            self.status_label.setText("所选 Bag 均已完成")
            self.progress_bar.setValue(100)
            return

        self._run_total = len(bags)
        self._run_completed = 0
        self.progress_bar.setValue(0)
        self.status_label.setText("正在解析")
        self._set_running(True)
        self.worker = ExtractWorker(bags, output_dir, options, self.batch_config, self)
        self.worker.progress.connect(self._on_progress)
        self.worker.bag_succeeded.connect(self._on_bag_succeeded)
        self.worker.succeeded.connect(self._on_success)
        self.worker.stopped.connect(self._on_stopped)
        self.worker.failed.connect(self._on_failure)
        self.worker.finished.connect(self._on_finished)
        self.worker.start()

    def _toggle_pause(self) -> None:
        if self.worker is None:
            return
        if self.worker.is_paused():
            self.worker.resume()
            self.pause_button.setText("暂停")
            self.status_label.setText("正在继续解析…")
            self.log.appendPlainText("▶ 已请求继续解析")
        else:
            self.worker.pause()
            self.pause_button.setText("继续")
            self.status_label.setText("正在暂停…")
            self.log.appendPlainText("⏸ 已请求暂停，正在等待当前帧安全写入")

    def _stop(self) -> None:
        if self.worker is not None:
            self.status_label.setText("正在停止…")
            self.pause_button.setEnabled(False)
            self.cancel_button.setEnabled(False)
            self.worker.cancel()

    def _on_bag_succeeded(self, bag_path: str, manifest: object) -> None:
        self._run_completed += 1
        self._remove_bag_path(Path(bag_path))
        frames = int(manifest.get("matched_frames", 0)) if isinstance(manifest, dict) else 0
        self.log.appendPlainText(
            f"✓ 已完成并移出待处理清单：{Path(bag_path).name}（{frames} 对帧）"
        )
        if self._run_completed < self._run_total:
            self.status_label.setText(f"已完成 {self._run_completed}/{self._run_total}，继续解析")

    def _on_progress(self, message: str, fraction: object) -> None:
        self.log.appendPlainText(message)
        if message.startswith("已暂停："):
            self.status_label.setText("已暂停")
        elif message.startswith("继续解析："):
            self.status_label.setText("正在解析")
        if isinstance(fraction, (float, int)):
            self.progress_bar.setValue(round(float(fraction) * 100))

    def _on_success(self, results: list[dict]) -> None:
        frames = sum(int(item.get("matched_frames", 0)) for item in results)
        self.status_label.setText("解析完成")
        self.progress_bar.setValue(100)
        self.log.appendPlainText(f"完成 {len(results)} 个 Bag，共 {frames} 对 RGB-D 帧。")

    def _on_stopped(self, message: str) -> None:
        self.status_label.setText("已停止")
        self.log.appendPlainText(message + "；已完成 Bag 已保留，当前 Bag 留在待处理清单。")
        QMessageBox.information(self, "任务已停止", "已完成结果已保留，可重新开始剩余清单。")

    def _on_failure(self, message: str) -> None:
        self.status_label.setText("解析失败")
        self.log.appendPlainText(f"失败：{message}")
        QMessageBox.critical(self, "解析失败", message)

    def _open_batch_config(self) -> None:
        """打开批次配置对话框"""
        from program.gui.batch_config_dialog import BatchConfigDialog

        dialog = BatchConfigDialog(self)
        if self.batch_config:
            dialog.set_config(self.batch_config)

        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.batch_config = dialog.get_config()
            self._update_batch_info_display()

    def _clear_batch_config(self) -> None:
        """关闭批次归档，输出恢复为按 Bag 文件名组织。"""
        self.batch_config = None
        self._update_batch_info_display()

    def _update_batch_info_display(self) -> None:
        """更新批次信息显示"""
        if not self.batch_config:
            self.batch_info_label.setText("未指定批次（按 Bag 名归档）")
            self.batch_info_label.setStyleSheet("color: #66717f; font-style: italic;")
            return

        info_parts = []
        metadata = self.batch_config.metadata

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

        if info_parts:
            self.batch_info_label.setText(" | ".join(info_parts))
            self.batch_info_label.setStyleSheet("color: #2563eb; font-weight: 500;")
        else:
            self.batch_info_label.setText(f"批次: {self.batch_config.batch_id}")
            self.batch_info_label.setStyleSheet("color: #2563eb; font-weight: 500;")

        # 如果配置了提取选项，更新界面显示
        if self.batch_config.extraction_options:
            opts = self.batch_config.extraction_options
            self.chunk_spin.setValue(opts.depth_chunk_frames)
            self.delta_spin.setValue(int(opts.max_match_delta_ms))
            rate_index = self.playback_rate_combo.findData(float(opts.playback_rate))
            if rate_index >= 0:
                self.playback_rate_combo.setCurrentIndex(rate_index)
            self.worker_spin.setValue(int(opts.bag_workers))
            self.imu_check.setChecked(bool(opts.write_imu))

    def _on_finished(self) -> None:
        self._set_running(False)
        worker = self.worker
        self.worker = None
        if worker is not None:
            worker.deleteLater()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self.worker is not None and self.worker.isRunning():
            QMessageBox.information(self, "任务运行中", "请先继续处理或停止任务，并等待当前写入安全结束。")
            event.ignore()
            return
        event.accept()


def run_gui() -> int:
    import sys

    app = QApplication(sys.argv)
    app.setApplicationName("Robot RGB-D Processor")
    window = MainWindow()
    window.show()
    return app.exec()
