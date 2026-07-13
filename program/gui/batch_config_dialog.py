"""批次配置对话框模块

提供批次元数据输入和命名规则选择界面。
"""
from __future__ import annotations

import json
from pathlib import Path

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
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

from program.batch_config import BatchConfig, BatchMetadata, ExtractionOptions, NamingRule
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
        self.store_name_edit = QLineEdit()
        self.store_name_edit.setPlaceholderText("例如：上海虹口店")
        layout.addRow("门店名称*:", self.store_name_edit)

        self.location_code_edit = QLineEdit()
        self.location_code_edit.setPlaceholderText("例如：SH-HK-001")
        layout.addRow("位置编码:", self.location_code_edit)

        self.operator_edit = QLineEdit()
        self.operator_edit.setPlaceholderText("操作人姓名")
        layout.addRow("操作人:", self.operator_edit)

        self.operator_id_edit = QLineEdit()
        self.operator_id_edit.setPlaceholderText("操作人工号")
        layout.addRow("人工号:", self.operator_id_edit)

        # 日期选择
        from PyQt6.QtCore import QDate
        self.collection_date_edit = QDateEdit()
        self.collection_date_edit.setCalendarPopup(True)
        self.collection_date_edit.setDisplayFormat("yyyy-MM-dd")
        self.collection_date_edit.setDate(QDate.currentDate())
        layout.addRow("采集日期:", self.collection_date_edit)

        self.device_id_edit = QLineEdit()
        self.device_id_edit.setPlaceholderText("设备序列号或组ID")
        layout.addRow("设备组ID:", self.device_id_edit)

        # 备注
        self.notes_edit = QPlainTextEdit()
        self.notes_edit.setPlaceholderText("批次备注信息...")
        self.notes_edit.setMaximumHeight(80)
        layout.addRow("备注:", self.notes_edit)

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
        self.chunk_spin.setRange(30, 1000)
        self.chunk_spin.setValue(120)
        self.chunk_spin.setSuffix(" 帧/块")
        layout.addRow("Depth 分块:", self.chunk_spin)

        self.delta_spin = QSpinBox()
        self.delta_spin.setRange(1, 1000)
        self.delta_spin.setValue(50)
        self.delta_spin.setSuffix(" ms")
        layout.addRow("最大匹配误差:", self.delta_spin)

        self.min_depth_spin = QSpinBox()
        self.min_depth_spin.setRange(0, 1000)
        self.min_depth_spin.setValue(20)
        self.min_depth_spin.setSuffix(" mm")
        layout.addRow("最小深度:", self.min_depth_spin)

        self.max_depth_spin = QSpinBox()
        self.max_depth_spin.setRange(100, 10000)
        self.max_depth_spin.setValue(5000)
        self.max_depth_spin.setSuffix(" mm")
        layout.addRow("最大深度:", self.max_depth_spin)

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
            store_name=self.store_name_edit.text().strip(),
            location_code=self.location_code_edit.text().strip(),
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
            max_match_delta_ms=float(self.delta_spin.value()),
            min_depth_mm=float(self.min_depth_spin.value()),
            max_depth_mm=float(self.max_depth_spin.value()),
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
        self.store_name_edit.setText(config.metadata.store_name)
        self.location_code_edit.setText(config.metadata.location_code)
        self.operator_edit.setText(config.metadata.operator)
        self.operator_id_edit.setText(config.metadata.operator_id)
        if config.metadata.collection_date:
            from PyQt6.QtCore import QDate
            date = QDate.fromString(config.metadata.collection_date, "yyyy-MM-dd")
            if date.isValid():
                self.collection_date_edit.setDate(date)
        self.device_id_edit.setText(config.metadata.device_group_id)
        self.notes_edit.setPlainText(config.metadata.notes)

        # 命名规则
        self._apply_naming_rule(config.naming_rule)

        # 提取选项
        if config.extraction_options:
            self.chunk_spin.setValue(config.extraction_options.depth_chunk_frames)
            self.delta_spin.setValue(int(config.extraction_options.max_match_delta_ms))
            self.min_depth_spin.setValue(int(config.extraction_options.min_depth_mm))
            self.max_depth_spin.setValue(int(config.extraction_options.max_depth_mm))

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
