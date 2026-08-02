"""移动盘扫描、筛选与录制目录选择对话框。"""
from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from program.upload import (
    DirectoryFilter,
    DiskInfo,
    DiskTag,
    RecordingInfo,
    STATIONS,
    UploadPrefs,
    disk_uuid,
    format_size,
    recognize_device_station,
)
from program.gui.upload.workers import CrossDiskScanWorker, RecordingScanWorker


class CrossDiskDialog(QDialog):
    """复刻 TUI 的 a：一次扫描多个盘并累计勾选录制目录。"""

    def __init__(
        self,
        disks: list[DiskInfo],
        completed: set[str],
        minimum_bytes: int,
        directory_filter: DirectoryFilter,
        parent=None,
        *,
        queued: set[str] | None = None,
        default_station_id: str = "1",
        known_stations: dict[str, str] | None = None,
        device_station_map: dict[str, str] | None = None,
    ) -> None:
        super().__init__(parent)
        self.disks = disks
        self.completed = completed
        self.queued = set(queued or ())
        self.minimum_bytes = minimum_bytes
        self.directory_filter = directory_filter
        self.default_station_id = default_station_id
        self.known_stations = known_stations or {}
        self.device_station_map = device_station_map or {}
        self.selected_stations: dict[str, str] = {}
        self.rows: list[tuple[DiskInfo, RecordingInfo]] = []
        self.selected: list[RecordingInfo] = []
        self.worker: CrossDiskScanWorker | None = None
        self.setWindowTitle("跨盘批量添加上传任务")
        self.resize(1050, 650)
        layout = QVBoxLayout(self)
        free = " · ".join(
            f"{disk.label}: 可用 {format_size(disk.free_bytes)}" for disk in disks
        )
        self.status = QLabel(f"正在扫描 {len(disks)} 个U盘…\n{free}", self)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.table = QTableWidget(0, 10, self)
        self.table.setHorizontalHeaderLabels(
            ["选", "U盘", "录制目录", "日期", "Bag", "大小", "状态", "设备识别", "摊位", "过滤原因"]
        )
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        for column in (0, 1, 3, 4, 5, 6):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        for column in (2, 7, 8, 9):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.table, 1)
        buttons = QHBoxLayout()
        select_all = QPushButton("全选未上传", self)
        select_all.clicked.connect(self._select_all)
        buttons.addWidget(select_all)
        clear = QPushButton("清空选择", self)
        clear.clicked.connect(self._clear)
        buttons.addWidget(clear)
        buttons.addStretch(1)
        box = QDialogButtonBox(self)
        self.add_button = box.addButton("加入队列", QDialogButtonBox.ButtonRole.AcceptRole)
        self.add_button.setEnabled(False)
        box.addButton(QDialogButtonBox.StandardButton.Cancel)
        box.accepted.connect(self._accept)
        box.rejected.connect(self.reject)
        buttons.addWidget(box)
        layout.addLayout(buttons)
        self.worker = CrossDiskScanWorker(disks, minimum_bytes, self)
        self.worker.succeeded.connect(self._loaded)
        self.worker.failed.connect(self._failed)
        self.worker.start()

    def _loaded(self, payload: object) -> None:
        self.rows = payload if isinstance(payload, list) else []
        self.table.setRowCount(len(self.rows))
        counts = {"pending": 0, "queued": 0, "done": 0, "filtered": 0}
        for row_number, (disk, info) in enumerate(self.rows):
            path_key = str(info.path.resolve())
            done = info.legacy_uploaded or path_key in self.completed
            matched, reason = self.directory_filter.matches(info)
            if done:
                status, checked, enabled = "已上传", False, False
                counts["done"] += 1
            elif path_key in self.queued:
                status, checked, enabled = "已加入队列", False, False
                counts["queued"] += 1
            elif matched:
                status, checked, enabled = "待上传", True, True
                counts["pending"] += 1
            else:
                status, checked, enabled = "被过滤", False, True
                counts["filtered"] += 1
            item = QTableWidgetItem()
            flags = Qt.ItemFlag.ItemIsUserCheckable
            if enabled:
                flags |= Qt.ItemFlag.ItemIsEnabled
            item.setFlags(flags)
            item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
            self.table.setItem(row_number, 0, item)
            values = (disk.label, info.path.name, info.shoot_date, info.bag_count,
                      format_size(info.total_bytes), status)
            for column, value in enumerate(values, start=1):
                cell = QTableWidgetItem(str(value))
                if column == 2:
                    cell.setToolTip(str(info.path))
                self.table.setItem(row_number, column, cell)
            recognition = recognize_device_station(info, self.device_station_map)
            device_cell = QTableWidgetItem(recognition.description)
            device_cell.setToolTip(recognition.description)
            self.table.setItem(row_number, 7, device_cell)
            station_combo = QComboBox(self.table)
            for station in STATIONS:
                station_combo.addItem(station.name, station.station_id)
            station_id = (
                recognition.station_id
                or self.known_stations.get(path_key)
                or self.known_stations.get(info.path.name)
                or self.default_station_id
            )
            station_index = station_combo.findData(str(station_id))
            station_combo.setCurrentIndex(max(0, station_index))
            station_combo.setEnabled(enabled)
            self.table.setCellWidget(row_number, 8, station_combo)
            self.table.setItem(
                row_number, 9,
                QTableWidgetItem(reason if status == "被过滤" else ""),
            )
        self.status.setText(
            f"发现 {len(self.rows)} 个录制目录：待上传 {counts['pending']} · "
            f"已加入队列 {counts['queued']} · 已上传 {counts['done']} · "
            f"被过滤 {counts['filtered']}"
        )
        self.add_button.setEnabled(True)

    def _failed(self, message: str) -> None:
        self.status.setText(f"扫描失败：{message}")

    def _select_all(self) -> None:
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            status = self.table.item(row, 6)
            if item and status and status.text() == "待上传":
                item.setCheckState(Qt.CheckState.Checked)

    def _clear(self) -> None:
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            if item and item.flags() & Qt.ItemFlag.ItemIsEnabled:
                item.setCheckState(Qt.CheckState.Unchecked)

    def _accept(self) -> None:
        self.selected = [
            info
            for row, (_disk, info) in enumerate(self.rows)
            if self.table.item(row, 0) is not None
            and self.table.item(row, 0).checkState() == Qt.CheckState.Checked
        ]
        if not self.selected:
            QMessageBox.information(self, "未选择目录", "请至少选择一个待上传目录。")
            return
        self.selected_stations = {}
        for row, (_disk, info) in enumerate(self.rows):
            if info not in self.selected:
                continue
            combo = self.table.cellWidget(row, 8)
            if isinstance(combo, QComboBox):
                self.selected_stations[str(info.path.resolve())] = str(combo.currentData())
        self.accept()

    def closeEvent(self, event) -> None:
        if self.worker is not None and self.worker.isRunning():
            self.worker.wait()
        super().closeEvent(event)


