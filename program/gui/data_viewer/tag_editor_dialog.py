"""已解析数据标签编辑对话框。"""
from __future__ import annotations

from datetime import datetime

from PyQt6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QVBoxLayout,
)


class TagEditorDialog(QDialog):
    """编辑 manifest 中的批次 ID 与业务标签。"""

    def __init__(
        self,
        batch_id: str,
        metadata_tags: dict[str, str],
        *,
        target_count: int = 1,
        force_all: bool = False,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._target_count = max(1, target_count)
        self.setWindowTitle("修改已解析数据标签")
        self.setMinimumWidth(480)

        layout = QVBoxLayout(self)
        target_text = (
            f"当前操作可覆盖同批次 {self._target_count} 个 Bag。"
            if self._target_count > 1
            else "当前操作将修改所选 Bag。"
        )
        target_label = QLabel(target_text)
        target_label.setStyleSheet("color:#66717f;")
        layout.addWidget(target_label)

        form = QFormLayout()
        self.batch_id_edit = QLineEdit(batch_id)
        self.batch_id_edit.setPlaceholderText("例如：茶百道_2026-07-10")
        form.addRow("批次 ID*:", self.batch_id_edit)

        self.store_name_edit = QLineEdit(metadata_tags.get("store_name", ""))
        self.store_name_edit.setPlaceholderText("例如：茶百道")
        form.addRow("门店名称*:", self.store_name_edit)

        self.location_code_edit = QLineEdit(metadata_tags.get("location_code", ""))
        self.location_code_edit.setPlaceholderText("例如：切水果煮茶 / 工位 1")
        form.addRow("工位 / 位置:", self.location_code_edit)

        self.collection_date_edit = QLineEdit(metadata_tags.get("collection_date", ""))
        self.collection_date_edit.setPlaceholderText("YYYY-MM-DD")
        form.addRow("采集日期:", self.collection_date_edit)

        self.operator_edit = QLineEdit(metadata_tags.get("operator", ""))
        form.addRow("操作人:", self.operator_edit)

        self.operator_id_edit = QLineEdit(metadata_tags.get("operator_id", ""))
        form.addRow("人工号:", self.operator_id_edit)

        self.device_group_id_edit = QLineEdit(metadata_tags.get("device_group_id", ""))
        self.device_group_id_edit.setPlaceholderText("硬盘编号或设备组 ID")
        form.addRow("硬盘 / 设备组:", self.device_group_id_edit)

        self.notes_edit = QPlainTextEdit(metadata_tags.get("notes", ""))
        self.notes_edit.setMaximumHeight(80)
        self.notes_edit.setPlaceholderText("任务、内容或质量备注")
        form.addRow("备注:", self.notes_edit)
        layout.addLayout(form)

        self.apply_batch_check = QCheckBox(
            f"同步修改当前批次全部 {self._target_count} 个 Bag"
        )
        self.apply_batch_check.setVisible(self._target_count > 1)
        self.apply_batch_check.setChecked(self._target_count > 1)
        if force_all:
            self.apply_batch_check.setChecked(True)
            self.apply_batch_check.setEnabled(False)
        layout.addWidget(self.apply_batch_check)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save
            | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._on_save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def batch_id(self) -> str:
        return self.batch_id_edit.text().strip()

    def metadata_tags(self) -> dict[str, str]:
        return {
            "store_name": self.store_name_edit.text().strip(),
            "location_code": self.location_code_edit.text().strip(),
            "operator": self.operator_edit.text().strip(),
            "operator_id": self.operator_id_edit.text().strip(),
            "collection_date": self.collection_date_edit.text().strip(),
            "device_group_id": self.device_group_id_edit.text().strip(),
            "notes": self.notes_edit.toPlainText().strip(),
        }

    def apply_to_batch(self) -> bool:
        return self._target_count > 1 and self.apply_batch_check.isChecked()

    def _on_save(self) -> None:
        errors: list[str] = []
        if not self.batch_id():
            errors.append("批次 ID 不能为空")
        tags = self.metadata_tags()
        if not tags["store_name"]:
            errors.append("门店名称不能为空")
        if tags["collection_date"]:
            try:
                datetime.strptime(tags["collection_date"], "%Y-%m-%d")
            except ValueError:
                errors.append("采集日期格式应为 YYYY-MM-DD")
        if errors:
            QMessageBox.warning(self, "标签验证失败", "\n".join(errors))
            return
        self.accept()

