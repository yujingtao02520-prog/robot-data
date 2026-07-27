"""批次配置对话框模块

提供批次元数据输入和命名规则选择界面。
"""
from __future__ import annotations

import json
from pathlib import Path

from PyQt6.QtCore import QDate, Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QFileDialog,
    QLineEdit,
    QHBoxLayout,
    QMessageBox,
    QPlainTextEdit,
    QSpinBox,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from program.batch_config import (
    STORE_WORKSTATION_PRESETS,
    UNSPECIFIED_WORKSTATION_NAME,
    BatchConfig,
    BatchMetadata,
    ExtractionOptions,
    NamingRule,
)
from program.naming_engine import NamingEngine


class BatchConfigDialog(QDialog):
    """批次配置对话框

    用于创建和编辑批次配置，包括元数据输入、命名规则选择和提取选项设置。
    """
    config_saved = pyqtSignal(BatchConfig)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.config = BatchConfig()
        self.naming_engine = NamingEngine()
        self._build_ui()
        self._load_naming_templates()

    def _build_ui(self) -> None:
        """构建 UI"""
        self.setWindowTitle("批次配置")
        self.setMinimumWidth(500)
        self.setMinimumHeight(400)

        layout = QVBoxLayout(self)

        # 使用标签页分组
        tabs = QTabWidget(self)
        layout.addWidget(tabs)

        # 元数据标签页
        metadata_tab = QWidget()
        self._build_metadata_tab(metadata_tab)
        tabs.addTab(metadata_tab, "元数据")

        # 命名规则标签页
        naming_tab = QWidget()
        self._build_naming_tab(naming_tab)
        tabs.addTab(naming_tab, "命名规则")

        # 提取选项标签页
        options_tab = QWidget()
        self._build_options_tab(options_tab)
        tabs.addTab(options_tab, "提取选项")

        # 按钮
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._on_ok)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _build_metadata_tab(self, tab: QWidget) -> None:
        """构建元数据标签页"""
        layout = QFormLayout(tab)

        # 必填字段
        self.store_name_combo = QComboBox()
        self.store_name_combo.addItem("请选择商铺…", "")
        for store_name, _ in STORE_WORKSTATION_PRESETS:
            self.store_name_combo.addItem(store_name, store_name)
        self.store_name_combo.currentIndexChanged.connect(self._on_store_changed)
        layout.addRow("商铺*:", self.store_name_combo)

        self.location_code_combo = QComboBox()
        self.location_code_combo.addItem("请先选择商铺…", "")
        self.location_code_combo.setEditable(True)
        self.location_code_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.location_code_combo.setEnabled(False)
        self.location_code_combo.setToolTip(
            "可选择预设工位、直接输入新工位，或选择未指定工位"
        )
        layout.addRow("工位（可选）:", self.location_code_combo)

        self.operator_edit = QLineEdit()
        self.operator_edit.setPlaceholderText("操作人姓名")
        layout.addRow("操作人:", self.operator_edit)

        self.operator_id_edit = QLineEdit()
        self.operator_id_edit.setPlaceholderText("操作人工号")
        layout.addRow("人工号:", self.operator_id_edit)

        # 日期选择
        self.collection_date_edit = QDateEdit()
        self.collection_date_edit.setCalendarPopup(True)
        self.collection_date_edit.setDisplayFormat("yyyy-MM-dd")
        self.collection_date_edit.setDate(QDate.currentDate())
        self.collection_date_edit.setToolTip("点击右侧按钮打开日历，选择本批数据的实际录制日期")
        layout.addRow("采集日期*:", self.collection_date_edit)

        self.device_id_edit = QLineEdit()
        self.device_id_edit.setPlaceholderText("硬盘编号、设备序列号或组 ID")
        layout.addRow("硬盘 / 设备组:", self.device_id_edit)

        # 备注
        self.notes_edit = QPlainTextEdit()
        self.notes_edit.setPlaceholderText("批次备注信息...")
        self.notes_edit.setMaximumHeight(80)
        layout.addRow("备注:", self.notes_edit)

    def _on_store_changed(self, _index: int = -1) -> None:
        """根据商铺选择刷新可用工位。"""
        store_name = self.store_name_combo.currentData() or ""
        previous_station = self._combo_value(self.location_code_combo)
        self.location_code_combo.clear()

        stations = next(
            (
                workstation_names
                for preset_store, workstation_names in STORE_WORKSTATION_PRESETS
                if preset_store == store_name
            ),
            (),
        )
        if not store_name:
            self.location_code_combo.addItem("请先选择商铺…", "")
            self.location_code_combo.setEnabled(False)
            return

        self.location_code_combo.addItem(UNSPECIFIED_WORKSTATION_NAME, "")
        for station_name in stations:
            self.location_code_combo.addItem(station_name, station_name)
        self.location_code_combo.setEnabled(True)
        previous_index = self.location_code_combo.findData(previous_station)
        self.location_code_combo.setCurrentIndex(max(0, previous_index))

    @staticmethod
    def _combo_value(combo: QComboBox) -> str:
        """读取预设项或用户在可编辑下拉框中输入的值。"""
        text = combo.currentText().strip()
        index = combo.currentIndex()
        if combo.isEditable() and (
            index < 0 or text != combo.itemText(index).strip()
        ):
            return text
        data = combo.currentData()
        if data is not None:
            return str(data).strip()
        return text

    @staticmethod
    def _select_or_add_combo_value(combo: QComboBox, value: str) -> None:
        """选择已有值；旧配置中的非预设值仍可继续加载。"""
        if not value:
            combo.setCurrentIndex(0)
            return
        index = combo.findData(value)
        if index < 0:
            if combo.isEditable():
                combo.setCurrentIndex(-1)
                combo.setEditText(value)
                return
            combo.addItem(f"{value}（已加载配置）", value)
            index = combo.count() - 1
        combo.setCurrentIndex(index)

    def _build_naming_tab(self, tab: QWidget) -> None:
        """构建命名规则标签页"""
        layout = QVBoxLayout(tab)

        # 规则类型选择
        form = QFormLayout()
        self.rule_type_combo = QComboBox()
        self.rule_type_combo.addItem("预定义模板", "template")
        self.rule_type_combo.addItem("自定义正则", "custom_regex")
        self.rule_type_combo.currentIndexChanged.connect(self._on_rule_type_changed)
        form.addRow("规则类型:", self.rule_type_combo)
        layout.addLayout(form)

        # 模板选择（预定义模板模式）
        self.template_combo = QComboBox()
        self.template_combo.currentIndexChanged.connect(self._on_template_changed)
        form.addRow("命名模板:", self.template_combo)

        # 自定义正则输入
        self.custom_pattern_edit = QLineEdit()
        self.custom_pattern_edit.setPlaceholderText(r"例如：(?P<store>\w+)_camera_(?P<cam>\d+)")
        form.addRow("正则表达式:", self.custom_pattern_edit)

        rule_actions = QHBoxLayout()
        self.import_rule_button = QPushButton("导入已保存规则…")
        self.import_rule_button.clicked.connect(self._import_naming_rule)
        rule_actions.addWidget(self.import_rule_button)
        self.export_rule_button = QPushButton("导出当前规则…")
        self.export_rule_button.clicked.connect(self._export_naming_rule)
        rule_actions.addWidget(self.export_rule_button)
        rule_actions.addStretch(1)
        layout.addLayout(rule_actions)

        # 模板说明区域
        layout.addSpacing(10)
        self.template_info_label = QPlainTextEdit()
        self.template_info_label.setReadOnly(True)
        self.template_info_label.setMaximumHeight(120)
        self.template_info_label.setPlaceholderText("选择模板后显示说明和示例")
        layout.addWidget(self.template_info_label)
        layout.addStretch()

    def _build_options_tab(self, tab: QWidget) -> None:
        """构建提取选项标签页"""
        layout = QFormLayout(tab)

        self.chunk_spin = QSpinBox()
        self.chunk_spin.setRange(10, 120)
        self.chunk_spin.setValue(30)
        self.chunk_spin.setSuffix(" 帧/块")
        layout.addRow("Aligned Depth 分块:", self.chunk_spin)

        self.compression_spin = QSpinBox()
        self.compression_spin.setRange(1, 9)
        self.compression_spin.setValue(1)
        layout.addRow("NPZ 压缩级别:", self.compression_spin)

        self.npz_worker_spin = QSpinBox()
        self.npz_worker_spin.setRange(1, 4)
        self.npz_worker_spin.setValue(2)
        self.npz_worker_spin.setSuffix(" 个线程")
        layout.addRow("NPZ 压缩并发:", self.npz_worker_spin)

        self.playback_rate_combo = QComboBox()
        for rate in (1.0, 2.0, 4.0):
            label = f"{rate:g}×"
            if rate > 1.0:
                label += "（实验，需验证完整性）"
            self.playback_rate_combo.addItem(label, rate)
        self.playback_rate_combo.setCurrentIndex(0)
        layout.addRow("Bag 回放倍率:", self.playback_rate_combo)

        self.bag_worker_spin = QSpinBox()
        self.bag_worker_spin.setRange(1, 4)
        self.bag_worker_spin.setValue(1)
        self.bag_worker_spin.setSuffix(" 个进程")
        layout.addRow("Bag 并发:", self.bag_worker_spin)

        self.delta_spin = QSpinBox()
        self.delta_spin.setRange(1, 1000)
        self.delta_spin.setValue(50)
        self.delta_spin.setSuffix(" ms")
        layout.addRow("最大匹配误差:", self.delta_spin)

        self.imu_check = QCheckBox("导出 ACCEL + GYRO 到 imu.csv")
        self.imu_check.setChecked(True)
        layout.addRow("相机 IMU:", self.imu_check)

        output_summary = QLineEdit(
            "D2C JPEG + aligned Depth NPZ + RGB 视频 + 可选 IMU CSV"
        )
        output_summary.setReadOnly(True)
        layout.addRow("固定输出:", output_summary)

    def _load_naming_templates(self) -> None:
        """加载命名模板"""
        self.template_combo.clear()

        # 从内置模板加载
        for template in self.naming_engine.list_templates():
            self.template_combo.addItem(template.name, template.id)

        # 尝试从配置文件加载
        templates_path = Path("configs/naming_templates.json")
        if templates_path.exists():
            try:
                self.naming_engine.load_templates_from_file(templates_path)
                self.template_combo.clear()
                for template in self.naming_engine.list_templates():
                    self.template_combo.addItem(template.name, template.id)
            except Exception:
                pass

    def _on_rule_type_changed(self, index: int) -> None:
        """规则类型改变事件"""
        rule_type = self.rule_type_combo.itemData(index)

        if rule_type == "template":
            self.template_combo.setEnabled(True)
            self.custom_pattern_edit.setEnabled(False)
        else:
            self.template_combo.setEnabled(False)
            self.custom_pattern_edit.setEnabled(True)

    def _on_template_changed(self, index: int) -> None:
        """模板选择改变事件"""
        template_id = self.template_combo.itemData(index)
        template = self.naming_engine.get_template(template_id)

        if template:
            info = f"名称：{template.name}\n"
            info += f"说明：{template.description}\n\n"
            info += f"示例：{template.example}\n\n"
            info += f"Bag 模式：{template.bag_pattern}\n"
            if template.directory_pattern:
                info += f"目录模式：{template.directory_pattern}"
            self.template_info_label.setPlainText(info)

    def _refresh_template_combo(self, selected_id: str | None = None) -> None:
        """刷新模板列表，并可选中指定模板。"""
        self.template_combo.clear()
        for template in self.naming_engine.list_templates():
            self.template_combo.addItem(template.name, template.id)
        if selected_id:
            for index in range(self.template_combo.count()):
                if self.template_combo.itemData(index) == selected_id:
                    self.template_combo.setCurrentIndex(index)
                    break

    def _current_naming_rule(self) -> NamingRule:
        if self.rule_type_combo.currentData() == "template":
            return NamingRule(type="template", template_id=self.template_combo.currentData())
        return NamingRule(
            type="custom_regex",
            custom_pattern=self.custom_pattern_edit.text().strip(),
        )

    def _apply_naming_rule(self, rule: NamingRule) -> None:
        if rule.type == "template":
            self.rule_type_combo.setCurrentIndex(0)
            self._refresh_template_combo(rule.template_id)
        else:
            self.rule_type_combo.setCurrentIndex(1)
            self.custom_pattern_edit.setText(rule.custom_pattern or "")

    def _import_naming_rule(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "导入命名规则或模板",
            "configs",
            "JSON 配置 (*.json);;所有文件 (*)",
        )
        if not path:
            return
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            if isinstance(data.get("templates"), list):
                self.naming_engine.load_templates_from_file(Path(path))
                imported = data["templates"]
                selected_id = imported[0].get("id") if imported else None
                self._refresh_template_combo(selected_id)
                self.rule_type_combo.setCurrentIndex(0)
                QMessageBox.information(self, "导入成功", f"已导入 {len(imported)} 个命名模板。")
                return

            rule_data = data.get("naming_rule", data)
            rule = NamingRule.from_dict(rule_data)
            if rule.type not in {"template", "custom_regex"}:
                raise ValueError(f"不支持的规则类型：{rule.type}")
            self._apply_naming_rule(rule)
            QMessageBox.information(self, "导入成功", f"已应用命名规则：{Path(path).name}")
        except Exception as exc:
            QMessageBox.critical(self, "导入失败", str(exc))

    def _export_naming_rule(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self,
            "导出当前命名规则",
            "configs/naming_rule.json",
            "JSON 配置 (*.json)",
        )
        if not path:
            return
        target = Path(path)
        if target.suffix.lower() != ".json":
            target = target.with_suffix(".json")
        payload = {
            "schema": "robot_data.naming_rule.v1",
            "naming_rule": self._current_naming_rule().to_dict(),
        }
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            QMessageBox.information(self, "导出成功", f"命名规则已保存到：\n{target}")
        except OSError as exc:
            QMessageBox.critical(self, "导出失败", str(exc))

    def get_config(self) -> BatchConfig:
        """获取当前配置"""
        # 元数据
        metadata = BatchMetadata(
            store_name=self.store_name_combo.currentData() or "",
            location_code=self._combo_value(self.location_code_combo),
            operator=self.operator_edit.text().strip(),
            operator_id=self.operator_id_edit.text().strip(),
            collection_date=self.collection_date_edit.date().toString("yyyy-MM-dd"),
            device_group_id=self.device_id_edit.text().strip(),
            notes=self.notes_edit.toPlainText().strip(),
        )

        # 命名规则
        naming_rule = self._current_naming_rule()

        # 提取选项
        extraction_options = ExtractionOptions(
            depth_chunk_frames=self.chunk_spin.value(),
            npz_compression_level=self.compression_spin.value(),
            npz_workers=self.npz_worker_spin.value(),
            npz_max_pending_chunks=max(4, self.npz_worker_spin.value() * 2),
            playback_rate=float(self.playback_rate_combo.currentData()),
            bag_workers=self.bag_worker_spin.value(),
            max_match_delta_ms=float(self.delta_spin.value()),
            write_imu=self.imu_check.isChecked(),
        )

        # 创建配置
        self.config = BatchConfig(
            metadata=metadata,
            naming_rule=naming_rule,
            extraction_options=extraction_options,
        )

        return self.config

    def set_config(self, config: BatchConfig) -> None:
        """加载配置到 UI"""
        self.config = config

        # 元数据
        self._select_or_add_combo_value(self.store_name_combo, config.metadata.store_name)
        self._on_store_changed()
        self._select_or_add_combo_value(
            self.location_code_combo,
            config.metadata.location_code,
        )
        self.operator_edit.setText(config.metadata.operator)
        self.operator_id_edit.setText(config.metadata.operator_id)
        if config.metadata.collection_date:
            date = QDate.fromString(config.metadata.collection_date, "yyyy-MM-dd")
            if date.isValid():
                self.collection_date_edit.setDate(date)
        self.device_id_edit.setText(config.metadata.device_group_id)
        self.notes_edit.setPlainText(config.metadata.notes)

        # 命名规则
        self._apply_naming_rule(config.naming_rule)

        # 提取选项
        if config.extraction_options:
            options = config.extraction_options
            self.chunk_spin.setValue(options.depth_chunk_frames)
            self.compression_spin.setValue(options.npz_compression_level)
            self.npz_worker_spin.setValue(options.npz_workers)
            rate_index = self.playback_rate_combo.findData(float(options.playback_rate))
            if rate_index >= 0:
                self.playback_rate_combo.setCurrentIndex(rate_index)
            self.bag_worker_spin.setValue(options.bag_workers)
            self.delta_spin.setValue(int(options.max_match_delta_ms))
            self.imu_check.setChecked(bool(options.write_imu))

    def _on_ok(self) -> None:
        """确定按钮事件"""
        config = self.get_config()

        # 验证配置
        errors = config.validate()
        if errors:
            QMessageBox.warning(
                self,
                "配置验证失败",
                "\n".join(errors)
            )
            return

        self.config_saved.emit(config)
        self.accept()

    @classmethod
    def create_config(
        cls,
        parent=None,
        existing_config: BatchConfig | None = None,
    ) -> BatchConfig | None:
        """便捷方法：显示对话框并返回配置

        Args:
            parent: 父窗口
            existing_config: 现有配置（编辑模式）

        Returns:
            如果用户确认则返回配置，否则返回 None
        """
        dialog = cls(parent)
        if existing_config:
            dialog.set_config(existing_config)

        result = dialog.exec()
        if result == QDialog.DialogCode.Accepted:
            return dialog.get_config()
        return None
