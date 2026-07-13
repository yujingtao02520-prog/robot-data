"""批次树状列表组件

提供批次→bag文件层级的树状列表显示。
"""
from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import QTreeWidget, QTreeWidgetItem

from program.data_analysis.data_loader import BatchItem, BagItem


class BatchTreeWidget(QTreeWidget):
    """批次树状列表组件

    显示 批次 → bag 文件的层级结构。
    """

    # 信号
    bag_selected = pyqtSignal(object)  # BagItem
    batch_selected = pyqtSignal(object)  # BatchItem

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._setup_ui()

    def _setup_ui(self) -> None:
        """设置 UI"""
        self.setHeaderLabels(["批次 / Bag", "帧数", "状态"])
        self.setAlternatingRowColors(True)
        self.itemClicked.connect(self._on_item_clicked)

    def load_batches(self, batches: list[BatchItem]) -> None:
        """加载批次数据到树中

        Args:
            batches: 批次列表
        """
        self.clear()

        for batch in batches:
            batch_item = self._create_batch_item(batch)
            for bag in batch.bags:
                bag_item = self._create_bag_item(bag)
                batch_item.addChild(bag_item)
            self.addTopLevelItem(batch_item)

        # 展开所有节点
        self.expandAll()

    def _create_batch_item(self, batch: BatchItem) -> QTreeWidgetItem:
        """创建批次节点

        Args:
            batch: 批次数据

        Returns:
            QTreeWidgetItem
        """
        # 显示名称：门店名称 (批次ID)
        display_name = batch.store_name or batch.batch_id
        if batch.store_name and batch.batch_id != batch.store_name:
            display_name = f"{batch.store_name} ({batch.batch_id})"

        status_icon = "✓" if batch.status == "completed" else "⚠"

        item = QTreeWidgetItem([
            display_name,
            f"{batch.total_frames:,}",
            status_icon
        ])
        item.setData(0, Qt.ItemDataRole.UserRole, batch)
        return item

    def _create_bag_item(self, bag: BagItem) -> QTreeWidgetItem:
        """创建 bag 节点

        Args:
            bag: bag 数据

        Returns:
            QTreeWidgetItem
        """
        # 从路径中提取文件名作为显示名称
        display_name = Path(bag.input_bag).stem

        status_icon = "✓" if bag.status == "succeeded" else "✗"

        item = QTreeWidgetItem([
            display_name,
            f"{bag.matched_frames:,}",
            status_icon
        ])
        item.setData(0, Qt.ItemDataRole.UserRole, bag)
        return item

    def _on_item_clicked(self, item: QTreeWidgetItem, column: int) -> None:
        """节点点击事件

        Args:
            item: 被点击的节点
            column: 列索引
        """
        data = item.data(0, Qt.ItemDataRole.UserRole)
        if isinstance(data, BagItem):
            self.bag_selected.emit(data)
        elif isinstance(data, BatchItem):
            self.batch_selected.emit(data)

    def get_selected_bag(self) -> BagItem | None:
        """获取当前选中的 bag

        Returns:
            BagItem 或 None
        """
        selected = self.selectedItems()
        if not selected:
            return None

        data = selected[0].data(0, Qt.ItemDataRole.UserRole)
        if isinstance(data, BagItem):
            return data
        return None

    def clear_batches(self) -> None:
        """清空批次树"""
        self.clear()
