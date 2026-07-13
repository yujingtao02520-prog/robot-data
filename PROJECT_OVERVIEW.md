# 项目说明报告

> 本文档描述「机器人 RGB-D 数据处理 Pipeline」的**当前状态**：它是什么、能做什么、怎么组织、核心算法如何工作、数据契约长什么样、以及与最终目标的差距。
>
> 战略与后续路线图见 `ROBOT_DATA_PIPELINE_PLAN.md`；如何评估输出数据质量见 `EVALUATION_GUIDE.md`。

---

## 1. 一句话定位

把 Orbbec 相机录制的 `.bag` 文件，**无损且带真实时间戳地**解码成可训练的 RGB-D 数据：RGB 视频、原始 `uint16` Depth、逐帧 RGB/Depth 时间匹配表、标定信息和质量报告。

## 2. 目标与范围

项目最终要建设一套完整、可复现、可验证的机器人多模态数据处理 Pipeline，完整保留：

- 第三视角 RGB、原始数值 Depth、相机 IMU；
- 机器人关节 / TCP / 夹爪状态、控制器 Action、数据手套状态；
- 各数据流的原始时间戳、帧号、时钟来源；
- 相机内参、相机内部外参、相机与机器人之间的外参；
- Episode 边界、任务标签、成功状态和质量检查结果。

最终产物需支持同步回放、问题定位、3D 几何处理、模仿学习（Diffusion Policy / ACT / VLA），以及 LeRobot / RLDS 等训练格式。

**当前 MVP 只闭环了相机侧**：`.bag → RGB + raw Depth + 匹配表 + 标定 + 报告`。Robot / Glove / IMU 导出、Episode 切分、训练格式导出尚未实现（详见 §10）。

## 3. 当前能力（MVP）

下表用项目自带的样例数据（`original data/camera_glove_recording_20260709_145702/`，6 个连续 Bag 切片，共约 10.1 GB）实际跑出的结果作为佐证：

| 能力 | 状态 | 实测结果 |
| --- | --- | --- |
| 单次回放同步提取 RGB + Depth | ✅ | 5/6 bag 成功，平均 ~2890 帧/袋 |
| RGB 视频导出 (`rgb.mp4`) | ✅ | 1920×1080 |
| 原始 Depth 无损分块 (`depth/*.npz`) | ✅ | 640×576 `uint16`，逐帧 `depth_scale` |
| Depth 伪彩预览 (`depth_preview.mp4`) | ✅ | JET colormap，范围 20–5000 mm |
| 逐帧时间匹配表 (`rgb_depth_matches.csv`) | ✅ | 12 列，含双方时间戳与 `delta_us` |
| 完整 manifest 与质量统计 (`manifest.json`) | ✅ | 含 `match_delta_us` 的 median/p95/p99/max |
| 标定完整性检查 | ⚠️ | 当前标定 `incomplete`（Depth→Color 旋转矩阵缺失） |
| IMU (Accel/Gyro) 导出 | ❌ | 未实现 |
| 多 Bag 连续时间轴拼接 | ❌ | 未实现 |
| Robot / Glove 接入 | ❌ | 未实现 |
| Episode 切分 / 训练格式导出 | ❌ | 未实现 |

样例 bag 的关键指标（作为后续评估的基线）：

| bag | 状态 | 匹配帧数 | 时长 (s) | 实际 FPS | delta 中位数 (µs) | 标定 |
| --- | --- | ---: | ---: | ---: | ---: | --- |
| camera_1_rgb_depth_001 | succeeded | 2915 | ~121 | ~24.1 | ~1034 | incomplete |
| camera_1_rgb_depth_002 | succeeded | 2888 | 121.053 | 23.86 | 1034 | incomplete |
| camera_1_rgb_depth_003 | succeeded | 2860 | ~121 | ~23.6 | ~1034 | incomplete |
| camera_1_rgb_depth_004 | succeeded | 2931 | ~121 | ~24.2 | ~1034 | incomplete |
| camera_1_rgb_depth_005 | succeeded | 2890 | ~121 | ~23.9 | ~1034 | incomplete |
| camera_1_rgb_depth_006 | **failed** | — | — | — | — | — |