class DiskDetailDialog(QDialog):
    """U 盘详情：标签 + 筛选规则 + 录制目录预览，勾选后加入上传队列。"""

    def __init__(
        self,
        disk: DiskInfo,
        prefs: UploadPrefs,
        completed: set[str],
        minimum_bytes: int,
        parent=None,
        *,
        queued: set[str] | None = None,
        default_station_id: str = "1",
        known_stations: dict[str, str] | None = None,
        device_station_map: dict[str, str] | None = None,
    ) -> None:
        super().__init__(parent)
        self._disk = disk
        self._prefs = prefs
        self._completed = completed
        self._queued = set(queued or ())
        self._minimum_bytes = minimum_bytes
        self._default_station_id = default_station_id
        self._known_stations = known_stations or {}
        self._device_station_map = device_station_map or {}
        self._selected_stations: dict[str, str] = {}
        self._uuid = disk_uuid(disk.path)
        self._recordings: list[RecordingInfo] = []
        self._selected: list[RecordingInfo] = []
        self._worker: RecordingScanWorker | None = None
        self.setWindowTitle(f"U 盘详情：{disk.label}")
        self.setMinimumWidth(840)
        self._build_ui()
        tag = prefs.tag_for(self._uuid)
        filt = prefs.default_filter()
        self.alias_edit.setText(tag.label)
        self.note_edit.setPlainText(tag.note)
        self.min_bag_spin.setValue(filt.min_bag_count)
        self.min_size_spin.setValue(filt.min_bytes / 1024**3)
        self.name_edit.setText(filt.name_keyword)
        self._start_scan()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 14, 18, 14)
        layout.setSpacing(8)

        self.scan_label = QLabel("正在扫描…", self)
        self.scan_label.setObjectName("subtitle")
        self.scan_label.setWordWrap(True)
        layout.addWidget(self.scan_label)

        tag_group = QGroupBox("U 盘标签（按 UUID 记忆，盘格式化后自动重置）", self)
        tag_form = QFormLayout(tag_group)
        self.alias_edit = QLineEdit(self)
        self.alias_edit.setPlaceholderText("批次别名，例如：7-27 小王批次")
        tag_form.addRow("别名", self.alias_edit)
        self.note_edit = QPlainTextEdit(self)
        self.note_edit.setPlaceholderText("可选：批次 / 采集员 / 现场备注，会写入任务备注")
        self.note_edit.setMaximumHeight(60)
        tag_form.addRow("备注", self.note_edit)
        layout.addWidget(tag_group)

        filter_group = QGroupBox("筛选规则（按目录整体筛选）", self)
        filter_layout = QVBoxLayout(filter_group)
        rule_row = QHBoxLayout()
        rule_row.addWidget(QLabel("最小 Bag 数", filter_group))
        self.min_bag_spin = QSpinBox(filter_group)
        self.min_bag_spin.setRange(0, 100000)
        self.min_bag_spin.setSpecialValueText("不限")
        rule_row.addWidget(self.min_bag_spin)
        rule_row.addWidget(QLabel("最小大小", filter_group))
        self.min_size_spin = QDoubleSpinBox(filter_group)
        self.min_size_spin.setRange(0, 100000)
        self.min_size_spin.setDecimals(2)
        self.min_size_spin.setSuffix(" GiB")
        rule_row.addWidget(self.min_size_spin)
        rule_row.addWidget(QLabel("名称关键字", filter_group))
        self.name_edit = QLineEdit(filter_group)
        self.name_edit.setPlaceholderText("目录名包含（忽略大小写），留空不限")
        rule_row.addWidget(self.name_edit, 1)
        self.refresh_button = QPushButton("刷新预览", filter_group)
        self.refresh_button.clicked.connect(self._apply_filter)
        rule_row.addWidget(self.refresh_button)
        filter_layout.addLayout(rule_row)
        self.save_default_check = QCheckBox("把以上规则存为默认（下次打开自动套用）", filter_group)
        filter_layout.addWidget(self.save_default_check)
        layout.addWidget(filter_group)

        self.table = QTableWidget(0, 9, self)
        self.table.setHorizontalHeaderLabels(
            ["选", "录制目录", "日期", "Bag", "大小", "状态", "设备识别", "摊位", "过滤原因"]
        )
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        for column in (2, 3, 4, 5):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        for column in (1, 6, 7, 8):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.table, 1)

        button_row = QHBoxLayout()
        self.select_all_button = QPushButton("全选待上传", self)
        self.select_all_button.clicked.connect(self._select_all_pending)
        button_row.addWidget(self.select_all_button)
        button_row.addStretch(1)
        button_box = QDialogButtonBox(self)
        self.add_button = button_box.addButton(
            "加入队列", QDialogButtonBox.ButtonRole.AcceptRole
        )
        button_box.addButton(QDialogButtonBox.StandardButton.Cancel)
        button_box.accepted.connect(self._on_accept)
        button_box.rejected.connect(self.reject)
        button_row.addWidget(button_box)
        layout.addLayout(button_row)

    def _start_scan(self) -> None:
        for widget in (self.refresh_button, self.select_all_button, self.add_button):
            widget.setEnabled(False)
        self.scan_label.setText(f"正在扫描：{self._disk.path}")
        self._worker = RecordingScanWorker(self._disk.path, self._minimum_bytes, self)
        self._worker.succeeded.connect(self._on_scan_succeeded)
        self._worker.failed.connect(self._on_scan_failed)
        self._worker.finished.connect(self._on_scan_finished)
        self._worker.start()

    def _on_scan_succeeded(self, payload: object) -> None:
        recordings = payload if isinstance(payload, list) else []
        self._recordings = [info for info in recordings if isinstance(info, RecordingInfo)]
        self._apply_filter()

    def _on_scan_failed(self, message: str) -> None:
        self._recordings = []
        self.table.setRowCount(0)
        self.scan_label.setText(f"扫描失败：{message}")

    def _on_scan_finished(self) -> None:
        worker = self._worker
        self._worker = None
        if worker is not None:
            worker.deleteLater()

    def closeEvent(self, event) -> None:
        if self._worker is not None and self._worker.isRunning():
            self._worker.wait()
        super().closeEvent(event)

    def _current_filter(self) -> DirectoryFilter:
        return DirectoryFilter(
            min_bag_count=self.min_bag_spin.value(),
            min_bytes=int(self.min_size_spin.value() * 1024**3),
            name_keyword=self.name_edit.text().strip(),
        )

    def _apply_filter(self) -> None:
        filt = self._current_filter()
        self.table.setRowCount(len(self._recordings))
        counts = {"pending": 0, "queued": 0, "done": 0, "filtered": 0}
        checkable = Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled
        for row, info in enumerate(self._recordings):
            path_key = str(info.path.resolve())
            done = path_key in self._completed
            matched, reason = filt.matches(info)
            if done:
                status, state, flags = "已上传", Qt.CheckState.Unchecked, Qt.ItemFlag.NoItemFlags
                counts["done"] += 1
            elif path_key in self._queued:
                status, state, flags = "已加入队列", Qt.CheckState.Unchecked, Qt.ItemFlag.NoItemFlags
                counts["queued"] += 1
            elif matched:
                status, state, flags = "待上传", Qt.CheckState.Checked, checkable
                counts["pending"] += 1
            else:
                status, state, flags = "被过滤", Qt.CheckState.Unchecked, checkable
                counts["filtered"] += 1

            check_item = QTableWidgetItem()
            check_item.setFlags(flags)
            check_item.setCheckState(state)
            self.table.setItem(row, 0, check_item)

            name_item = QTableWidgetItem(info.path.name)
            name_item.setToolTip(str(info.path))
            self.table.setItem(row, 1, name_item)
            self.table.setItem(row, 2, QTableWidgetItem(info.shoot_date))
            self.table.setItem(row, 3, QTableWidgetItem(str(info.bag_count)))
            self.table.setItem(row, 4, QTableWidgetItem(format_size(info.total_bytes)))
            self.table.setItem(row, 5, QTableWidgetItem(status))
            recognition = recognize_device_station(info, self._device_station_map)
            device_item = QTableWidgetItem(recognition.description)
            device_item.setToolTip(recognition.description)
            self.table.setItem(row, 6, device_item)
            station_combo = QComboBox(self.table)
            for station in STATIONS:
                station_combo.addItem(station.name, station.station_id)
            station_id = (
                recognition.station_id
                or self._known_stations.get(path_key)
                or self._known_stations.get(info.path.name)
                or self._default_station_id
            )
            station_combo.setCurrentIndex(max(0, station_combo.findData(str(station_id))))
            station_combo.setEnabled(status not in {"已上传", "已加入队列"})
            self.table.setCellWidget(row, 7, station_combo)
            self.table.setItem(
                row, 8, QTableWidgetItem(reason if status == "被过滤" else "")
            )
        for widget in (self.refresh_button, self.select_all_button, self.add_button):
            widget.setEnabled(True)
        self.scan_label.setText(
            f"发现 {len(self._recordings)} 个录制目录：待上传 {counts['pending']}"
            f" · 已加入队列 {counts['queued']} · 已上传 {counts['done']}"
            f" · 被过滤 {counts['filtered']}"
        )

    def _select_all_pending(self) -> None:
        filt = self._current_filter()
        for row, info in enumerate(self._recordings):
            item = self.table.item(row, 0)
            if item is None or not (item.flags() & Qt.ItemFlag.ItemIsUserCheckable):
                continue
            matched, _ = filt.matches(info)
            item.setCheckState(Qt.CheckState.Checked if matched else Qt.CheckState.Unchecked)

    def _collect_selected(self) -> list[RecordingInfo]:
        selected: list[RecordingInfo] = []
        for row, info in enumerate(self._recordings):
            item = self.table.item(row, 0)
            if item is not None and item.checkState() == Qt.CheckState.Checked:
                selected.append(info)
        return selected

    def _on_accept(self) -> None:
        self._selected = self._collect_selected()
        self._selected_stations = {}
        for row, info in enumerate(self._recordings):
            if info not in self._selected:
                continue
            combo = self.table.cellWidget(row, 7)
            if isinstance(combo, QComboBox):
                self._selected_stations[str(info.path.resolve())] = str(combo.currentData())
        tag = self.tag()
        if self._uuid:
            self._prefs.set_tag(self._uuid, tag)
        if self.save_default_check.isChecked():
            self._prefs.set_default_filter(self._current_filter())
        if not self._selected:
            QMessageBox.information(
                self, "未勾选目录", "未勾选任何目录，已保存标签，但不加入队列。"
            )
        self.accept()

    def selected_recordings(self) -> list[RecordingInfo]:
        return list(self._selected)

    def selected_stations(self) -> dict[str, str]:
        return dict(self._selected_stations)

    def tag(self) -> DiskTag:
        return DiskTag(
            label=self.alias_edit.text().strip(),
            note=self.note_edit.toPlainText().strip(),
        )


