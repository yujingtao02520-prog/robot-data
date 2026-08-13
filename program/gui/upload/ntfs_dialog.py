"""未挂载 USB NTFS 盘的一键检查、修复和挂载对话框。"""
from __future__ import annotations

from pathlib import Path
import subprocess

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from program.upload import (
    NtfsVolume,
    discover_ntfs_volumes,
    format_size,
    passwordless_ntfs_repair_helper,
)
from program.gui.upload.repair_worker import NtfsRepairWorker


class NtfsRepairDialog(QDialog):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.volumes: list[NtfsVolume] = []
        self.worker: NtfsRepairWorker | None = None
        self.successful_mounts: list[str] = []
        self.setWindowTitle("USB NTFS 自动修复")
        self.resize(900, 560)
        self._build_ui()
        self._refresh()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        note = QLabel(
            "只列出 NTFS 分区；仅未挂载、可写、有 UUID 的 USB 外接盘允许修复。"
            "程序会先只读检查，再清除脏标记并自动挂载。内部磁盘和已挂载磁盘不会被修改。",
            self,
        )
        note.setWordWrap(True)
        note.setObjectName("subtitle")
        layout.addWidget(note)

        self.status = QLabel("正在读取磁盘列表…", self)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

        self.table = QTableWidget(0, 7, self)
        self.table.setHorizontalHeaderLabels(
            ["选", "设备", "型号", "序列号", "容量", "UUID", "状态"]
        )
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        for column in (0, 1, 4):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        for column in (2, 3, 5, 6):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.table, 1)

        self.log = QPlainTextEdit(self)
        self.log.setReadOnly(True)
        self.log.setMaximumHeight(150)
        self.log.setPlaceholderText("检查和修复日志")
        layout.addWidget(self.log)

        row = QHBoxLayout()
        self.refresh_button = QPushButton("重新检测", self)
        self.refresh_button.clicked.connect(self._refresh)
        row.addWidget(self.refresh_button)
        self.select_button = QPushButton("全选可修复盘", self)
        self.select_button.clicked.connect(self._select_repairable)
        row.addWidget(self.select_button)
        self.passwordless_button = QPushButton("", self)
        self.passwordless_button.clicked.connect(self._install_passwordless_helper)
        row.addWidget(self.passwordless_button)
        row.addStretch(1)
        self.repair_button = QPushButton("自动检查、修复并挂载", self)
        self.repair_button.setObjectName("primaryButton")
        self.repair_button.clicked.connect(self._start_repair)
        row.addWidget(self.repair_button)
        self.button_box = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, self)
        self.button_box.rejected.connect(self.reject)
        row.addWidget(self.button_box)
        layout.addLayout(row)
        self._update_passwordless_state()

    def _update_passwordless_state(self) -> None:
        enabled = passwordless_ntfs_repair_helper() is not None
        self.passwordless_button.setText(
            "免密修复已启用" if enabled else "启用免密修复（仅授权一次）"
        )
        self.passwordless_button.setEnabled(not enabled)

    def _install_passwordless_helper(self) -> None:
        installer = (
            Path(__file__).resolve().parents[3]
            / "tools"
            / "install_ntfs_repair_helper.sh"
        )
        if not installer.is_file():
            QMessageBox.warning(self, "缺少安装组件", f"未找到：{installer}")
            return
        answer = QMessageBox.question(
            self,
            "启用免密 NTFS 修复",
            "安装过程只需输入这一次管理员密码。之后程序仅能免密修复"
            "未挂载、可写、具有唯一 UUID 的 USB NTFS 分区；内部磁盘仍会被拒绝。\n\n"
            "现在安装吗？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            completed = subprocess.run(
                [str(installer)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                timeout=120,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            QMessageBox.warning(self, "安装失败", str(exc))
            return
        if completed.returncode != 0 or passwordless_ntfs_repair_helper() is None:
            detail = "\n".join((completed.stdout or "").splitlines()[-6:])
            QMessageBox.warning(
                self,
                "安装失败",
                detail or f"安装程序退出码：{completed.returncode}",
            )
            return
        self._update_passwordless_state()
        QMessageBox.information(
            self,
            "安装完成",
            "受限免密修复组件已启用；以后修复 USB NTFS 盘无需再输入密码。",
        )

    def _refresh(self) -> None:
        if self.worker is not None and self.worker.isRunning():
            return
        try:
            self.volumes = discover_ntfs_volumes()
        except Exception as exc:
            self.volumes = []
            self.table.setRowCount(0)
            self.status.setText(f"读取磁盘失败：{exc}")
            self.repair_button.setEnabled(False)
            return

        self.table.setRowCount(len(self.volumes))
        candidates = 0
        for row, volume in enumerate(self.volumes):
            selector = QTableWidgetItem()
            if volume.repairable:
                selector.setFlags(
                    Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable
                )
                selector.setCheckState(Qt.CheckState.Checked)
                candidates += 1
            else:
                selector.setFlags(Qt.ItemFlag.NoItemFlags)
                selector.setCheckState(Qt.CheckState.Unchecked)
            self.table.setItem(row, 0, selector)
            values = (
                str(volume.device),
                volume.model or "未知型号",
                volume.serial or "--",
                format_size(volume.size_bytes),
                volume.uuid or "--",
                volume.status_text,
            )
            for column, value in enumerate(values, start=1):
                item = QTableWidgetItem(str(value))
                if column in (2, 3, 5, 6):
                    item.setToolTip(str(value))
                self.table.setItem(row, column, item)

        self.status.setText(
            f"发现 {len(self.volumes)} 个 NTFS 分区，其中 {candidates} 个"
            "未挂载 USB 外接盘可执行安全检查。"
        )
        self.repair_button.setEnabled(candidates > 0)
        self.select_button.setEnabled(candidates > 0)

    def _select_repairable(self) -> None:
        for row, volume in enumerate(self.volumes):
            item = self.table.item(row, 0)
            if item is not None and volume.repairable:
                item.setCheckState(Qt.CheckState.Checked)

    def _selected_uuids(self) -> list[str]:
        return [
            volume.uuid
            for row, volume in enumerate(self.volumes)
            if volume.repairable
            and self.table.item(row, 0) is not None
            and self.table.item(row, 0).checkState() == Qt.CheckState.Checked
        ]

    def _start_repair(self) -> None:
        uuids = self._selected_uuids()
        if not uuids:
            QMessageBox.information(self, "未选择磁盘", "请选择至少一个可修复的USB盘。")
            return
        authorization_note = (
            "过程中请勿拔盘或断电。已启用受限免密修复。\n\n继续吗？"
            if passwordless_ntfs_repair_helper() is not None
            else "过程中请勿拔盘或断电。系统将弹出管理员密码窗口；"
            "也可先点击“启用免密修复”。\n\n继续吗？"
        )
        answer = QMessageBox.warning(
            self,
            "确认修复 NTFS",
            f"将依次检查并修复 {len(uuids)} 个未挂载USB NTFS分区。\n\n"
            "此操作会在只读检查通过后修改NTFS基础元数据并清除脏标记；"
            + authorization_note,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return

        self.successful_mounts = []
        self.log.clear()
        self._set_running(True)
        self.worker = NtfsRepairWorker(uuids, self)
        self.worker.message.connect(self.log.appendPlainText)
        self.worker.volume_finished.connect(self._volume_finished)
        self.worker.repair_done.connect(self._repair_done)
        self.worker.finished.connect(self._worker_finished)
        self.worker.start()

    def _set_running(self, running: bool) -> None:
        self.refresh_button.setEnabled(not running)
        self.select_button.setEnabled(not running)
        self.passwordless_button.setEnabled(
            not running and passwordless_ntfs_repair_helper() is None
        )
        self.repair_button.setEnabled(not running)
        close_button = self.button_box.button(QDialogButtonBox.StandardButton.Close)
        if close_button is not None:
            close_button.setEnabled(not running)
        self.status.setText(
            (
                "正在通过受限免密助手修复，期间不要拔盘。"
                if passwordless_ntfs_repair_helper() is not None
                else "正在修复；请在系统授权窗口输入本机管理员密码，期间不要拔盘。"
            )
            if running
            else self.status.text()
        )

    def _volume_finished(self, uuid: str, success: bool, detail: str) -> None:
        if success:
            self.successful_mounts.append(detail)
            self.log.appendPlainText(f"[{uuid}] 成功：{detail}")
        else:
            self.log.appendPlainText(f"[{uuid}] 失败：{detail}")

    def _repair_done(self, payload: object) -> None:
        results = payload if isinstance(payload, list) else []
        succeeded = sum(
            isinstance(item, dict) and bool(item.get("success")) for item in results
        )
        failed = len(results) - succeeded
        self.log.appendPlainText(f"处理完成：成功 {succeeded}，失败 {failed}。")
        if failed:
            QMessageBox.warning(
                self,
                "修复完成",
                f"成功 {succeeded} 个，失败 {failed} 个。请查看窗口日志；"
                "出现I/O错误的磁盘应检查供电、线缆和硬盘盒，必要时使用Windows chkdsk。",
            )
        else:
            QMessageBox.information(
                self, "修复成功", f"{succeeded} 个NTFS盘已修复并重新挂载。"
            )

    def _worker_finished(self) -> None:
        worker = self.worker
        self.worker = None
        if worker is not None:
            worker.deleteLater()
        self._set_running(False)
        self._refresh()

    def closeEvent(self, event) -> None:
        if self.worker is not None and self.worker.isRunning():
            event.ignore()
            QMessageBox.information(
                self, "修复仍在运行", "请等待当前磁盘检查和修复结束，期间不要拔盘。"
            )
            return
        super().closeEvent(event)