> 注：名义 `default_fps=30`，但实际约 24 FPS——说明存在丢帧或采集本身非 30 FPS。这一点评估时必须关注（见 `EVALUATION_GUIDE.md`）。

## 4. 系统架构与数据流

```mermaid
flowchart LR
    B[".bag + _intrinsics.json"] --> EX["program.extractor<br/>extract_bag()"]
    EX --> R["rgb.mp4"]
    EX --> D["depth/*.npz<br/>(raw uint16)"]
    EX --> P["depth_preview.mp4"]
    EX --> C["rgb_depth_matches.csv"]
    EX --> M["manifest.json"]
    BC["program.batch_config<br/>BatchConfig"] -.元数据.-> M
    NE["program.naming_engine<br/>NamingEngine"] -.命名解析.-> EX
    GUI["program.gui<br/>MainWindow"] --> EX
    CLI["program.__main__"] --> EX
    M --> DA["program.data_analysis<br/>DataLoader / 统计"]
    DA --> DV["program.gui.data_viewer<br/>DataViewerPage"]
```

关键约束（来自 `ROBOT_DATA_PIPELINE_PLAN.md` §5.1）：

- `program/` 是正式、持续维护的代码；`tools/orbbec_loader/` 是参考工具与 SDK 运行时；
- **正式代码不依赖 GUI 也能运行**：GUI 和 CLI 调用同一套 `extract_bag` 业务接口，不存在两套处理逻辑；
- GUI 不在界面层实现算法，只调用 `program` 的业务接口。

## 5. 代码结构

```text
program/
├── __main__.py              # CLI 入口（extract / gui 子命令）
├── extractor.py             # 【核心】Bag 解码与 RGB-D 匹配
├── batch_config.py          # 批次元数据 / 命名规则 / 提取选项 / 批次索引（dataclass）
├── naming_engine.py         # 文件名解析与输出名生成（模板 + 自定义正则）
├── data_analysis/           # 已解析数据的加载、解析、统计（后端）
│   ├── manifest_parser.py   #   manifest.json → BagManifest 数据模型
│   ├── data_loader.py       #   三级缓存加载器（manifest / CSV 元数据 / CSV 数据）
│   └── statistics.py        #   批次汇总统计
└── gui/
    ├── main_window.py       # 主窗口（QTabWidget：数据解析 / 数据查看）
    ├── batch_config_dialog.py  # 批次配置对话框（元数据 / 命名 / 提取选项三标签）
    └── data_viewer/         # 数据查看器
        ├── batch_tree_widget.py  # 批次 → bag 树
        └── viewer_page.py        # 工具栏 + 树 + 详情面板 + 汇总统计
```

| 模块 | 职责 | 关键导出 |
| --- | --- | --- |
| `extractor.py` | 解码、匹配、写产物、生成 manifest | `extract_bag`, `extract_many`, `ExtractOptions`, `find_intrinsics_file` |
| `batch_config.py` | 批次配置数据模型与序列化 | `BatchConfig`, `BatchMetadata`, `ExtractionOptions`, `NamingRule`, `BatchIndex` |
| `naming_engine.py` | 文件名 → 结构化字段；生成规范输出名 | `NamingEngine`, `NamingTemplate`, `ParsedBagName` |
| `data_analysis` | 只读分析已解析产物，不重算 | `DataLoader`, `BagManifest`, `StatisticsCalculator` |
| `gui` | 人机界面；耗时解析放入 `QThread` | `MainWindow`, `run_gui`, `DataViewerPage` |

## 6. 核心算法说明

### 6.1 RGB-D 时间匹配（`extractor.py`）

