"""项目总览页：解释模块边界，并提供清晰的 GUI 导航入口。"""
from __future__ import annotations

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)


MODULES = (
    {
        "key": "upload",
        "number": "00",
        "title": "数据上传与入库",
        "scope": "移动硬盘扫描 · 摊位归类 · 小 Bag 过滤 · rsync 续传 · 台账",
        "input": "camera_glove_recording_* 现场录制目录",
        "output": "服务器分类文件树 + upload_log.csv",
        "button": "进入数据上传",
    },
    {
        "key": "workflow",
        "number": "01",
        "title": "全流程调度",
        "scope": "现场传输 · Bag 质检 · 分类归档 · D2C · 验收分析",
        "input": "现场采集目录 + 工作流 JSON",
        "output": "raw / processed / reports 标准文件树",
        "button": "进入全流程调度",
    },
    {
        "key": "extract",
        "number": "02",
        "title": "D2C 批量解析",
        "scope": "独立处理指定 Bag，输出 RGB、Aligned Depth、IMU 和视频",
        "input": "一个或多个 Orbbec Bag",
        "output": "RGB / Depth NPZ / IMU / manifest",
        "button": "进入 D2C 批量解析",
    },
    {
        "key": "report",
        "number": "03",
        "title": "综合统计报告",
        "scope": "扫描已有文件树，汇总门店、摊位、场次和异常 Bag",
        "input": "标准服务器树或旧 data restore 工作流",
        "output": "单文件 report.html",
        "button": "进入综合报告",
    },
    {
        "key": "viewer",
        "number": "04",
        "title": "结果查看与标注",
        "scope": "浏览处理批次、检查 RGB-D 输出并维护标签信息",
        "input": "processed 输出目录",
        "output": "检查结果与更新后的 manifest 标签",
        "button": "进入数据查看",
    },
)


class OverviewPage(QWidget):
    navigate_requested = pyqtSignal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 22, 28, 24)
        layout.setSpacing(16)

        title = QLabel("机器人数据处理项目总览", self)
        title.setObjectName("title")
        layout.addWidget(title)

        subtitle = QLabel(
            "项目按“上传、调度、解析、报告、查看”五个工作模块组织。"
            "现场移动硬盘从数据上传开始；临时补处理可以直接进入对应模块。",
            self,
        )
        subtitle.setObjectName("subtitle")
        subtitle.setWordWrap(True)
        layout.addWidget(subtitle)

        flow = QFrame(self)
        flow.setObjectName("flowPanel")
        flow_layout = QHBoxLayout(flow)
        flow_layout.setContentsMargins(18, 14, 18, 14)
        flow_layout.setSpacing(8)
        steps = (
            "现场采集",
            "传输与质检",
            "分类归档",
            "D2C 对齐",
            "验收分析",
            "报告与查看",
        )
        for index, step in enumerate(steps):
            label = QLabel(step, flow)
            label.setObjectName("flowStep")
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            flow_layout.addWidget(label, 1)
            if index < len(steps) - 1:
                arrow = QLabel("→", flow)
                arrow.setObjectName("flowArrow")
                flow_layout.addWidget(arrow)
        layout.addWidget(flow)

        hint = QLabel(
            "推荐：先用“数据上传”完成远端分类入库，再进入“全流程调度”；"
            "已有 Bag 的单独重跑使用“D2C 批量解析”；"
            "只查看当前文件统计时直接进入“综合报告”。",
            self,
        )
        hint.setObjectName("sectionHint")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        grid = QGridLayout()
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(16)
        for index, module in enumerate(MODULES):
            card = self._module_card(module)
            grid.addWidget(card, index // 2, index % 2)
        layout.addLayout(grid, 1)

    def _module_card(self, module: dict[str, str]) -> QFrame:
        card = QFrame(self)
        card.setObjectName("moduleCard")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(9)

        heading_row = QHBoxLayout()
        number = QLabel(module["number"], card)
        number.setObjectName("moduleNumber")
        heading_row.addWidget(number)
        heading = QLabel(module["title"], card)
        heading.setObjectName("moduleTitle")
        heading_row.addWidget(heading, 1)
        layout.addLayout(heading_row)

        scope = QLabel(module["scope"], card)
        scope.setObjectName("moduleScope")
        scope.setWordWrap(True)
        layout.addWidget(scope)

        input_label = QLabel(f"输入　{module['input']}", card)
        input_label.setObjectName("moduleMeta")
        input_label.setWordWrap(True)
        layout.addWidget(input_label)

        output_label = QLabel(f"输出　{module['output']}", card)
        output_label.setObjectName("moduleMeta")
        output_label.setWordWrap(True)
        layout.addWidget(output_label)

        layout.addStretch(1)
        button = QPushButton(module["button"], card)
        button.setProperty("pageKey", module["key"])
        button.clicked.connect(
            lambda _checked=False, key=module["key"]: self.navigate_requested.emit(key)
        )
        layout.addWidget(button)
        return card
