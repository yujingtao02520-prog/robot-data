"""数据查看器页面

组合批次树、详情面板和批次统计，用于检索和分析已解析的 RGB-D 数据。
"""
from __future__ import annotations

from html import escape
from pathlib import Path

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QImage, QPixmap
from PyQt6.QtWidgets import (
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QSlider,
    QSplitter,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from program.data_analysis.data_loader import BatchItem, BagItem, DataLoader
from program.data_analysis.statistics import StatisticsCalculator
from program.depth_visualization import blend_rgb_depth
from program.gui.data_viewer.batch_tree_widget import BatchTreeWidget
from program.gui.data_viewer.tag_editor_dialog import TagEditorDialog


class DataViewerPage(QWidget):
    """数据查看器页面

    通过 :class:`DataLoader` 扫描已解析输出目录，以「批次 → bag」树形结构展示，
    并在右侧显示选中 bag 的 manifest 详情和匹配统计。

    仅调用 ``program.data_analysis`` 业务接口，不在界面层实现解析或统计算法。
    """

    def __init__(self, default_output_dir: Path | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._data_loader: DataLoader | None = None
        self._batches: list[BatchItem] = []
        self._selected_batch: BatchItem | None = None
        self._selected_bag: BagItem | None = None
        self._rgb_capture = None
        self._video_capture = None
        self._rgb_files: list[Path] = []
        self._depth_frame_lookup: dict[int, tuple[Path, int]] = {}
        self._depth_cache_path: Path | None = None
        self._depth_cache_raw = None
        self._depth_cache_scales = None
        self._depth_preview_error = ""
        self._frame_count = 0
        self._current_frame = 0
        self._preview_fps = 30.0
        self._play_timer = QTimer(self)
        self._play_timer.timeout.connect(self._advance_frame)
        self._build_ui()
        if default_output_dir is not None:
            self._output_edit.setText(str(default_output_dir))

            if default_output_dir.exists():
                QTimer.singleShot(0, self._on_refresh)
    # ---- UI 构建 ----
    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)

        # 工具栏：输出目录 + 浏览 + 刷新
        toolbar = QHBoxLayout()
        toolbar.addWidget(QLabel("输出目录:"))
        self._output_edit = QLineEdit()
        self._output_edit.setPlaceholderText("选择已解析数据输出目录")
        self._output_edit.returnPressed.connect(self._on_refresh)
        toolbar.addWidget(self._output_edit, 1)
        self._browse_button = QPushButton("浏览…")
        self._browse_button.clicked.connect(self._on_browse)
        toolbar.addWidget(self._browse_button)
        self._refresh_button = QPushButton("刷新")
        self._refresh_button.setObjectName("primaryButton")
        self._refresh_button.clicked.connect(self._on_refresh)
        toolbar.addWidget(self._refresh_button)
        layout.addLayout(toolbar)

        # 主体：左侧批次树 + 右侧详情面板
        splitter = QSplitter(Qt.Orientation.Horizontal)

        self._tree = BatchTreeWidget()
        self._tree.bag_selected.connect(self._on_bag_selected)
        self._tree.batch_selected.connect(self._on_batch_selected)
        splitter.addWidget(self._tree)

        right_panel = QWidget()
        right_layout = QVBoxLayout(right_panel)
        right_layout.setContentsMargins(0, 0, 0, 0)
        detail_actions = QHBoxLayout()
        detail_actions.addWidget(QLabel("数据详情"))
        detail_actions.addStretch(1)
        self._edit_tags_button = QPushButton("修改标签…")
        self._edit_tags_button.setEnabled(False)
        self._edit_tags_button.clicked.connect(self._on_edit_tags)
        detail_actions.addWidget(self._edit_tags_button)
        right_layout.addLayout(detail_actions)
        self._detail = QTextEdit()
        self._detail.setReadOnly(True)
        self._detail.setPlaceholderText("选择左侧的 bag 或批次查看详情")
        self._detail.setMaximumHeight(245)
        right_layout.addWidget(self._detail)
        right_layout.addWidget(self._build_preview_panel(), 1)
        splitter.addWidget(right_panel)

        splitter.setStretchFactor(0, 4)
        splitter.setStretchFactor(1, 6)
        splitter.setSizes([360, 540])
        layout.addWidget(splitter, 1)

        # 底部：批次汇总统计
        layout.addWidget(self._build_summary_panel())

    def _build_preview_panel(self) -> QWidget:
        panel = QFrame()
        panel.setObjectName("previewPanel")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 6, 0, 0)

        views = QGridLayout()
        rgb_box = QVBoxLayout()
        rgb_title = QLabel("D2C RGB JPEG")
        rgb_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._rgb_view = QLabel("选择一个已解析 Bag")
        self._rgb_view.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._rgb_view.setMinimumSize(320, 220)
        self._rgb_view.setStyleSheet(
            "background:#111827;color:#94a3b8;border-radius:5px;"
        )
        rgb_box.addWidget(rgb_title)
        rgb_box.addWidget(self._rgb_view, 1)
        views.addLayout(rgb_box, 0, 0)

        overlay_box = QVBoxLayout()
        overlay_title = QLabel("D2C RGB-Depth 动态叠加")
        overlay_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._overlay_view = QLabel("选择一个已解析 Bag")
        self._overlay_view.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._overlay_view.setMinimumSize(280, 220)
        self._overlay_view.setStyleSheet(
            "background:#111827;color:#94a3b8;border-radius:5px;"
        )
        overlay_box.addWidget(overlay_title)
        overlay_box.addWidget(self._overlay_view, 1)
        views.addLayout(overlay_box, 0, 1)

        video_box = QVBoxLayout()
        video_title = QLabel("RGB NVENC 视频")
        video_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._video_view = QLabel("选择一个已解析 Bag")
        self._video_view.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._video_view.setMinimumSize(280, 220)
        self._video_view.setStyleSheet(
            "background:#111827;color:#94a3b8;border-radius:5px;"
        )
        video_box.addWidget(video_title)
        video_box.addWidget(self._video_view, 1)
        views.addLayout(video_box, 0, 2)
        layout.addLayout(views, 1)

        controls = QHBoxLayout()
        self._previous_button = QPushButton("上一帧")
        self._previous_button.clicked.connect(lambda: self._step_frame(-1))
        controls.addWidget(self._previous_button)
        self._play_button = QPushButton("播放")
        self._play_button.clicked.connect(self._toggle_playback)
        controls.addWidget(self._play_button)
        self._next_button = QPushButton("下一帧")
        self._next_button.clicked.connect(lambda: self._step_frame(1))
        controls.addWidget(self._next_button)
        self._frame_slider = QSlider(Qt.Orientation.Horizontal)
        self._frame_slider.setRange(0, 0)
        self._frame_slider.valueChanged.connect(self._on_frame_changed)
        controls.addWidget(self._frame_slider, 1)
        self._frame_label = QLabel("0 / 0")
        controls.addWidget(self._frame_label)
        layout.addLayout(controls)

        for widget in (
            self._previous_button,
            self._play_button,
            self._next_button,
            self._frame_slider,
        ):
            widget.setEnabled(False)
        return panel

    def _release_preview(self) -> None:
        self._play_timer.stop()
        self._play_button.setText("播放")
        for capture_name in ("_rgb_capture", "_video_capture"):
            capture = getattr(self, capture_name, None)
            if capture is not None:
                capture.release()
            setattr(self, capture_name, None)
        self._rgb_files = []
        self._depth_frame_lookup = {}
        self._depth_cache_path = None
        self._depth_cache_raw = None
        self._depth_cache_scales = None
        self._depth_preview_error = ""
        self._frame_count = 0
        self._current_frame = 0
        self._frame_slider.blockSignals(True)
        self._frame_slider.setRange(0, 0)
        self._frame_slider.setValue(0)
        self._frame_slider.blockSignals(False)
        self._frame_label.setText("0 / 0")
        self._rgb_view.setText("选择一个已解析 Bag")
        self._overlay_view.setText("选择一个已解析 Bag")
        self._video_view.setText("选择一个已解析 Bag")
        for widget in (
            self._previous_button,
            self._play_button,
            self._next_button,
            self._frame_slider,
        ):
            widget.setEnabled(False)

    def _load_preview(self, bag_dir: Path) -> None:
        """建立 RGB/Depth 帧索引；Depth 像素数据在显示时按 chunk 懒加载。"""
        self._release_preview()
        import cv2
        import numpy as np

        rgb_dir = bag_dir / "rgb"
        if rgb_dir.is_dir():
            self._rgb_files = sorted(rgb_dir.glob("frame_*.jpg"))

        video_path = bag_dir / "rgb.mp4"
        if video_path.is_file():
            capture = cv2.VideoCapture(str(video_path))
            if capture.isOpened():
                self._video_capture = capture
            if not self._rgb_files:
                rgb_capture = cv2.VideoCapture(str(video_path))
                if rgb_capture.isOpened():
                    self._rgb_capture = rgb_capture

        depth_dir = bag_dir / "depth"
        aligned_chunk_paths = sorted(depth_dir.glob("aligned_depth_*.npz"))
        if not aligned_chunk_paths and any(depth_dir.glob("depth_*.npz")):
            self._depth_preview_error = (
                "旧版 Depth NPZ 不是 RGB 对齐网格，无法直接叠加；"
                "请使用当前 D2C 版本重新解析"
            )
        try:
            for chunk_path in aligned_chunk_paths:
                with np.load(chunk_path, allow_pickle=False) as chunk:
                    required = {"depth_raw", "frame_index", "depth_scale_mm"}
                    if not required.issubset(chunk.files):
                        missing = sorted(required.difference(chunk.files))
                        raise KeyError(f"Depth chunk 缺少数组：{missing}")
                    indices = chunk["frame_index"].copy()
                    scale_count = int(chunk["depth_scale_mm"].shape[0])
                if len(indices) != scale_count:
                    raise ValueError(f"Depth chunk 元数据长度不一致：{chunk_path.name}")
                for offset, frame_index_value in enumerate(indices):
                    frame_index = int(frame_index_value)
                    if frame_index in self._depth_frame_lookup:
                        raise ValueError(f"Depth frame_index 重复：{frame_index}")
                    self._depth_frame_lookup[frame_index] = (chunk_path, offset)
        except (OSError, KeyError, ValueError) as exc:
            self._depth_frame_lookup = {}
            self._depth_preview_error = str(exc)

        if self._rgb_files:
            rgb_count = len(self._rgb_files)
        elif self._rgb_capture is not None:
            rgb_count = max(0, int(self._rgb_capture.get(cv2.CAP_PROP_FRAME_COUNT)))
        else:
            rgb_count = 0

        if self._video_capture is not None:
            fps = float(self._video_capture.get(cv2.CAP_PROP_FPS))
            if fps > 0:
                self._preview_fps = fps

        if rgb_count <= 0:
            self._rgb_view.setText("没有 RGB JPEG 或 RGB 视频")
            self._overlay_view.setText("无法生成动态 Overlay")
            self._video_view.setText("没有 RGB 视频")
            return

        if self._depth_frame_lookup:
            common_count = 0
            while (
                common_count < rgb_count
                and common_count in self._depth_frame_lookup
            ):
                common_count += 1
            self._frame_count = common_count
        else:
            self._frame_count = rgb_count

        if self._frame_count <= 0:
            self._rgb_view.setText("RGB/Depth 没有连续公共帧")
            self._overlay_view.setText("无法生成动态 Overlay")
            return

        self._frame_slider.setRange(0, self._frame_count - 1)
        for widget in (
            self._previous_button,
            self._play_button,
            self._next_button,
            self._frame_slider,
        ):
            widget.setEnabled(True)
        self._show_frame(0)

    @staticmethod
    def _array_pixmap(frame_bgr) -> QPixmap:
        import cv2

        rgb = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB)
        height, width, channels = rgb.shape
        image = QImage(
            rgb.data,
            width,
            height,
            channels * width,
            QImage.Format.Format_RGB888,
        ).copy()
        return QPixmap.fromImage(image)

    def _read_rgb_frame(self, frame_index: int):
        import cv2

        if self._rgb_files:
            return cv2.imread(
                str(self._rgb_files[frame_index]),
                cv2.IMREAD_COLOR,
            )
        if self._rgb_capture is None:
            return None
        self._rgb_capture.set(cv2.CAP_PROP_POS_FRAMES, frame_index)
        ok, frame = self._rgb_capture.read()
        return frame if ok else None

    def _load_depth_frame(self, frame_index: int):
        location = self._depth_frame_lookup.get(frame_index)
        if location is None:
            return None
        chunk_path, offset = location
        try:
            if self._depth_cache_path != chunk_path:
                import numpy as np

                with np.load(chunk_path, allow_pickle=False) as chunk:
                    self._depth_cache_raw = chunk["depth_raw"].copy()
                    self._depth_cache_scales = chunk["depth_scale_mm"].copy()
                self._depth_cache_path = chunk_path
            if (
                self._depth_cache_raw is None
                or self._depth_cache_scales is None
                or offset >= len(self._depth_cache_raw)
                or offset >= len(self._depth_cache_scales)
            ):
                raise IndexError(f"Depth chunk offset 越界：{offset}")
            return (
                self._depth_cache_raw[offset],
                float(self._depth_cache_scales[offset]),
            )
        except (OSError, KeyError, ValueError, IndexError) as exc:
            self._depth_preview_error = str(exc)
            return None

    @staticmethod
    def _set_preview_pixmap(label: QLabel, pixmap: QPixmap) -> None:
        label.setPixmap(
            pixmap.scaled(
                label.size(),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        )

    @staticmethod
    def _read_capture_frame(capture, frame_index: int):
        if capture is None:
            return None
        import cv2

        capture.set(cv2.CAP_PROP_POS_FRAMES, frame_index)
        ok, frame = capture.read()
        return frame if ok else None

    def _show_frame(self, frame_index: int) -> None:
        if self._frame_count <= 0:
            return
        frame_index = max(0, min(frame_index, self._frame_count - 1))
        self._current_frame = frame_index
        rgb_bgr = self._read_rgb_frame(frame_index)

        if rgb_bgr is None:
            self._rgb_view.setText("无法读取 RGB 帧")
            self._overlay_view.setText("无法生成动态 Overlay")
        else:
            self._set_preview_pixmap(
                self._rgb_view,
                self._array_pixmap(rgb_bgr),
            )
            depth_frame = self._load_depth_frame(frame_index)
            if depth_frame is None:
                message = self._depth_preview_error or "没有对应的 aligned Depth 帧"
                self._overlay_view.setText(message)
            else:
                depth_raw, depth_scale = depth_frame
                try:
                    import cv2
                    import numpy as np

                    overlay_bgr, _valid = blend_rgb_depth(
                        rgb_bgr,
                        depth_raw,
                        depth_scale,
                        cv2=cv2,
                        np=np,
                    )
                except ValueError as exc:
                    self._overlay_view.setText(str(exc))
                else:
                    self._set_preview_pixmap(
                        self._overlay_view,
                        self._array_pixmap(overlay_bgr),
                    )

        video_bgr = self._read_capture_frame(
            self._video_capture,
            frame_index,
        )
        if video_bgr is None:
            self._video_view.setText("没有 RGB 视频")
        else:
            self._set_preview_pixmap(
                self._video_view,
                self._array_pixmap(video_bgr),
            )

        self._frame_slider.blockSignals(True)
        self._frame_slider.setValue(frame_index)
        self._frame_slider.blockSignals(False)
        self._frame_label.setText(f"{frame_index + 1} / {self._frame_count}")

    def _on_frame_changed(self, frame_index: int) -> None:
        self._show_frame(frame_index)

    def _step_frame(self, offset: int) -> None:
        self._play_timer.stop()
        self._play_button.setText("播放")
        self._show_frame(self._current_frame + offset)

    def _toggle_playback(self) -> None:
        if self._frame_count <= 0:
            return
        if self._play_timer.isActive():
            self._play_timer.stop()
            self._play_button.setText("播放")
        else:
            interval_ms = max(1, round(1000.0 / self._preview_fps))
            self._play_timer.start(interval_ms)
            self._play_button.setText("暂停")

    def _advance_frame(self) -> None:
        if self._current_frame + 1 >= self._frame_count:
            self._play_timer.stop()
            self._play_button.setText("播放")
            return
        self._show_frame(self._current_frame + 1)

    def _build_summary_panel(self) -> QWidget:
        panel = QFrame()
        panel.setObjectName("summaryPanel")
        panel.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        form = QFormLayout(panel)
        form.setContentsMargins(12, 10, 12, 10)

        self._sum_batches = QLabel("0")
        self._sum_bags = QLabel("0")
        self._sum_frames = QLabel("0")
        self._sum_duration = QLabel("0 秒")
        self._sum_success = QLabel("—")
        self._sum_delta = QLabel("—")
        form.addRow("批次数:", self._sum_batches)
        form.addRow("Bag 数:", self._sum_bags)
        form.addRow("总帧数:", self._sum_frames)
        form.addRow("总时长:", self._sum_duration)
        form.addRow("成功率:", self._sum_success)
        form.addRow("平均匹配误差:", self._sum_delta)
        return panel

    # ---- 工具栏动作 ----
    def _on_browse(self) -> None:
        start = self._output_edit.text().strip() or str(Path.home())
        folder = QFileDialog.getExistingDirectory(self, "选择已解析数据输出目录", start)
        if folder:
            self._output_edit.setText(folder)
            self._on_refresh()

    def _on_refresh(self) -> None:
        self._release_preview()
        self._selected_batch = None
        self._selected_bag = None
        self._edit_tags_button.setEnabled(False)
        self._batches = []
        text = self._output_edit.text().strip()
        if not text:
            return
        output_dir = Path(text).expanduser()
        if not output_dir.exists():
            self._detail.setPlainText(f"目录不存在：{output_dir}")
            return

        self._data_loader = DataLoader(output_dir)
        self._batches = self._data_loader.scan_batches()
        self._tree.load_batches(self._batches)
        self._update_summary(self._batches)

        bag_count = sum(len(b.bags) for b in self._batches)
        if bag_count:
            self._detail.setPlainText(
                f"已加载 {len(self._batches)} 个批次、{bag_count} 个 Bag。\n目录：{output_dir}\n"
                "请在左侧选择一个 Bag 查看 RGB/Depth。"
            )
        else:
            self._detail.setPlainText(f"没有找到 manifest.json：{output_dir}")

    # ---- 详情更新 ----
    def _on_batch_selected(self, batch: BatchItem) -> None:
        self._selected_batch = batch
        self._selected_bag = None
        self._edit_tags_button.setEnabled(bool(batch.bags))
        self._release_preview()
        self._rgb_view.setText("选择批次中的一个 Bag 预览")
        self._overlay_view.setText("选择批次中的一个 Bag 预览")
        self._video_view.setText("选择批次中的一个 Bag 预览")
        summary = batch.get_summary()
        rows = [
            ("批次 ID", batch.batch_id),
            ("门店", batch.store_name or "—"),
            ("工位 / 位置", batch.location_code or "—"),
            ("操作人", batch.operator or "—"),
            ("人工号", batch.operator_id or "—"),
            ("采集日期", batch.collection_date or "—"),
            ("硬盘 / 设备组", batch.device_group_id or "—"),
            ("备注", batch.notes or "—"),
            ("Bag 数", str(summary.total_bags)),
            ("总帧数", StatisticsCalculator.format_frames(summary.total_frames)),
            ("总时长", StatisticsCalculator.format_duration(summary.total_duration_ms)),
            ("成功率", f"{summary.success_rate:.1f}%"),
            ("匹配误差 median", f"{summary.avg_delta_us:.1f} µs"),
            ("匹配误差 P95", f"{summary.p95_delta_us:.1f} µs"),
            ("匹配误差 P99", f"{summary.p99_delta_us:.1f} µs"),
            ("平均帧率", f"{summary.avg_fps:.2f} fps"),
        ]
        self._detail.setHtml(self._render_table(batch.batch_id, rows))

    def _on_bag_selected(self, bag: BagItem) -> None:
        self._selected_batch = None
        self._selected_bag = bag
        self._edit_tags_button.setEnabled(bag.manifest is not None)
        title = Path(bag.input_bag).stem if bag.input_bag else "bag"

        if bag.manifest is None:
            self._release_preview()
            self._detail.setPlainText(f"{title}\n（无 manifest）")
            self._rgb_view.setText("无 manifest")
            self._overlay_view.setText("无 manifest")
            self._video_view.setText("无 manifest")
            return

        m = bag.manifest
        delta = m.match_delta_stats

        csv_meta = None
        if self._data_loader is not None:
            csv_meta = self._data_loader.get_csv_metadata(bag.output_dir)

        info = m.batch_info
        tag_rows = [
            ("批次 ID", info.batch_id),
            ("门店", info.store_name or "—"),
            ("工位 / 位置", info.location_code or "—"),
            ("操作人", info.operator or "—"),
            ("人工号", info.operator_id or "—"),
            ("采集日期", info.collection_date or "—"),
            ("硬盘 / 设备组", info.device_group_id or "—"),
            ("备注", info.notes or "—"),
        ] if info else []
        rows = tag_rows + [
            ("状态", m.status),
            ("输入文件", m.input_bag),
            ("输出目录", m.output_dir),
            ("匹配帧数", f"{m.matched_frames:,}"),
            ("拒绝帧集", f"{m.rejected_framesets:,}"),
            ("时长", StatisticsCalculator.format_duration(m.duration_ms)),
            ("平均帧率", f"{m.get_frame_rate():.2f} fps"),
            ("成功率", f"{m.get_success_rate():.1f}%"),
            ("RGB 分辨率", f"{m.rgb_size[0]} × {m.rgb_size[1]}"),
            ("Depth 分辨率", f"{m.depth_size[0]} × {m.depth_size[1]}"),
            ("Depth scale", f"{m.depth_scale_mm_min}–{m.depth_scale_mm_max} mm"),
            ("Depth 分块数", str(len(m.depth_chunks))),
            ("匹配误差 median", f"{delta.median:.1f} µs"),
            ("匹配误差 P95", f"{delta.p95:.1f} µs"),
            ("匹配误差 P99", f"{delta.p99:.1f} µs"),
            ("匹配误差 max", f"{delta.max} µs"),
            ("超阈值帧数", str(delta.exceeded_count)),
            ("标定状态", m.calibration_status),
            ("设备序列号", m.device_serial or "—"),
            ("RGB JPEG", "✓" if m.has_rgb_images else "✗"),
            ("Aligned Depth NPZ", "✓" if m.has_aligned_depth else "✗"),
            ("RGB 视频", "✓" if m.has_rgb_video else "✗"),
            (
                "动态 D2C 叠加",
                "✓" if m.has_rgb_images and m.has_aligned_depth else "✗",
            ),
        ]
        if csv_meta:
            rows.append(("CSV 行数", f"{csv_meta.get('row_count', 0):,}"))
            rows.append(("CSV 列数", str(csv_meta.get("column_count", 0))))

        self._detail.setHtml(self._render_table(title, rows))
        self._load_preview(bag.output_dir)

    def _selected_tag_targets(self) -> tuple[BagItem | None, list[BagItem], bool]:
        """返回标签编辑的源 Bag、同批次 Bag 和是否强制批量应用。"""
        if self._selected_batch is not None:
            bags = list(self._selected_batch.bags)
            return (bags[0] if bags else None), bags, True
        if self._selected_bag is None:
            return None, [], False
        for batch in self._batches:
            if any(bag.output_dir == self._selected_bag.output_dir for bag in batch.bags):
                return self._selected_bag, list(batch.bags), False
        return self._selected_bag, [self._selected_bag], False

    def _on_edit_tags(self) -> None:
        if self._data_loader is None:
            return
        source, batch_bags, force_all = self._selected_tag_targets()
        if source is None or source.manifest is None:
            QMessageBox.warning(self, "无法修改", "请先选择一个带 manifest 的 Bag 或批次。")
            return

        info = source.manifest.batch_info
        tags = {
            "store_name": info.store_name if info else "",
            "location_code": info.location_code if info else "",
            "operator": info.operator if info else "",
            "operator_id": info.operator_id if info else "",
            "collection_date": info.collection_date if info else "",
            "device_group_id": info.device_group_id if info else "",
            "notes": info.notes if info else "",
        }
        dialog = TagEditorDialog(
            info.batch_id if info else "",
            tags,
            target_count=len(batch_bags),
            force_all=force_all,
            parent=self,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return

        targets = batch_bags if force_all or dialog.apply_to_batch() else [source]
        selected_output = source.output_dir.resolve()
        try:
            for bag in targets:
                self._data_loader.update_manifest_tags(
                    bag.output_dir,
                    dialog.batch_id(),
                    dialog.metadata_tags(),
                )
        except (OSError, ValueError) as exc:
            QMessageBox.critical(self, "保存失败", str(exc))
            return

        self._on_refresh()
        refreshed_bag = next(
            (
                bag
                for batch in self._batches
                for bag in batch.bags
                if bag.output_dir.resolve() == selected_output
            ),
            None,
        )
        if refreshed_bag is not None:
            self._on_bag_selected(refreshed_bag)
        QMessageBox.information(
            self,
            "标签已保存",
            f"已更新 {len(targets)} 个 manifest。\n原版本保存在各目录的 manifest.json.bak。",
        )

    # ---- 汇总 ----
    def _update_summary(self, batches: list[BatchItem]) -> None:
        total_bags = sum(len(b.bags) for b in batches)
        total_frames = sum(b.total_frames for b in batches)
        total_duration_ms = sum(b.total_duration_ms for b in batches)
        succeeded = sum(
            1 for b in batches for bag in b.bags if bag.status == "succeeded"
        )
        delta_medians = [
            bag.manifest.match_delta_stats.median
            for b in batches
            for bag in b.bags
            if bag.manifest is not None
        ]
        avg_delta = sum(delta_medians) / len(delta_medians) if delta_medians else 0.0

        self._sum_batches.setText(str(len(batches)))
        self._sum_bags.setText(str(total_bags))
        self._sum_frames.setText(StatisticsCalculator.format_frames(total_frames))
        self._sum_duration.setText(StatisticsCalculator.format_duration(total_duration_ms))
        self._sum_success.setText(
            f"{succeeded / total_bags * 100:.1f}%" if total_bags else "—"
        )
        self._sum_delta.setText(f"{avg_delta:.1f} µs" if delta_medians else "—")

    def closeEvent(self, event) -> None:
        self._release_preview()
        super().closeEvent(event)

    @staticmethod
    def _render_table(title: str, rows: list[tuple[str, str]]) -> str:
        """渲染键值对为简单的 HTML 表格。"""
        body = "".join(
            f"<tr><td style='color:#66717f;padding:3px 14px 3px 0;white-space:nowrap;'>{escape(str(k))}</td>"
            f"<td style='padding:3px 0;'>{escape(str(v))}</td></tr>"
            for k, v in rows
        )
        return (
            f"<h3 style='color:#14233b;margin:0 0 8px 0;'>{escape(title)}</h3>"
            f"<table>{body}</table>"
        )
