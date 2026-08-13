from __future__ import annotations

from pathlib import Path

from PyQt6.QtGui import QCloseEvent
from PyQt6.QtWidgets import (
    QApplication, QFrame, QHBoxLayout, QLabel, QListWidget, QMainWindow,
    QMessageBox, QPushButton, QStackedWidget, QVBoxLayout, QWidget,
)

from program.gui.data_viewer import DataViewerPage
from program.gui.extract_page import ExtractPage
from program.gui.overview_page import OverviewPage
from program.gui.pipeline_page import PipelinePage
from program.gui.report_page import ReportPage
from program.gui.upload_page import UploadPage
from program.gui.workflow_page import WorkflowPage


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("机器人 RGB-D + IMU 数据工作台")
        self.resize(1480, 900)
        self.runtime_client = None
        self._build_ui()
        self._apply_style()
        self._init_runtime()

    def _init_runtime(self) -> None:
        """连接统一启动器；失败则降级为本地模式（旧上传 worker 照常可用）。

        信号与旧 worker 双路并存：runtime_client 的事件信号也接到 UploadPage
        的现有槽；Step 7 切换命令路径后再断开旧 worker 的信号。
        """
        try:
            from program.runtime.gui_runtime import RuntimeClient

            client = RuntimeClient(self)
            if client.connect_to_launcher():
                self.upload_page.runtime_client = client
                client.task_updated.connect(self.upload_page._task_updated)
                client.queue_done.connect(self.upload_page._queue_done)
                client.scheduler_finished.connect(self.upload_page._worker_finished)
                client.snapshot_ready.connect(self.upload_page._on_snapshot)
                client.module_status.connect(self._on_module_status)
                client.connected_changed.connect(self._on_runtime_conn)
                self.runtime_client = client
                self.runtime_status_label.setText("运行时：已连接启动器")
        except Exception:
            self.runtime_client = None

    def _on_module_status(self, data: dict) -> None:
        modules = data.get("modules", []) if isinstance(data, dict) else []
        parts = [f"{m.get('name', '?')}:{m.get('status', '?')}" for m in modules]
        if parts:
            self.runtime_status_label.setText("运行时：" + " · ".join(parts))

    def _on_runtime_conn(self, connected: bool) -> None:
        self.runtime_status_label.setText(
            "运行时：已连接启动器" if connected else "运行时：连接断开，重连中…"
        )

    def _restart_upload(self) -> None:
        if self.runtime_client is None or not self.runtime_client.is_connected:
            QMessageBox.information(self, "运行时未连接", "启动器未连接，无法重启上传守护。")
            return
        answer = QMessageBox.question(
            self,
            "重启上传守护",
            "将安全停止并重启上传守护进程，在途上传会被中断（可从台账恢复）。继续？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.runtime_client.send_command("restart_module", {"module": "upload"})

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

        self.runtime_status_label = QLabel("运行时：未连接", sidebar)
        self.runtime_status_label.setObjectName("moduleMeta")
        self.runtime_status_label.setWordWrap(True)
        sidebar_layout.addWidget(self.runtime_status_label)

        self.restart_upload_button = QPushButton("重启上传守护", sidebar)
        self.restart_upload_button.clicked.connect(self._restart_upload)
        sidebar_layout.addWidget(self.restart_upload_button)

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
            ("pipeline", "05  服务器回流解析", self._build_pipeline_page()),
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

    def _build_extract_page(self) -> ExtractPage:
        self.extract_page = ExtractPage(parent=self)
        return self.extract_page

    def _build_pipeline_page(self) -> PipelinePage:
        self.pipeline_page = PipelinePage(parent=self)
        return self.pipeline_page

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

    def closeEvent(self, event: QCloseEvent) -> None:
        # daemon 路径下上传独立于 GUI，关窗不影响在途上传；仅降级（本地 worker）时拦截。
        upload_detached = (
            self.runtime_client is not None and self.runtime_client.is_connected
        )
        if not upload_detached and self.upload_page.is_running():
            answer = QMessageBox.question(
                self,
                "安全退出上传调度",
                "上传调度器仍在运行。是否安全停止并退出？\n"
                "未完成任务会标记为“中断”，下次可从历史台账恢复。",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            if not self.upload_page.safe_stop_and_wait():
                QMessageBox.warning(self, "停止超时", "上传进程尚未安全结束，请稍后重试。")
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
        if self.extract_page.is_running():
            QMessageBox.information(
                self,
                "任务运行中",
                "请先停止任务队列，并等待当前写入安全结束。",
            )
            event.ignore()
            return
        if self.pipeline_page.is_running():
            answer = QMessageBox.question(
                self,
                "回流解析运行中",
                "服务器回流解析仍在运行（由本窗口启动）。退出窗口会将其停止；"
                "流水线支持断点续跑，下次启动自动继续。\n\n停止并退出？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            self.pipeline_page.stop_pipeline()
        if self.runtime_client is not None:
            self.runtime_client.stop()
        event.accept()


def run_gui() -> int:
    import sys

    app = QApplication(sys.argv)
    app.setApplicationName("Robot RGB-D Batch Processor")
    window = MainWindow()
    window.show()
    return app.exec()
