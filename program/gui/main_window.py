from __future__ import annotations

import threading
from pathlib import Path

from PyQt6.QtCore import QThread, pyqtSignal
from PyQt6.QtGui import QCloseEvent
from PyQt6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QFormLayout,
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
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from program.batch_config import BatchConfig
from program.extractor import ExtractOptions, extract_many, find_intrinsics_file
from program.gui.data_viewer import DataViewerPage


class ExtractWorker(QThread):
    progress = pyqtSignal(str, object)
    succeeded = pyqtSignal(object)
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

    def cancel(self) -> None:
        self.cancel_event.set()

    def run(self) -> None:
        try:
            result = extract_many(
                self.bags,
                self.output_dir,
                self.options,
                batch_config=self.batch_config,
                progress=lambda message, fraction: self.progress.emit(message, fraction),
                cancel_event=self.cancel_event,
            )
        except InterruptedError:
            self.failed.emit("任务已取消")
        except Exception as exc:
            self.failed.emit(str(exc))
        else:
            self.succeeded.emit(result)


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.worker: ExtractWorker | None = None
        self.batch_config: BatchConfig | None = None
        self.setWindowTitle("机器人 RGB-D 数据解析器")
        self.resize(880, 650)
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
            "选择数据文件夹或 Bag，自动配对相机参数 JSON，输出 RGB、原始 Depth 和匹配报告。",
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
        self.batch_config_button = QPushButton("批次配置…", root)
        self.batch_config_button.clicked.connect(self._open_batch_config)
        row.addWidget(self.batch_config_button)
        row.addStretch(1)
        layout.addLayout(row)

        self.bag_list = QListWidget(root)
        self.bag_list.setMinimumHeight(130)
        layout.addWidget(self.bag_list)

        # 批次信息显示区域
        self.batch_info_label = QLabel("未配置批次信息", root)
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
        self.chunk_spin.setRange(30, 1000)
        self.chunk_spin.setValue(120)
        self.chunk_spin.setSuffix(" 帧/块")
        form.addRow("Depth 分块", self.chunk_spin)

        self.delta_spin = QSpinBox(root)
        self.delta_spin.setRange(1, 1000)
        self.delta_spin.setValue(50)
        self.delta_spin.setSuffix(" ms")
        form.addRow("最大匹配误差", self.delta_spin)
        layout.addLayout(form)

        action_row = QHBoxLayout()
        self.status_label = QLabel("就绪", root)
        action_row.addWidget(self.status_label, 1)
        self.cancel_button = QPushButton("取消", root)
        self.cancel_button.setEnabled(False)
        self.cancel_button.clicked.connect(self._cancel)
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

    def _add_paths(self, paths: list[Path]) -> None:
        existing = {self.bag_list.item(i).text() for i in range(self.bag_list.count())}
        paired = 0
        missing = 0
        for path in paths:
            resolved = str(path.expanduser().resolve())
            if resolved not in existing:
                self.bag_list.addItem(resolved)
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
            self.output_button,
            self.output_edit,
            self.chunk_spin,
            self.delta_spin,
            self.start_button,
            self.bag_list,
        ):
            widget.setEnabled(not running)
        self.cancel_button.setEnabled(running)

    def _start(self) -> None:
        bags = [Path(self.bag_list.item(i).text()) for i in range(self.bag_list.count())]
        if not bags:
            QMessageBox.warning(self, "没有输入", "请至少选择一个 .bag 文件。")
            return
        output_text = self.output_edit.text().strip()
        if not output_text:
            QMessageBox.warning(self, "没有输出目录", "请选择输出目录。")
            return
        output_dir = Path(output_text).expanduser()
        output_dir.mkdir(parents=True, exist_ok=True)

        # 使用批次配置的选项，如果没有配置则使用界面选项
        if self.batch_config and self.batch_config.extraction_options:
            options = self.batch_config.extraction_options
        else:
            options = ExtractOptions(
                depth_chunk_frames=self.chunk_spin.value(),
                max_match_delta_ms=float(self.delta_spin.value()),
            )

        self.log.clear()
        self.progress_bar.setValue(0)
        self.status_label.setText("正在解析")
        self._set_running(True)
        self.worker = ExtractWorker(bags, output_dir, options, self.batch_config, self)
        self.worker.progress.connect(self._on_progress)
        self.worker.succeeded.connect(self._on_success)
        self.worker.failed.connect(self._on_failure)
        self.worker.finished.connect(self._on_finished)
        self.worker.start()

    def _cancel(self) -> None:
        if self.worker is not None:
            self.status_label.setText("正在取消…")
            self.worker.cancel()

    def _on_progress(self, message: str, fraction: object) -> None:
        self.log.appendPlainText(message)
        if isinstance(fraction, (float, int)):
            self.progress_bar.setValue(round(float(fraction) * 100))

    def _on_success(self, results: list[dict]) -> None:
        frames = sum(int(item.get("matched_frames", 0)) for item in results)
        self.status_label.setText("解析完成")
        self.progress_bar.setValue(100)
        self.log.appendPlainText(f"完成 {len(results)} 个 Bag，共 {frames} 对 RGB-D 帧。")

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

    def _update_batch_info_display(self) -> None:
        """更新批次信息显示"""
        if not self.batch_config:
            self.batch_info_label.setText("未配置批次信息")
            self.batch_info_label.setStyleSheet("color: #66717f; font-style: italic;")
            return

        info_parts = []
        metadata = self.batch_config.metadata

        if metadata.store_name:
            info_parts.append(f"📌 {metadata.store_name}")
        if metadata.location_code:
            info_parts.append(f"📍 {metadata.location_code}")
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

    def _on_finished(self) -> None:
        self._set_running(False)
        worker = self.worker
        self.worker = None
        if worker is not None:
            worker.deleteLater()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self.worker is not None and self.worker.isRunning():
            QMessageBox.information(self, "任务运行中", "请先取消任务并等待当前写入安全结束。")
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
