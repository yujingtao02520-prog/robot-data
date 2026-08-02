from __future__ import annotations

import multiprocessing
from pathlib import Path
import sys
import threading

from PyQt6.QtCore import QThread, pyqtSignal
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from program.extractor import ExtractOptions, extract_many
from tools.orbbec_loader.runtime import sdk_runtime_note


class AlignmentWorker(QThread):
    progress_changed = pyqtSignal(str, object)
    completed = pyqtSignal(object)
    failed = pyqtSignal(str)
    stopped = pyqtSignal()

    def __init__(self, bags: list[Path], output: Path, options: ExtractOptions) -> None:
        super().__init__()
        self.bags = bags
        self.output = output
        self.options = options
        self.cancel_event = threading.Event()
        self.pause_event = threading.Event()

    def run(self) -> None:
        try:
            result = extract_many(
                self.bags,
                self.output,
                self.options,
                progress=lambda message, fraction: self.progress_changed.emit(
                    message, fraction
                ),
                cancel_event=self.cancel_event,
                pause_event=self.pause_event,
            )
        except InterruptedError:
            self.stopped.emit()
        except Exception as exc:
            self.failed.emit(str(exc))
        else:
            self.completed.emit(result)


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.worker: AlignmentWorker | None = None
        self.output_dir: Path | None = None
        self.setWindowTitle("Litchi D2C Aligner")
        self.resize(860, 650)

        root = QWidget(self)
        layout = QVBoxLayout(root)
        title = QLabel("Orbbec Bag Depth → Color 对齐")
        title.setStyleSheet("font-size: 22px; font-weight: 700;")
        layout.addWidget(title)
        layout.addWidget(QLabel(sdk_runtime_note()))

        row = QHBoxLayout()
        add_files = QPushButton("添加 Bag…")
        add_files.clicked.connect(self.add_files)
        row.addWidget(add_files)
        add_folder = QPushButton("扫描目录…")
        add_folder.clicked.connect(self.add_folder)
        row.addWidget(add_folder)
        remove = QPushButton("移除选中")
        remove.clicked.connect(self.remove_selected)
        row.addWidget(remove)
        clear = QPushButton("清空")
        clear.clicked.connect(lambda: self.bag_list.clear())
        row.addWidget(clear)
        row.addStretch(1)
        layout.addLayout(row)

        self.bag_list = QListWidget()
        self.bag_list.setSelectionMode(
            QAbstractItemView.SelectionMode.ExtendedSelection
        )
        layout.addWidget(self.bag_list, 1)

        output_row = QHBoxLayout()
        self.output_label = QLabel("尚未选择输出目录")
        output_row.addWidget(self.output_label, 1)
        choose_output = QPushButton("选择输出目录…")
        choose_output.clicked.connect(self.choose_output)
        output_row.addWidget(choose_output)
        layout.addLayout(output_row)

        form = QFormLayout()
        self.rate = QComboBox()
        for label, value in (("1×（完整性优先）", 1.0), ("2×", 2.0), ("4×", 4.0)):
            self.rate.addItem(label, value)
        form.addRow("SDK 回放倍率", self.rate)
        self.workers = QSpinBox()
        self.workers.setRange(1, 4)
        self.workers.setValue(1)
        form.addRow("Bag 并发进程", self.workers)
        self.chunk_frames = QSpinBox()
        self.chunk_frames.setRange(1, 300)
        self.chunk_frames.setValue(30)
        form.addRow("Depth 每个 NPZ 帧数", self.chunk_frames)
        self.compression = QSpinBox()
        self.compression.setRange(1, 9)
        self.compression.setValue(1)
        form.addRow("NPZ 压缩级别", self.compression)
        self.imu = QCheckBox("导出 imu.csv")
        self.imu.setChecked(True)
        form.addRow("IMU", self.imu)
        self.video = QCheckBox("生成 rgb.mp4（默认 NVENC）")
        self.video.setChecked(True)
        form.addRow("RGB 视频", self.video)
        layout.addLayout(form)

        self.status = QLabel("就绪")
        layout.addWidget(self.status)
        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setFormat("%p%")
        layout.addWidget(self.progress)

        actions = QHBoxLayout()
        self.pause_button = QPushButton("暂停")
        self.pause_button.setEnabled(False)
        self.pause_button.clicked.connect(self.toggle_pause)
        actions.addWidget(self.pause_button)
        self.stop_button = QPushButton("安全停止")
        self.stop_button.setEnabled(False)
        self.stop_button.clicked.connect(self.stop)
        actions.addWidget(self.stop_button)
        actions.addStretch(1)
        self.start_button = QPushButton("开始对齐")
        self.start_button.clicked.connect(self.start)
        actions.addWidget(self.start_button)
        layout.addLayout(actions)
        self.setCentralWidget(root)

    def _existing_paths(self) -> set[str]:
        return {self.bag_list.item(i).text() for i in range(self.bag_list.count())}

    def _add_paths(self, paths: list[Path]) -> None:
        existing = self._existing_paths()
        for path in sorted(paths):
            resolved = str(path.expanduser().resolve())
            if resolved not in existing:
                self.bag_list.addItem(resolved)
                existing.add(resolved)

    def add_files(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(self, "选择 Bag", "", "Bag (*.bag)")
        self._add_paths([Path(path) for path in paths])

    def add_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "选择包含 Bag 的目录")
        if folder:
            self._add_paths(list(Path(folder).rglob("*.bag")))

    def remove_selected(self) -> None:
        for item in self.bag_list.selectedItems():
            self.bag_list.takeItem(self.bag_list.row(item))

    def choose_output(self) -> None:
        selected = QFileDialog.getExistingDirectory(self, "选择输出目录")
        if selected:
            self.output_dir = Path(selected)
            self.output_label.setText(str(self.output_dir))

    def _set_running(self, running: bool) -> None:
        self.start_button.setEnabled(not running)
        self.pause_button.setEnabled(running)
        self.stop_button.setEnabled(running)

    def start(self) -> None:
        bags = [Path(self.bag_list.item(i).text()) for i in range(self.bag_list.count())]
        if not bags or self.output_dir is None:
            QMessageBox.warning(self, "缺少输入", "请先添加 Bag 并选择输出目录。")
            return
        if self.rate.currentData() != 1.0 or self.workers.value() != 1:
            answer = QMessageBox.question(
                self,
                "完整性提醒",
                "2×/4×回放或多进程可能在慢盘上造成丢帧。是否继续？",
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        options = ExtractOptions(
            playback_rate=float(self.rate.currentData()),
            bag_workers=self.workers.value(),
            depth_chunk_frames=self.chunk_frames.value(),
            npz_compression_level=self.compression.value(),
            npz_workers=2,
            npz_max_pending_chunks=4,
            write_imu=self.imu.isChecked(),
            write_rgb_video=self.video.isChecked(),
        )
        self.worker = AlignmentWorker(bags, self.output_dir, options)
        self.worker.progress_changed.connect(self.on_progress)
        self.worker.completed.connect(self.on_completed)
        self.worker.failed.connect(self.on_failed)
        self.worker.stopped.connect(self.on_stopped)
        self._set_running(True)
        self.status.setText("正在对齐…")
        self.worker.start()

    def on_progress(self, message: str, fraction: object) -> None:
        self.status.setText(message)
        if isinstance(fraction, (float, int)):
            self.progress.setValue(round(float(fraction) * 1000))

    def on_completed(self, results: object) -> None:
        count = len(results) if isinstance(results, list) else 0
        self.progress.setValue(1000)
        self.status.setText(f"完成：{count} 个 Bag")
        self._set_running(False)
        QMessageBox.information(self, "完成", f"已完成 {count} 个 Bag。")

    def on_failed(self, message: str) -> None:
        self.status.setText(f"失败：{message}")
        self._set_running(False)
        QMessageBox.critical(self, "D2C 对齐失败", message)

    def on_stopped(self) -> None:
        self.status.setText("任务已安全停止")
        self._set_running(False)

    def toggle_pause(self) -> None:
        if self.worker is None:
            return
        if self.worker.pause_event.is_set():
            self.worker.pause_event.clear()
            self.pause_button.setText("暂停")
            self.status.setText("继续处理中…")
        else:
            self.worker.pause_event.set()
            self.pause_button.setText("继续")
            self.status.setText("正在等待暂停点…")

    def stop(self) -> None:
        if self.worker is not None:
            self.worker.cancel_event.set()
            self.worker.pause_event.clear()
            self.status.setText("正在安全停止…")

    def closeEvent(self, event) -> None:  # noqa: N802
        if self.worker is not None and self.worker.isRunning():
            QMessageBox.warning(self, "任务运行中", "请先安全停止任务。")
            event.ignore()
            return
        event.accept()


def main() -> int:
    app = QApplication(sys.argv)
    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    multiprocessing.freeze_support()
    raise SystemExit(main())
