"""服务器回流解析 GUI 页面：包装 tools/local_parse_pipeline.py。

把"拉取已上传完成且 hand check keep 的 Bag → 本地解析 → 英文树回传"的常驻
流水线管起来：岗位筛选、参数设置、启停、实时日志、完成统计和上传避让状态。
脚本逻辑不在此重写，本页只负责进程管理与状态展示。
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from PyQt6.QtCore import QProcess, QTimer
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "tools" / "local_parse_pipeline.py"
STAGING = REPO_ROOT / "local_pipeline_staging"
STATE_FILE = STAGING / "parse_state.json"
STATUS_FILE = STAGING / "pipeline_status.json"
LOG_FILE = STAGING / "pipeline.log"

_PHASE_TEXT = {
    "scanning": "扫描服务器候选",
    "extracting": "D2C 解析中",
    "retrying": "丢帧重跑（1× 单进程）",
    "idle": "空闲（等待下一轮）",
}

# (显示名, --include 子串)；空子串 = 全部
STATION_PRESETS: tuple[tuple[str, str], ...] = (
    ("全部岗位", ""),
    ("湖嗦 - 配菜人员", "湖嗦（世纪金源店）/其他中餐烹饪人员/配菜人员"),
    ("湖嗦 - 出餐人员", "湖嗦（世纪金源店）/其他中餐烹饪人员/出餐人员"),
    ("还湘 - 切菜1号（右）", "还湘（世纪金源店）/其他中餐烹饪人员/切菜1号员工（右）"),
    ("还湘 - 切菜2号（左）", "还湘（世纪金源店）/其他中餐烹饪人员/切菜2号员工（左）"),
    ("船歌饺子 - 包饺子人员", "船歌饺子（世纪金源店）/中式面点师/包饺子人员"),
    ("船歌饺子 - 凉菜摊位", "船歌饺子（世纪金源店）/其他中餐烹饪人员/凉菜摊位"),
    ("茶百道 - 切水果煮茶", "茶百道（世纪金源店）/其他调酒和茶艺人员/切水果、煮茶人员"),
    ("霸王茶姬 - 切水果", "霸王茶姬（世纪金源店）/其他调酒和茶艺人员/切水果人员"),
    ("柠季 - 切水果人员", "北京合生汇拧季柠檬茶店/其他调酒和茶艺人员/切水果人员"),
    ("淡马茶室 - 切水果煮茶摊位", "淡马茶室（浙江杭州店）/其他调酒和茶艺人员/切水果煮茶摊位"),
    ("深圳机加工 - 机床加工人员", "深圳机加工/机械冷加工人员/机床加工人员"),
    ("赵师傅三明治 - 三明治制作人员", "赵师傅三明治（陕西西安店）/其他西餐烹饪人员/三明治制作人员"),
)


def _find_pipeline_pids() -> list[int]:
    cp = subprocess.run(["pgrep", "-f", "local_parse_pipeline.py"],
                        capture_output=True, text=True)
    return [int(x) for x in cp.stdout.split() if x.strip().isdigit()]


def _upload_rsync_active(server: str = "user@192.168.10.59",
                         processed_root: str = "/data/litchi_processed_data") -> bool:
    cp = subprocess.run(["pgrep", "-a", "rsync"], capture_output=True, text=True)
    for line in cp.stdout.splitlines():
        argv = line.partition(" ")[2].split()
        if argv and argv[-1].startswith(f"{server}:") and processed_root not in argv[-1]:
            return True
    return False


class PipelinePage(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.process: QProcess | None = None
        self._log_offset = 0
        self._build_ui()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._refresh_status)
        self.timer.start(2000)
        self._refresh_status()

    # ---------------------------------------------------------------- UI

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 24, 28, 20)
        layout.setSpacing(12)

        title = QLabel("服务器回流解析", self)
        title.setObjectName("title")
        layout.addWidget(title)
        subtitle = QLabel(
            "拉取服务器上已上传完成且 hand check 判定 keep 的 Bag → 本地 D2C 解析（0 丢帧）"
            "→ 传回 litchi_processed_data 英文树。常驻循环，上传数据时自动暂停传输。",
            self,
        )
        subtitle.setObjectName("subtitle")
        subtitle.setWordWrap(True)
        layout.addWidget(subtitle)

        card = QFrame(self)
        card.setObjectName("moduleCard")
        form = QVBoxLayout(card)
        form.setContentsMargins(16, 14, 16, 14)
        form.setSpacing(10)

        station_row = QHBoxLayout()
        station_row.addWidget(QLabel("岗位筛选", card))
        self.station_combo = QComboBox(card)
        self.station_combo.setEditable(True)
        for label, substr in STATION_PRESETS:
            self.station_combo.addItem(label, substr)
        station_row.addWidget(self.station_combo, 1)
        form.addLayout(station_row)

        param_row = QHBoxLayout()
        param_row.addWidget(QLabel("并行", card))
        self.workers_spin = QSpinBox(card)
        self.workers_spin.setRange(1, 4)
        self.workers_spin.setValue(4)
        param_row.addWidget(self.workers_spin)
        param_row.addWidget(QLabel("倍率", card))
        self.rate_combo = QComboBox(card)
        self.rate_combo.addItem("2×（快，丢帧自动 1× 重跑）", 2.0)
        self.rate_combo.addItem("1×（最稳）", 1.0)
        param_row.addWidget(self.rate_combo)
        param_row.addWidget(QLabel("每批", card))
        self.batch_spin = QSpinBox(card)
        self.batch_spin.setRange(1, 32)
        self.batch_spin.setValue(8)
        param_row.addWidget(self.batch_spin)
        param_row.addStretch(1)
        form.addLayout(param_row)

        flag_row = QHBoxLayout()
        self.keep_check = QCheckBox("只解析 hand check keep", card)
        self.keep_check.setChecked(True)
        flag_row.addWidget(self.keep_check)
        self.pause_check = QCheckBox("上传时自动暂停传输", card)
        self.pause_check.setChecked(True)
        flag_row.addWidget(self.pause_check)
        flag_row.addStretch(1)
        form.addLayout(flag_row)

        button_row = QHBoxLayout()
        self.start_button = QPushButton("启动常驻解析", card)
        self.start_button.setObjectName("primaryButton")
        self.start_button.clicked.connect(self.start_pipeline)
        button_row.addWidget(self.start_button)
        self.stop_button = QPushButton("停止", card)
        self.stop_button.clicked.connect(self.stop_pipeline)
        self.stop_button.setEnabled(False)
        button_row.addWidget(self.stop_button)
        button_row.addStretch(1)
        form.addLayout(button_row)
        layout.addWidget(card)

        status_row = QHBoxLayout()
        self.status_label = QLabel("状态：未运行", self)
        status_row.addWidget(self.status_label)
        self.network_label = QLabel("传输：-", self)
        status_row.addWidget(self.network_label)
        status_row.addStretch(1)
        layout.addLayout(status_row)

        self.context_label = QLabel("目标：-", self)
        self.context_label.setObjectName("moduleScope")
        layout.addWidget(self.context_label)

        phase_row = QHBoxLayout()
        self.phase_label = QLabel("阶段：-", self)
        phase_row.addWidget(self.phase_label)
        self.progress_bar = QProgressBar(self)
        self.progress_bar.setRange(0, 1)
        self.progress_bar.setValue(0)
        phase_row.addWidget(self.progress_bar, 1)
        layout.addLayout(phase_row)

        self.stats_label = QLabel("统计：-", self)
        self.stats_label.setObjectName("subtitle")
        layout.addWidget(self.stats_label)

        self.log_view = QPlainTextEdit(self)
        self.log_view.setReadOnly(True)
        self.log_view.setPlaceholderText("流水线日志…")
        layout.addWidget(self.log_view, 1)

    # ---------------------------------------------------------------- 控制

    def start_pipeline(self) -> None:
        include = self.station_combo.currentData()
        if self.station_combo.currentText() not in dict(STATION_PRESETS):
            include = self.station_combo.currentText().strip()  # 自定义子串
        argv = [
            sys.executable, str(SCRIPT), "--loop",
            "--workers", str(self.workers_spin.value()),
            "--rate", str(self.rate_combo.currentData()),
            "--batch-bags", str(self.batch_spin.value()),
        ]
        if include:
            argv += ["--include", include]
        if not self.keep_check.isChecked():
            argv.append("--no-keep-only")
        if not self.pause_check.isChecked():
            argv.append("--no-pause-on-upload")
        self.process = QProcess(self)
        self.process.setWorkingDirectory(str(REPO_ROOT))
        self.process.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self.process.readyReadStandardOutput.connect(self._read_output)
        self.process.finished.connect(self._on_finished)
        self._append_log("$ " + " ".join(argv[1:]) + "\n")
        self.process.start(argv[0], argv[1:])
        self._refresh_status()

    def stop_pipeline(self) -> None:
        if self.process is not None:
            self.process.terminate()
            if not self.process.waitForFinished(3000):
                self.process.kill()
            self._append_log("[已停止]\n")
            return
        # 停止外部（CLI 启动）的流水线实例：发 SIGTERM，当前批次进度会丢失，下轮自动重解析
        for pid in _find_pipeline_pids():
            subprocess.run(["kill", str(pid)], check=False)
        self._append_log("[已向外部实例发送停止信号]\n")

    def is_running(self) -> bool:
        return self.process is not None and self.process.state() != QProcess.ProcessState.NotRunning

    # ---------------------------------------------------------------- 状态

    def _read_output(self) -> None:
        if self.process is not None:
            self._append_log(bytes(self.process.readAllStandardOutput()).decode("utf-8", "replace"))

    def _on_finished(self) -> None:
        self._append_log("[进程已退出]\n")
        self.process = None
        self._refresh_status()

    def _append_log(self, text: str) -> None:
        self.log_view.moveCursor(self.log_view.textCursor().MoveOperation.End)
        self.log_view.insertPlainText(text)
        self.log_view.moveCursor(self.log_view.textCursor().MoveOperation.End)

    def _tail_log_file(self) -> None:
        """监控外部（CLI 启动）实例时增量读取 pipeline.log。"""
        try:
            size = LOG_FILE.stat().st_size
            if self._log_offset == 0:
                self._log_offset = max(0, size - 8000)  # 首次只带最后 8K
            if size > self._log_offset:
                with LOG_FILE.open("r", encoding="utf-8", errors="replace") as f:
                    f.seek(self._log_offset)
                    self._append_log(f.read())
                self._log_offset = size
        except OSError:
            pass

    def _refresh_status(self) -> None:
        own = self.is_running()
        external_pids = [] if own else _find_pipeline_pids()
        if own:
            self.status_label.setText(f"状态：运行中（PID {self.process.processId()}，本页启动）")
        elif external_pids:
            self.status_label.setText(f"状态：运行中（PID {external_pids[0]}，外部启动，可停止）")
            self._tail_log_file()
        else:
            self.status_label.setText("状态：未运行")
        self.start_button.setEnabled(not own and not external_pids)
        self.stop_button.setEnabled(own or bool(external_pids))

        # 进度状态文件（脚本各阶段实时写入）
        status = {}
        try:
            if STATUS_FILE.is_file():
                status = json.loads(STATUS_FILE.read_text(encoding="utf-8"))
        except Exception:
            status = {}
        ctx = status.get("context") or {}
        if ctx:
            self.context_label.setText(
                f"目标：{ctx.get('store', '?')} / {ctx.get('role', '?')} / "
                f"{ctx.get('date', '?')} / {ctx.get('recording', '?')}"
                f"（第 {status.get('batch_index', '?')}/{status.get('batch_count', '?')} 批）"
            )
        else:
            self.context_label.setText("目标：-")
        phase = status.get("phase") or "idle"
        ext = status.get("extract") or {}
        if phase in ("extracting", "retrying") and isinstance(ext.get("percent"), (int, float)):
            self.phase_label.setText(f"阶段：{_PHASE_TEXT.get(phase, phase)} — {ext.get('message', '')}")
            self.progress_bar.setRange(0, 100)
            self.progress_bar.setValue(int(ext["percent"]))
        elif phase != "idle":
            self.phase_label.setText(f"阶段：{_PHASE_TEXT.get(phase, phase)}")
            self.progress_bar.setRange(0, 0)  # 无百分比时的忙碌指示
        else:
            self.phase_label.setText(f"阶段：{_PHASE_TEXT['idle']}")
            self.progress_bar.setRange(0, 1)
            self.progress_bar.setValue(0)

        net = status.get("network") or {}
        net_phase = net.get("phase")
        if net_phase in ("pulling", "pushing"):
            action = "拉取" if net_phase == "pulling" else "回传"
            self.network_label.setText(
                f"传输：{action} {net.get('item_index', '?')}/{net.get('item_count', '?')} {net.get('item', '')}"
            )
        elif net_phase == "waiting_upload":
            self.network_label.setText("传输：上传避让中 ⏸")
        else:
            try:
                uploading = _upload_rsync_active()
                self.network_label.setText("传输：上传避让中 ⏸" if uploading else "传输：空闲")
            except Exception:
                self.network_label.setText("传输：-")

        try:
            data = json.loads(STATE_FILE.read_text(encoding="utf-8")) if STATE_FILE.is_file() else {}
            done = sum(1 for v in data.values() if v.get("status") == "done")
            failed = sum(1 for v in data.values() if v.get("status") == "failed")
            last = max((v.get("finished_at", "") for v in data.values()), default="-")
            self.stats_label.setText(f"统计：已完成 {done} 包 · 失败 {failed} 包 · 最近完成 {last}")
        except Exception:
            self.stats_label.setText("统计：-")