1. 用 Orbbec SDK 的 `Pipeline` + `PlaybackDevice` 回放 bag；
2. 通过 `OB_FRAME_AGGREGATE_OUTPUT_ALL_TYPE_FRAME_REQUIRE` 聚合模式，让 SDK **在一次 `wait_for_frames` 中同时返回同一时刻的 Color + Depth**（这是匹配的关键，由 SDK 保证帧对齐，而非事后按时间戳查找最近邻）；
3. 对每个聚合 frameset：
   - 记录 `rgb_ts = color.get_timestamp_us()`、`depth_ts = depth.get_timestamp_us()`；
   - 计算 `delta_us = depth_ts - rgb_ts`；
   - 判定 `match_status = "matched"` 若 `abs(delta_us) <= max_match_delta_ms * 1000`，否则 `"delta_exceeded"`（默认阈值 50 ms）。
4. 缺 Color 或 Depth 的 frameset 计入 `rejected_framesets`，不写行。

> 实测 delta_us 中位数约 1034 µs（≈1 ms）、最大约 1054 µs——远小于一个 30 FPS 帧周期（33.3 ms），说明 SDK 聚合配对质量很高，且存在一个稳定的 ~1 ms 系统偏移。

### 6.2 时间戳保留

每帧同时保留两个时钟域：

- **设备时间戳** `get_timestamp_us()`：相机内部时钟，用于多帧相对关系与同步；
- **系统时间戳** `get_system_timestamp_us()`：主机侧时间，用于跨设备对齐（当前未与 Robot/Glove 联用，但已留好接口）。

均带降级路径（优先 `_us` 方法，失败则用 `_timestamp() * 1000`）。

### 6.3 Depth 无损存储（`_write_depth_chunk`）

- 原始 `uint16` 数组直接 `np.stack` 后 `np.savez_compressed` 为 `depth_XXXXX.npz`，含 `depth_raw`、`frame_index`、`timestamp_us`；
- 默认 120 帧/块（可配），**先写 `.tmp.npz` 再原子 `replace`**，避免写中途崩溃留下「看似成功」的半成品；
- 逐帧 `depth_scale`（mm/单位）写入 CSV，真实值恒为 1.0 mm；
- Depth 预览视频仅是可再生的派生产物，不可代替 raw Depth。

### 6.4 标定完整性检查（`inspect_intrinsics`）

读取与 bag 同名的 `*_intrinsics.json`，检查：

- RGB 内参矩阵 `camera_matrix`；
- Depth 内参矩阵 `camera_matrix`；
- Depth→Color 外参：`rotation_row_major`（长度须为 9 或 3）与 `translation_mm`（长度须为 3）。

任一缺失则 `status="incomplete"` 并附 `warnings`。**当前样例即 incomplete（旋转矩阵缺失）**——这意味着 Depth 无法可靠投影到 RGB 像素，空间对齐结果只能标记为 `calibration_incomplete`，不能当作正式 aligned Depth（见 PLAN §11.4）。

### 6.5 manifest 与失败语义

- 成功：`status="succeeded"`，写完整字段（帧数、时长、`match_delta_us` 统计、`outputs`、`options`、`calibration`、可选 `batch_info`）；
- 失败/取消：`status="failed"` / `"cancelled"`，写 `error` + `frames_written` + `options` + `calibration`，**不写** `matched_frames` 等成功字段（解析端据此区分）；
- `match_delta_us` 统计基于 `abs(delta_us)` 的 median/p95/p99/max 与 `exceeded_count`。

## 7. 数据契约

### 7.1 输出目录布局

```text
<output_root>/<bag_stem>/
├── manifest.json              # 结构化结果与质量统计
├── rgb_depth_matches.csv      # 逐帧匹配表
├── rgb.mp4                    # RGB 视频（可关）
├── depth_preview.mp4          # Depth 伪彩预览（可关）
├── camera_intrinsics.json     # 标定副本
└── depth/
    ├── depth_00000.npz        # raw uint16 + frame_index + timestamp_us
    └── ...
```

### 7.2 `rgb_depth_matches.csv`（12 列）

