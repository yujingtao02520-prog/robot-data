"""综合 HTML 报告 GUI：选择数据根目录、后台扫描、生成并打开报告。"""
from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import QThread, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from program.html_report import generate_html_report


PROJECT_ROOT = Path(__file__).resolve().parents[2]


def default_report_output(source_root: Path) -> Path:
    """旧工作流报告留在工作目录；标准服务器树写入 reports。"""
    source_root = source_root.expanduser().resolve()
    if (source_root / "analyze.py").is_file():
        return source_root / "report_current.html"
    return source_root / "reports" / "report.html"


class ReportWorker(QThread):
    completed = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(
        self,
        source_root: Path,
        output_path: Path,
        parent: QWidget | None = None,
        *,
        auto_reload_seconds: int | None = None,
    ) -> None:
        super().__init__(parent)
        self.source_root = source_root
        self.output_path = output_path
        self.auto_reload_seconds = auto_reload_seconds

    def run(self) -> None:
        try:
            result = generate_html_report(
                self.source_root,
                self.output_path,
                auto_reload_seconds=self.auto_reload_seconds,
            )
        except Exception as exc:
            self.failed.emit(str(exc))
            return
        self.completed.emit(result)


class ReportPage(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.worker: ReportWorker | None = None
        self.current_report: Path | None = None
        self._output_is_automatic = True
        self._generation_was_automatic = False
        self._refresh_pending = False
        self._live_timer = QTimer(self)
        self._live_timer.timeout.connect(self._live_refresh_tick)
        self._build_ui()
        legacy_root = PROJECT_ROOT / "data restore"
        if legacy_root.is_dir():
            self._set_source(legacy_root)

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 18, 22, 18)
        layout.setSpacing(12)

        title = QLabel("综合 HTML 报告", self)
        title.setObjectName("title")
        layout.addWidget(title)
        subtitle = QLabel(
            "支持当前 raw / processed / reports 文件树，也支持旧世纪金源工作流目录。"
            "报告包含店铺、摊位、日期、场次、检测进度和异常 Bag，可离线打开。",
            self,
        )
        subtitle.setObjectName("subtitle")
        subtitle.setWordWrap(True)
        layout.addWidget(subtitle)

        source_row = QHBoxLayout()
        source_row.addWidget(QLabel("数据或工作流目录", self))
        self.source_edit = QLineEdit(self)
        self.source_edit.setPlaceholderText("例如：/path/to/server-root 或 data restore")
        self.source_edit.editingFinished.connect(self._source_edited)
        source_row.addWidget(self.source_edit, 1)
        source_button = QPushButton("选择…", self)
        source_button.clicked.connect(self._choose_source)
        source_row.addWidget(source_button)
        layout.addLayout(source_row)

        output_row = QHBoxLayout()
        output_row.addWidget(QLabel("报告输出文件", self))
        self.output_edit = QLineEdit(self)
        self.output_edit.setPlaceholderText("选择来源后自动设置")
        self.output_edit.textEdited.connect(self._mark_output_manual)
        output_row.addWidget(self.output_edit, 1)
        output_button = QPushButton("选择…", self)
        output_button.clicked.connect(self._choose_output)
        output_row.addWidget(output_button)
        default_button = QPushButton("恢复默认", self)
        default_button.clicked.connect(self._restore_default_output)
        output_row.addWidget(default_button)
        layout.addLayout(output_row)

        safety = QLabel(
            "只读扫描：不会打开 Bag 二进制内容，也不会加载旧 scan_cache.pkl；"
            "仅读取目录、文件大小、工作流状态及检测结果 JSON。"
            "重复检测按唯一 Bag 去重，拒绝结果优先。",
            self,
        )
        safety.setObjectName("subtitle")
        safety.setWordWrap(True)
        layout.addWidget(safety)

        action_row = QHBoxLayout()
        self.status_label = QLabel("就绪", self)
        action_row.addWidget(self.status_label, 1)
        self.live_refresh_check = QCheckBox("实时更新", self)
        self.live_refresh_check.setToolTip(
            "按设定周期在后台重新扫描并原子更新报告；不会并发重复扫描。"
        )
        self.live_refresh_check.toggled.connect(self._live_refresh_toggled)
        action_row.addWidget(self.live_refresh_check)
        self.refresh_interval_spin = QSpinBox(self)
        self.refresh_interval_spin.setRange(15, 3600)
        self.refresh_interval_spin.setValue(60)
        self.refresh_interval_spin.setSuffix(" 秒")
        self.refresh_interval_spin.setToolTip(
            "NFS或数据量很大时建议60秒以上，避免统计扫描影响上传与解析。"
        )
        self.refresh_interval_spin.valueChanged.connect(self._live_interval_changed)
        action_row.addWidget(self.refresh_interval_spin)
        self.auto_open_check = QCheckBox("完成后自动打开", self)
        self.auto_open_check.setChecked(True)
        action_row.addWidget(self.auto_open_check)
        self.open_folder_button = QPushButton("打开所在目录", self)
        self.open_folder_button.setEnabled(False)
        self.open_folder_button.clicked.connect(self._open_output_folder)
        action_row.addWidget(self.open_folder_button)
        self.open_button = QPushButton("打开报告", self)
        self.open_button.setEnabled(False)
        self.open_button.clicked.connect(self._open_report)
        action_row.addWidget(self.open_button)
        self.generate_button = QPushButton("生成 / 刷新报告", self)
        self.generate_button.setObjectName("primaryButton")
        self.generate_button.clicked.connect(self._start_generation)
        action_row.addWidget(self.generate_button)
        layout.addLayout(action_row)

        self.progress_bar = QProgressBar(self)
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        layout.addWidget(self.progress_bar)

        self.log = QPlainTextEdit(self)
        self.log.setReadOnly(True)
        self.log.setPlaceholderText("报告扫描与生成日志")
        self.log.setMinimumHeight(220)
        layout.addWidget(self.log, 1)

    def _set_source(self, path: Path) -> None:
        resolved = path.expanduser().resolve()
        self.source_edit.setText(str(resolved))
        if self._output_is_automatic:
            self.output_edit.setText(str(default_report_output(resolved)))
        self._refresh_existing_report()

    def _source_edited(self) -> None:
        text = self.source_edit.text().strip()
        if not text:
            return
        self._set_source(Path(text))

    def _mark_output_manual(self, _text: str) -> None:
        self._output_is_automatic = False
        self._refresh_existing_report()

    def _restore_default_output(self) -> None:
        text = self.source_edit.text().strip()
        if not text:
            QMessageBox.warning(self, "缺少来源", "请先选择数据或旧工作流目录。")
            return
        self._output_is_automatic = True
        self.output_edit.setText(str(default_report_output(Path(text))))
        self._refresh_existing_report()

    def _choose_source(self) -> None:
        path = QFileDialog.getExistingDirectory(
            self,
            "选择数据或旧工作流目录",
            self.source_edit.text().strip() or str(PROJECT_ROOT),
        )
        if path:
            self._set_source(Path(path))

    def _choose_output(self) -> None:
        suggested = self.output_edit.text().strip()
        path, _ = QFileDialog.getSaveFileName(
            self,
            "选择报告输出文件",
            suggested,
            "HTML 报告 (*.html);;所有文件 (*)",
        )
        if path:
            if not Path(path).suffix:
                path += ".html"
            self._output_is_automatic = False
            self.output_edit.setText(path)
            self._refresh_existing_report()

    def _paths(self) -> tuple[Path, Path] | None:
        source_text = self.source_edit.text().strip()
        output_text = self.output_edit.text().strip()
        if not source_text:
            QMessageBox.warning(self, "缺少来源", "请选择数据或旧工作流目录。")
            return None
        source = Path(source_text).expanduser().resolve()
        if not source.is_dir():
            QMessageBox.warning(self, "来源不存在", f"目录不存在：\n{source}")
            return None
        if not output_text:
            output = default_report_output(source)
            self.output_edit.setText(str(output))
        else:
            output = Path(output_text).expanduser().resolve()
        if output.suffix.lower() not in (".html", ".htm"):
            QMessageBox.warning(self, "输出格式错误", "报告输出文件必须是 .html 或 .htm。")
            return None
        return source, output

    def _live_refresh_toggled(self, enabled: bool) -> None:
        if not enabled:
            self._live_timer.stop()
            self._refresh_pending = False
            self.status_label.setText("实时更新已关闭")
            return
        if self._paths() is None:
            self.live_refresh_check.blockSignals(True)
            self.live_refresh_check.setChecked(False)
            self.live_refresh_check.blockSignals(False)
            return
        self._live_timer.start(self.refresh_interval_spin.value() * 1000)
        self.log.appendPlainText(
            f"已开启实时更新：每 {self.refresh_interval_spin.value()} 秒刷新一次。"
        )
        self._start_generation(automatic=True)

    def _live_interval_changed(self, seconds: int) -> None:
        if self.live_refresh_check.isChecked():
            self._live_timer.start(int(seconds) * 1000)
            self.status_label.setText(f"实时更新运行中 · 每 {seconds} 秒")

    def _live_refresh_tick(self) -> None:
        if self.is_running():
            self._refresh_pending = True
            self.status_label.setText("正在刷新 · 已排队下一次更新")
            return
        self._start_generation(automatic=True)

    def _start_generation(
        self,
        _checked: bool = False,
        *,
        automatic: bool = False,
    ) -> None:
        if self.is_running():
            if automatic:
                self._refresh_pending = True
            return
        paths = self._paths()
        if paths is None:
            return
        source, output = paths
        self._generation_was_automatic = automatic
        if not automatic:
            self.current_report = None
            self.open_button.setEnabled(False)
            self.open_folder_button.setEnabled(False)
            self.log.clear()
            self.log.appendPlainText(f"来源：{source}")
            self.log.appendPlainText(f"输出：{output}")
        self.generate_button.setEnabled(False)
        self.status_label.setText(
            "正在实时刷新…" if automatic else "正在只读扫描…"
        )
        self.progress_bar.setRange(0, 0)
        self.log.appendPlainText(
            "实时刷新：正在统计最新目录和文件大小…"
            if automatic
            else "正在统计目录、Bag 元数据和检测结果，请稍候…"
        )
        reload_seconds = (
            self.refresh_interval_spin.value()
            if self.live_refresh_check.isChecked()
            else None
        )
        self.worker = ReportWorker(
            source,
            output,
            parent=self,
            auto_reload_seconds=reload_seconds,
        )
        self.worker.completed.connect(self._generation_finished)
        self.worker.failed.connect(self._generation_failed)
        self.worker.finished.connect(self._worker_stopped)
        self.worker.start()

    def _generation_finished(self, result: object) -> None:
        report = Path(result).expanduser().resolve()
        self.current_report = report
        self.status_label.setText(
            f"实时报告已更新 · 每 {self.refresh_interval_spin.value()} 秒"
            if self.live_refresh_check.isChecked()
            else "报告已生成"
        )
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(100)
        self.open_button.setEnabled(report.is_file())
        self.open_folder_button.setEnabled(report.parent.is_dir())
        self.log.appendPlainText(f"完成：{report}")
        if self.auto_open_check.isChecked() and not self._generation_was_automatic:
            self._open_report()

    def _generation_failed(self, message: str) -> None:
        self.status_label.setText(
            "实时刷新失败，将按周期重试"
            if self._generation_was_automatic and self.live_refresh_check.isChecked()
            else "生成失败"
        )
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.log.appendPlainText("错误：" + message)
        if not self._generation_was_automatic:
            QMessageBox.critical(self, "报告生成失败", message)

    def _worker_stopped(self) -> None:
        self.generate_button.setEnabled(True)
        worker = self.worker
        self.worker = None
        if worker is not None:
            worker.deleteLater()
        if self.live_refresh_check.isChecked() and self._refresh_pending:
            self._refresh_pending = False
            QTimer.singleShot(0, lambda: self._start_generation(automatic=True))

    def _refresh_existing_report(self) -> None:
        text = self.output_edit.text().strip()
        report = Path(text).expanduser().resolve() if text else None
        exists = report is not None and report.is_file()
        self.current_report = report if exists else None
        self.open_button.setEnabled(exists and not self.is_running())
        self.open_folder_button.setEnabled(
            report is not None and report.parent.is_dir() and not self.is_running()
        )

    def _open_report(self) -> None:
        report = self.current_report
        if report is None:
            text = self.output_edit.text().strip()
            report = Path(text).expanduser().resolve() if text else None
        if report is None or not report.is_file():
            QMessageBox.warning(self, "报告不存在", "请先生成报告。")
            return
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(report))):
            QMessageBox.warning(self, "打开失败", f"无法打开报告：\n{report}")

    def _open_output_folder(self) -> None:
        text = self.output_edit.text().strip()
        folder = Path(text).expanduser().resolve().parent if text else None
        if folder is None or not folder.is_dir():
            QMessageBox.warning(self, "目录不存在", "报告所在目录尚不存在。")
            return
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder))):
            QMessageBox.warning(self, "打开失败", f"无法打开目录：\n{folder}")

    def is_running(self) -> bool:
        return self.worker is not None and self.worker.isRunning()
