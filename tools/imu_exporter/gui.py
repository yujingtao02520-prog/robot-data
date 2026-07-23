#!/usr/bin/env python3
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

try:
    from PyQt6.QtCore import QThread, pyqtSignal
    from PyQt6.QtGui import QCloseEvent, QDragEnterEvent, QDropEvent
    from PyQt6.QtWidgets import (
        QApplication,
        QCheckBox,
        QFileDialog,
        QGridLayout,
        QGroupBox,
        QHBoxLayout,
        QLabel,
        QLineEdit,
        QMainWindow,
        QMessageBox,
        QPlainTextEdit,
        QProgressBar,
        QPushButton,
        QVBoxLayout,
        QWidget,
    )
except ModuleNotFoundError as exc:
    print(f"缺少 GUI 依赖：{exc.name}。请按 environment.yml 安装 PyQt6。", file=sys.stderr)
    raise

try:
    from .exporter import export_bag_imu
    from tools.orbbec_loader.runtime import sdk_runtime_note
except ImportError:  # 支持 ``python gui.py`` 直接运行
    from exporter import export_bag_imu
    from tools.orbbec_loader.runtime import sdk_runtime_note


class ImuExportWorker(QThread):
    progress = pyqtSignal(str)
    succeeded = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(
        self,
        bag_path: Path,
        output_dir: Path,
        *,
        export_accel: bool,
        export_gyro: bool,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.options = {
            "bag_path": bag_path,
            "output_dir": output_dir,
            "export_accel": export_accel,
            "export_gyro": export_gyro,
        }

    def run(self) -> None:
        try:
            result = export_bag_imu(**self.options, progress=self.progress.emit)
        except Exception as exc:
            self.failed.emit(str(exc))
        else:
            self.succeeded.emit(result)


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.worker: ImuExportWorker | None = None
        self.setWindowTitle("Orbbec Bag IMU 导出器")
        self.resize(780, 540)
        self.setAcceptDrops(True)
        self._build_ui()
        self._apply_style()

    def _build_ui(self) -> None:
        root = QWidget(self)
        layout = QVBoxLayout(root)
        layout.setContentsMargins(24, 22, 24, 22)
        layout.setSpacing(14)

        title = QLabel("Orbbec Bag IMU 导出器", root)
        title.setObjectName("title")
        layout.addWidget(title)
        subtitle = QLabel("将 Orbbec .bag 中的加速度 / 陀螺仪导出为单个 imu.csv", root)
        subtitle.setObjectName("subtitle")
        layout.addWidget(subtitle)

        paths = QGroupBox("输入与输出", root)
        path_grid = QGridLayout(paths)
        path_grid.setHorizontalSpacing(10)
        path_grid.setVerticalSpacing(10)
        path_grid.addWidget(QLabel("Bag 文件"), 0, 0)
        self.bag_edit = QLineEdit(paths)
        self.bag_edit.setPlaceholderText("选择文件，或将 .bag 拖入窗口")
        self.bag_edit.textChanged.connect(self._bag_path_changed)
        path_grid.addWidget(self.bag_edit, 0, 1)
        self.bag_button = QPushButton("选择…", paths)
        self.bag_button.clicked.connect(self._choose_bag)
        path_grid.addWidget(self.bag_button, 0, 2)

        path_grid.addWidget(QLabel("输出目录"), 1, 0)
        self.output_edit = QLineEdit(paths)
        self.output_edit.setPlaceholderText("默认输出到 Bag 文件所在目录")
        path_grid.addWidget(self.output_edit, 1, 1)
        self.output_button = QPushButton("选择…", paths)
        self.output_button.clicked.connect(self._choose_output)
        path_grid.addWidget(self.output_button, 1, 2)
        layout.addWidget(paths)

        options = QGroupBox("导出内容", root)
        option_layout = QHBoxLayout(options)
        self.accel_check = QCheckBox("加速度 ACCEL (m/s²)", options)
        self.accel_check.setChecked(True)
        self.gyro_check = QCheckBox("陀螺仪 GYRO (rad/s)", options)
        self.gyro_check.setChecked(True)
        option_layout.addWidget(self.accel_check)
        option_layout.addWidget(self.gyro_check)
        option_layout.addStretch(1)
        layout.addWidget(options)

        action_row = QHBoxLayout()
        self.status_label = QLabel("就绪", root)
        self.status_label.setObjectName("status")
        action_row.addWidget(self.status_label, 1)
        self.start_button = QPushButton("开始导出", root)
        self.start_button.setObjectName("primaryButton")
        self.start_button.clicked.connect(self._start_export)
        action_row.addWidget(self.start_button)
        layout.addLayout(action_row)

        self.progress_bar = QProgressBar(root)
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(False)
        layout.addWidget(self.progress_bar)

        self.log = QPlainTextEdit(root)
        self.log.setReadOnly(True)
        self.log.setPlaceholderText("导出日志")
        self.log.setMaximumBlockCount(500)
        layout.addWidget(self.log, 1)

        runtime = QLabel(sdk_runtime_note(), root)
        runtime.setObjectName("runtimeNote")
        runtime.setWordWrap(True)
        layout.addWidget(runtime)
        self.setCentralWidget(root)

    def _apply_style(self) -> None:
        self.setStyleSheet(
            """
            QMainWindow { background: #f4f6f8; }
            QWidget { color: #20252b; font-size: 14px; }
            QLabel#title { color: #14233b; font-size: 27px; font-weight: 700; }
            QLabel#subtitle, QLabel#runtimeNote { color: #66717f; }
            QLabel#runtimeNote { font-size: 12px; }
            QLabel#status { color: #334155; font-weight: 600; }
            QGroupBox {
                background: white; border: 1px solid #dce2e8; border-radius: 8px;
                font-weight: 600; margin-top: 10px; padding: 12px;
            }
            QGroupBox::title { subcontrol-origin: margin; left: 12px; padding: 0 5px; }
            QLineEdit, QPlainTextEdit {
                background: white; border: 1px solid #cfd7df; border-radius: 5px;
                padding: 7px; selection-background-color: #2563eb;
            }
            QCheckBox { spacing: 8px; }
            QPushButton {
                background: #e8edf3; border: 1px solid #cbd4df; border-radius: 5px;
                padding: 7px 15px;
            }
            QPushButton:hover { background: #dde5ee; }
            QPushButton:disabled { color: #8b95a1; background: #edf0f3; }
            QPushButton#primaryButton { color: white; background: #2563eb; border-color: #2563eb; font-weight: 600; }
            QPushButton#primaryButton:hover { background: #1d4ed8; }
            QProgressBar { background: #dfe5eb; border: 0; border-radius: 3px; height: 6px; }
            QProgressBar::chunk { background: #2563eb; border-radius: 3px; }
            """
        )

    def _choose_bag(self) -> None:
        start = self.bag_edit.text().strip() or str(Path.home())
        path, _ = QFileDialog.getOpenFileName(
            self, "选择 Orbbec Bag", start, "Orbbec Bag (*.bag);;所有文件 (*)"
        )
        if path:
            self.bag_edit.setText(path)

    def _choose_output(self) -> None:
        start = self.output_edit.text().strip()
        if not start:
            bag = Path(self.bag_edit.text().strip()).expanduser()
            start = str(bag.parent if bag.name else Path.home())
        path = QFileDialog.getExistingDirectory(self, "选择输出目录", start)
        if path:
            self.output_edit.setText(path)

    def _bag_path_changed(self, raw_path: str) -> None:
        if self.output_edit.text().strip():
            return
        path = Path(raw_path.strip()).expanduser()
        if path.is_file():
            self.output_edit.setPlaceholderText(f"默认：{path.parent}")

    def _set_running(self, running: bool) -> None:
        for control in (
            self.bag_edit,
            self.bag_button,
            self.output_edit,
            self.output_button,
            self.accel_check,
            self.gyro_check,
            self.start_button,
        ):
            control.setEnabled(not running)
        if running:
            self.progress_bar.setRange(0, 0)
        else:
            self.progress_bar.setRange(0, 100)

    def _start_export(self) -> None:
        bag_path = Path(self.bag_edit.text().strip()).expanduser()
        if not bag_path.is_file() or bag_path.suffix.lower() != ".bag":
            QMessageBox.warning(self, "输入无效", "请选择一个有效的 .bag 文件。")
            return
        if not self.accel_check.isChecked() and not self.gyro_check.isChecked():
            QMessageBox.warning(self, "未选择内容", "请至少选择 ACCEL 或 GYRO。")
            return
        output_text = self.output_edit.text().strip()
        output_dir = Path(output_text).expanduser() if output_text else bag_path.parent
        try:
            output_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            QMessageBox.critical(self, "输出目录错误", str(exc))
            return

        self.log.clear()
        self.status_label.setText(f"正在导出 {bag_path.name}")
        self.log.appendPlainText(f"输入：{bag_path.resolve()}")
        self.log.appendPlainText(f"输出目录：{output_dir.resolve()}")
        self._set_running(True)
        self.worker = ImuExportWorker(
            bag_path,
            output_dir,
            export_accel=self.accel_check.isChecked(),
            export_gyro=self.gyro_check.isChecked(),
            parent=self,
        )
        self.worker.progress.connect(self.log.appendPlainText)
        self.worker.succeeded.connect(self._export_succeeded)
        self.worker.failed.connect(self._export_failed)
        self.worker.finished.connect(self._worker_finished)
        self.worker.start()

    def _export_succeeded(self, result: dict[str, Any]) -> None:
        self.log.appendPlainText(
            f"ACCEL：{result['accel_count']} 条 @ {result['accel_rate_hz']}"
            f"（名义 {result['accel_nominal_rate']}）"
        )
        self.log.appendPlainText(
            f"GYRO ：{result['gyro_count']} 条 @ {result['gyro_rate_hz']}"
            f"（名义 {result['gyro_nominal_rate']}）"
        )
        self.log.appendPlainText(f"输出文件：{result['output_path']}")
        self.status_label.setText("导出完成")
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(100)

    def _export_failed(self, message: str) -> None:
        self.log.appendPlainText(f"导出失败：{message}")
        self.status_label.setText("导出失败")
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        QMessageBox.critical(self, "导出失败", message)

    def _worker_finished(self) -> None:
        self._set_running(False)
        if self.status_label.text().startswith("正在导出"):
            self.status_label.setText("导出结束")
        worker = self.worker
        self.worker = None
        if worker is not None:
            worker.deleteLater()

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        urls = event.mimeData().urls()
        if any(url.isLocalFile() and url.toLocalFile().lower().endswith(".bag") for url in urls):
            event.acceptProposedAction()

    def dropEvent(self, event: QDropEvent) -> None:
        for url in event.mimeData().urls():
            path = url.toLocalFile()
            if url.isLocalFile() and path.lower().endswith(".bag"):
                self.bag_edit.setText(path)
                event.acceptProposedAction()
                break

    def closeEvent(self, event: QCloseEvent) -> None:
        if self.worker is not None and self.worker.isRunning():
            QMessageBox.information(
                self, "正在导出", "导出完成后才能关闭窗口，以避免输出文件损坏。"
            )
            event.ignore()
            return
        event.accept()


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("Orbbec Bag IMU Exporter")
    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