| 列 | 含义 | 实测样例 |
| --- | --- | --- |
| `frame_index` | 解析器内的连续序号 | 0,1,2,… |
| `rgb_frame_number` / `depth_frame_number` | SDK 帧号 | 19905 / 19897 |
| `rgb_timestamp_us` / `depth_timestamp_us` | 设备时间戳 (µs) | 669920215 / 669921248 |
| `delta_us` | `depth_ts − rgb_ts` | 1033 |
| `rgb_system_timestamp_us` / `depth_system_timestamp_us` | 系统时间戳 (µs) | 1783580344166463 / …60766 |
| `depth_scale_mm` | 该帧 Depth 单位 (mm) | 1.0 |
| `match_status` | `matched` / `delta_exceeded` | matched |
| `depth_chunk` / `depth_chunk_offset` | Depth 数据块定位 | depth_00000.npz / 0 |

### 7.3 `manifest.json` schema（`robot_data.rgbd_extract.v1`）

顶层字段：`schema, status, input_bag, output_dir, duration_ms, elapsed_seconds, matched_frames, rejected_framesets, rgb_size, depth_size, depth_chunks, depth_scale_mm_min/max, match_delta_us{median,p95,p99,max,exceeded_count}, outputs, options, calibration, batch_info?`。

`batch_info`（可选）：`batch_id` + `metadata_tags{store_name, location_code, operator, collection_date, device_group_id}`，由 `BatchConfig` 在解析时注入。

## 8. 运行方式

### GUI

```bash
conda activate "$(pwd)/.conda-env"
python -m program gui
```

主窗口两个标签页：

- **数据解析**：选 bag/文件夹 → 批次配置（元数据 / 命名规则 / 提取选项）→ 开始解析；解析在 `QThread` 中运行，支持取消与进度；
- **数据查看**：选择已解析输出目录 → 批次→bag 树 → 选中 bag 显示 manifest 详情与匹配误差统计，底部显示全局汇总。

### CLI

```bash
# 解析单个或多个 bag
python -m program extract INPUT.bag --output "out put"

# 批量解析一个目录
python -m program extract folder/*.bag --output "out put"

# 快速冒烟测试（前 60 帧）
python -m program extract INPUT.bag --output "intermediate/smoke" --max-frames 60
```

CLI 参数：`--depth-chunk-frames`、`--max-match-delta-ms`、`--max-frames`、`--no-rgb-video`、`--no-depth-preview`。

## 9. 当前状态与已知问题

1. **`camera_1_rgb_depth_006` 解析失败**：`status=failed`，无帧数、无视频、无 depth 目录。需要排查（bag 损坏？SDK 回放错误？）并补跑。
2. **标定 `incomplete`**：Depth→Color 旋转矩阵缺失，无法做可靠的 Depth→RGB 空间投影。需从 bag/SDK 重新读取完整外参。
3. **测试覆盖薄弱**：`tests/test_extractor.py` 仅测 `output_directory_for_bag` 与默认 options 的基本断言，未覆盖匹配、时间戳单调性、Depth 解码、manifest 解析等关键路径。
4. **实际 ~24 FPS 而非名义 30**：需在评估中明确采样率，固定 FPS 视频不能代表真实时间关系。
5. **`program/gui/main_window.py.orig`**：编辑器合并残留（未追踪、已被 ignore），无害但可清理。

## 10. 与完整 Pipeline 的差距

对照 `ROBOT_DATA_PIPELINE_PLAN.md` 的阶段：

| Phase | 目标 | 当前进度 |
| --- | --- | --- |
| Phase 0 | 规范冻结与样例审计 | 部分（manifest schema 已落地，审计报告未输出） |
| Phase 1 | 训练级 Orbbec Extractor MVP | **基本完成**（RGB/Depth/匹配/标定检查/报告已通），缺 IMU、Zarr、目录批处理索引 |
| Phase 2 | 切片拼接与 Camera 内部同步 | 未开始（当前每个 bag 独立，无跨切片连续时间轴） |
| Phase 3 | 标定与 3D 验证 | 未开始（外参缺失，无 aligned Depth / 点云） |
| Phase 4 | 接入 Robot 与 Glove | 未开始 |
| Phase 5 | Episode、QA 与训练格式 | 未开始 |

**下一步优先级（P0）**：补跑失败 bag、补全 Depth→Color 外参、把 IMU (Accel/Gyro) 纳入同一次回放、为关键路径补单元/集成测试。
