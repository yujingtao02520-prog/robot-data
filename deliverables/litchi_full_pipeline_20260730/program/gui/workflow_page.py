"""全流程 GUI 页面：配置、阶段选择、运行状态和报告入口。"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from PyQt6.QtCore import QThread, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from program.workflow import WorkflowConfig
from program.workflow_stages import (
    STAGE_LABELS,
    STAGE_ORDER,
    run_selected_workflow,
)


STAGE_IO_TEXT = {
    "intake": (
        "现场来源目录中的 Bag",
        "bag_inventory.csv / bad_bags.csv",
    ),
    "archive": (
        "质检结果 + 合格 Bag",
        "raw 分类文件树",
    ),
    "extract": (
        "raw 文件树中的 Bag",
        "processed RGB / Depth / IMU / manifest",
    ),
    "validate": (
        "processed 输出",
        "validations/*.json",
    ),
    "analyze": (
        "raw / processed / validation",
        "analysis/*.json + Markdown 分析报告",
    ),
}


class WorkflowWorker(QThread):
    message = pyqtSignal(str)
    completed = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(
        self,
        config: WorkflowConfig,
        stages: tuple[str, ...],
        skip_sdk_probe: bool,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.config = config
        self.stages = stages
        self.skip_sdk_probe = skip_sdk_probe

    def run(self) -> None:
        try:
            result = run_selected_workflow(
                self.config,
                stages=self.stages,
                skip_sdk_probe=self.skip_sdk_probe,
                progress=self.message.emit,
            )
        except Exception as exc:
            self.failed.emit(str(exc))
            return
        self.completed.emit(result)


class WorkflowPage(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.worker: WorkflowWorker | None = None
        self.config: WorkflowConfig | None = None
        self.report_root: Path | None = None
        self.stage_checks: dict[str, QCheckBox] = {}
        self.stage_rows: dict[str, int] = {}
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 18, 22, 18)
        layout.setSpacing(10)

        title = QLabel("数据入库与 D2C 全流程", self)
        title.setObjectName("title")
        layout.addWidget(title)
        subtitle = QLabel(
            "可一键执行全部阶段，也可只运行已有输入对应的某个阶段；"
            "每个阶段都会记录输入、输出、耗时、统计和错误。",
            self,
        )
        subtitle.setObjectName("subtitle")
        subtitle.setWordWrap(True)
        layout.addWidget(subtitle)

        config_row = QHBoxLayout()
        config_row.addWidget(QLabel("工作流配置", self))
        self.config_edit = QLineEdit(self)
        self.config_edit.setPlaceholderText("选择 full_workflow.json")
        config_row.addWidget(self.config_edit, 1)
        choose_button = QPushButton("选择配置…", self)
        choose_button.clicked.connect(self._choose_config)
        config_row.addWidget(choose_button)
        load_button = QPushButton("读取配置", self)
        load_button.clicked.connect(self._load_config)
        config_row.addWidget(load_button)
        layout.addLayout(config_row)

        incoming_row = QHBoxLayout()
        incoming_row.addWidget(QLabel("现场根目录", self))
        self.incoming_edit = QLineEdit(self)
        self.incoming_edit.setPlaceholderText("留空则使用配置中的 incoming_root")
        incoming_row.addWidget(self.incoming_edit, 1)
        incoming_button = QPushButton("选择…", self)
        incoming_button.clicked.connect(
            lambda: self._choose_directory(self.incoming_edit, "选择现场数据根目录")
        )
        incoming_row.addWidget(incoming_button)
        incoming_row.addWidget(QLabel("服务器根目录", self))
        self.server_edit = QLineEdit(self)
        self.server_edit.setPlaceholderText("留空则使用配置中的 server_root")
        incoming_row.addWidget(self.server_edit, 1)
        server_button = QPushButton("选择…", self)
        server_button.clicked.connect(
            lambda: self._choose_directory(self.server_edit, "选择服务器数据根目录")
        )
        incoming_row.addWidget(server_button)
        layout.addLayout(incoming_row)

        self.config_summary = QLabel("尚未读取配置", self)
        self.config_summary.setObjectName("subtitle")
        self.config_summary.setWordWrap(True)
        layout.addWidget(self.config_summary)

        self.stage_table = QTableWidget(len(STAGE_ORDER), 5, self)
        self.stage_table.setHorizontalHeaderLabels(
            ["执行", "阶段", "主要输入", "主要输出", "阶段报告"]
        )
        self.stage_table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.stage_table.setEditTriggers(
            QAbstractItemView.EditTrigger.NoEditTriggers
        )
        self.stage_table.verticalHeader().setVisible(False)
        self.stage_table.setAlternatingRowColors(True)
        header = self.stage_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        for row, stage in enumerate(STAGE_ORDER):
            check = QCheckBox(self.stage_table)
            check.setChecked(True)
            self.stage_checks[stage] = check
            self.stage_rows[stage] = row
            self.stage_table.setCellWidget(row, 0, check)
            self.stage_table.setItem(row, 1, QTableWidgetItem(STAGE_LABELS[stage]))
            input_text, output_text = STAGE_IO_TEXT[stage]
            self.stage_table.setItem(row, 2, QTableWidgetItem(input_text))
            self.stage_table.setItem(row, 3, QTableWidgetItem(output_text))
            self.stage_table.setItem(row, 4, QTableWidgetItem("运行后生成"))
        self.stage_table.setMinimumHeight(230)
        layout.addWidget(self.stage_table)

        option_row = QHBoxLayout()
        self.sdk_probe_check = QCheckBox("入库质检时执行 Orbbec SDK RGB-D 试读", self)
        self.sdk_probe_check.setChecked(True)
        option_row.addWidget(self.sdk_probe_check)
        option_row.addStretch(1)
        select_all = QPushButton("全选阶段", self)
        select_all.clicked.connect(lambda: self._set_all_checks(True))
        option_row.addWidget(select_all)
        clear_all = QPushButton("清空选择", self)
        clear_all.clicked.connect(lambda: self._set_all_checks(False))
        option_row.addWidget(clear_all)
        layout.addLayout(option_row)

        action_row = QHBoxLayout()
        self.status_label = QLabel("就绪", self)
        action_row.addWidget(self.status_label, 1)
        self.open_reports_button = QPushButton("打开报告目录", self)
        self.open_reports_button.setEnabled(False)
        self.open_reports_button.clicked.connect(self._open_reports)
        action_row.addWidget(self.open_reports_button)
        self.open_html_button = QPushButton("打开综合报告", self)
        self.open_html_button.setEnabled(False)
        self.open_html_button.clicked.connect(self._open_html_report)
        action_row.addWidget(self.open_html_button)
        self.run_selected_button = QPushButton("运行选中阶段", self)
        self.run_selected_button.clicked.connect(self._run_selected)
        action_row.addWidget(self.run_selected_button)
        self.run_all_button = QPushButton("运行完整流程", self)
        self.run_all_button.setObjectName("primaryButton")
        self.run_all_button.clicked.connect(self._run_all)
        action_row.addWidget(self.run_all_button)
        layout.addLayout(action_row)

        self.progress_bar = QProgressBar(self)
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        layout.addWidget(self.progress_bar)

        self.log = QPlainTextEdit(self)
        self.log.setReadOnly(True)
        self.log.setPlaceholderText("阶段执行日志")
        self.log.setMinimumHeight(190)
        layout.addWidget(self.log, 1)

    def _choose_config(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "选择全流程配置",
            str(Path("configs").resolve()),
            "JSON 配置 (*.json);;所有文件 (*)",
        )
        if path:
            self.config_edit.setText(path)
            self._load_config()

    def _choose_directory(self, target: QLineEdit, title: str) -> None:
        path = QFileDialog.getExistingDirectory(self, title, target.text().strip())
        if path:
            target.setText(path)

    def _load_config(self) -> bool:
        text = self.config_edit.text().strip()
        if not text:
            QMessageBox.warning(self, "缺少配置", "请先选择全流程 JSON 配置。")
            return False
        try:
            config = WorkflowConfig.from_file(Path(text))
        except Exception as exc:
            QMessageBox.critical(self, "配置读取失败", str(exc))
            return False
        self.config = config
        self.incoming_edit.setText(str(config.incoming_root))
        self.server_edit.setText(str(config.server_root))
        routes = [
            f"{route.batch.metadata.store_name}/{route.batch.metadata.location_code}/"
            f"{route.batch.metadata.collection_date}"
            for route in config.routes
        ]
        self.config_summary.setText(
            f"已加载 {len(routes)} 条路线：" + "；".join(routes)
        )
        self.report_root = config.server_root / "reports"
        self.open_html_button.setEnabled((self.report_root / "report.html").is_file())
        return True

    def _runtime_config(self) -> WorkflowConfig | None:
        if self.config is None and not self._load_config():
            return None
        assert self.config is not None
        incoming_text = self.incoming_edit.text().strip()
        server_text = self.server_edit.text().strip()
        try:
            return WorkflowConfig(
                incoming_root=(
                    Path(incoming_text).expanduser().resolve()
                    if incoming_text
                    else self.config.incoming_root
                ),
                server_root=(
                    Path(server_text).expanduser().resolve()
                    if server_text
                    else self.config.server_root
                ),
                routes=self.config.routes,
                quality=self.config.quality,
                schema=self.config.schema,
            )
        except Exception as exc:
            QMessageBox.critical(self, "路径配置失败", str(exc))
            return None

    def _set_all_checks(self, checked: bool) -> None:
        for check in self.stage_checks.values():
            check.setChecked(checked)

    def _run_selected(self) -> None:
        stages = tuple(
            stage for stage in STAGE_ORDER if self.stage_checks[stage].isChecked()
        )
        self._start(stages)

    def _run_all(self) -> None:
        self._set_all_checks(True)
        self._start(STAGE_ORDER)

    def _start(self, stages: tuple[str, ...]) -> None:
        if self.worker is not None and self.worker.isRunning():
            return
        if not stages:
            QMessageBox.warning(self, "未选择阶段", "请至少选择一个阶段。")
            return
        config = self._runtime_config()
        if config is None:
            return

        self.report_root = config.server_root / "reports"
        self.log.clear()
        self.log.appendPlainText(
            "执行阶段：" + " -> ".join(STAGE_LABELS[stage] for stage in stages)
        )
        for stage in STAGE_ORDER:
            row = self.stage_rows[stage]
            self.stage_table.item(row, 4).setText(
                "等待运行" if stage in stages else "未选择"
            )
        self.status_label.setText("运行中")
        self.progress_bar.setRange(0, 0)
        self.run_selected_button.setEnabled(False)
        self.run_all_button.setEnabled(False)
        self.open_reports_button.setEnabled(False)
        self.open_html_button.setEnabled(False)

        self.worker = WorkflowWorker(
            config,
            stages,
            skip_sdk_probe=not self.sdk_probe_check.isChecked(),
            parent=self,
        )
        self.worker.message.connect(self.log.appendPlainText)
        self.worker.completed.connect(self._finished)
        self.worker.failed.connect(self._failed)
        self.worker.finished.connect(self._worker_stopped)
        self.worker.start()

    def _finished(self, result: object) -> None:
        payload = result if isinstance(result, dict) else {}
        status = str(payload.get("status") or "completed")
        self.status_label.setText("完成" if status == "completed" else "完成（有问题）")
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(100)
        index = payload.get("stage_index") or {}
        for report in index.get("stage_reports") or []:
            stage = str(report.get("stage") or "")
            if stage not in self.stage_rows:
                continue
            row = self.stage_rows[stage]
            text = str(report.get("status") or "")
            if report.get("errors"):
                text += "：" + "；".join(str(value) for value in report["errors"][:2])
            report_path = str(report.get("report_path") or "")
            display = text + ("\n" + report_path if report_path else "")
            self.stage_table.item(row, 4).setText(display)
        if self.report_root is not None:
            self.open_reports_button.setEnabled(self.report_root.exists())
            self.open_html_button.setEnabled(
                (self.report_root / "report.html").is_file()
            )
        self.log.appendPlainText(f"工作流结束：{status}")

    def _failed(self, message: str) -> None:
        self.status_label.setText("失败")
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.log.appendPlainText("错误：" + message)
        QMessageBox.critical(self, "全流程运行失败", message)

    def _worker_stopped(self) -> None:
        self.run_selected_button.setEnabled(True)
        self.run_all_button.setEnabled(True)
        self.worker = None

    def is_running(self) -> bool:
        return self.worker is not None and self.worker.isRunning()

    def _open_reports(self) -> None:
        if self.report_root is None or not self.report_root.exists():
            QMessageBox.warning(self, "报告不存在", "尚未生成报告目录。")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.report_root.resolve())))

    def _open_html_report(self) -> None:
        report = self.report_root / "report.html" if self.report_root else None
        if report is None or not report.is_file():
            QMessageBox.warning(self, "报告不存在", "尚未生成综合 HTML 报告。")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(report.resolve())))

