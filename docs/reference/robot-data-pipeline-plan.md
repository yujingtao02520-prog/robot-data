# 机器人数据处理 Pipeline：框架与后续工作计划

## 1. 目标与范围

本文档用于指导当前项目从“Orbbec Bag 可视化导出工具”逐步建设为一套完整、可复现、可验证、可扩展的机器人多模态数据处理 Pipeline。

Pipeline 不应只完成 `.bag → MP4`，而应完整保留并组织：

- 第三视角 RGB、原始数值 Depth、相机 IMU；
- 机器人关节、TCP、夹爪等观测状态；
- 控制器实际接收或执行的 Action；
- 数据手套或其他遥操作设备状态；
- 各数据流的原始时间戳、帧号与时钟来源；
- 相机内参、相机内部外参、相机与机器人之间的外参；
- Episode 边界、任务标签、成功状态和质量检查结果。

最终产物应支持同步回放、问题定位、3D 几何处理、模仿学习、Diffusion Policy、ACT、VLA，以及 LeRobot、RLDS 或自定义训练格式。

---

## 2. 当前状态与判断

当前样例位于 `original data/camera_glove_recording_20260709_145702/`，由 6 个连续 Bag 切片组成，总量约 10.1 GB。记录配置为：

- 相机：Orbbec Femto Bolt；
- RGB：1920 × 1080；
- Depth：640 × 576；
- 数据流：RGB-D raw + IMU；
- Depth：原始深度；
- 硬件 D2C：未启用。

`tools/orbbec_loader` 已支持 RGB、Depth、左右 IR 的 MP4 导出，并提供 CLI 和 GUI。它适合快速预览，但还不能作为正式训练数据解码器：

1. RGB 和 Depth 分别独立回放 Bag，逐帧对应关系没有被保存；
2. 没有导出设备时间戳、系统时间戳和帧号；
3. Depth 被伪彩色化并编码成有损 MP4，原始数值深度丢失；
4. Bag 中的 Accel 和 Gyro 尚未导出；
5. 固定 FPS 视频无法表达真实丢帧和非均匀采样；
6. 没有生成数据完整性、同步和解码质量报告。

后续应明确区分：

```text
orbbec_loader  = 预览与人工快速检查工具
orbbec_extract = 正式无损多流解码工具
```

当前标定 JSON 还有一个高优先级风险：`depth_to_color_extrinsic.translation_mm` 有值，但旋转矩阵为空。由于记录的是 raw Depth 且硬件 D2C 未启用，仅凭当前 JSON 无法可靠完成 Depth 到 RGB 的投影。应从 Bag/SDK 重新读取完整外参，并检查采集端的元数据写出逻辑。

前两个切片的 `recorded_at` 非常接近，而后续切片约每 121 秒递增。这一字段可能不是可靠的切片起始时刻。切片拼接必须以 Bag 内帧时间戳为主要依据。

---

## 3. 核心设计原则

### 3.1 原始数据不可变

Bag、机器人日志、手套日志和采集元数据只读保存。Pipeline 不覆盖、不重命名、不原地修复原始文件。所有处理产物写入独立版本目录，并记录输入哈希、代码版本、配置版本、SDK 版本和执行状态。

### 3.2 先无损，后派生

正式解码层优先保留原始数值和时间信息。MP4、伪彩 Depth、同步预览和点云都是可重新生成的派生产物。

### 3.3 时间戳是一等数据

每条记录都必须保留原始时间戳和时钟域，禁止仅用数组索引或固定 FPS 推断真实时间。内部建议统一为：

```text
timestamp_ns: int64
clock_domain: device | host_monotonic | unix
```

### 3.4 标定与坐标系显式化

所有内参、畸变、外参都要带 source frame、target frame、方向和单位。统一规定：`T_target_source` 表示将 source 坐标中的点变换到 target 坐标。

### 3.5 Bag 切片不等于 Episode

Bag 切片只是存储边界；Episode 是有任务语义、开始、结束和结果的机器人交互片段。Episode 可以跨 Bag，也可以在一个 Bag 中出现多个。

### 3.6 各阶段独立、幂等、可重跑

解码、时间轴、标定、同步、清洗、切分、导出和验证应是独立 Stage。相同输入和配置重复运行应产生相同结果，并支持断点续跑。

---

## 4. 总体数据流

```mermaid
flowchart LR
    A["原始采集<br/>Bag / Robot / Glove"] --> B["Ingest<br/>登记与完整性检查"]
    B --> C["Decode<br/>无损多流解码"]
    C --> D["Timeline<br/>切片连续时间轴"]
    D --> E["Calibration<br/>内参、外参与坐标树"]
    E --> F["Synchronization<br/>多模态时间同步"]
    F --> G["Cleaning & QA<br/>清洗与质量标记"]
    G --> H["Segmentation<br/>Episode 切分"]
    H --> I["Dataset Build<br/>训练样本构建"]
    I --> J["Validation<br/>数据集验证"]
    J --> K["Release<br/>版本化发布"]
    C --> P["Preview<br/>RGB/Depth 预览"]
    E --> Q["Geometry<br/>对齐深度与点云"]
    F --> R["Replay<br/>同步回放"]
```

### 数据分层

| 层级 | 内容 | 是否可重建 | 修改策略 |
| --- | --- | --- | --- |
| Raw | Bag、Robot、Glove、采集元数据 | 否 | 永不修改 |
| Decoded | RGB、raw Depth、IMU、时间戳 | 是 | 重新生成 |
| Synchronized | 连续时间轴、同步索引、插值状态 | 是 | 重新生成 |
| Episodes | Episode、标签、质量状态 | 是 | 新版本修订 |
| Dataset | LeRobot、RLDS、Zarr 等训练格式 | 是 | 发布新版本 |

---

## 5. 建议项目结构

```text
data-processing/
├── configs/
│   ├── pipeline.yaml
│   ├── synchronization.yaml
│   ├── quality.yaml
│   └── coordinate_frames.yaml
├── schemas/
│   ├── session.schema.json
│   ├── stream.schema.json
│   ├── calibration.schema.json
│   └── episode.schema.json
├── tools/
│   └── orbbec_loader/          # 现有参考工具与 Orbbec SDK 运行时
├── program/                    # 所有正式程序代码
│   ├── __init__.py
│   ├── __main__.py
│   ├── cli.py                  # 无界面批处理入口
│   ├── ingest.py
│   ├── decode.py
│   ├── timeline.py
│   ├── calibrate.py
│   ├── synchronize.py
│   ├── clean.py
│   ├── segment.py
│   ├── export.py
│   ├── validate.py
│   ├── adapters/               # Orbbec、Robot、Glove 数据适配器
│   ├── models/                 # Manifest、Session、Clip 数据模型
│   ├── workers/                # 后台任务和进度/取消控制
│   └── gui/                    # PyQt6 可视化软件
│       ├── main_window.py
│       ├── pages/
│       ├── widgets/
│       └── resources/
├── tests/
├── raw/                        # 原始数据，只读
├── intermediate/               # 解码、同步和临时产物
├── datasets/                   # 训练数据版本
├── reports/                    # QA 报告
└── docs/reference/robot-data-pipeline-plan.md
```

建议提供统一入口：

```bash
robot-data ingest <raw-session-path>
robot-data decode <session-id>
robot-data timeline <session-id>
robot-data calibrate <session-id>
robot-data sync <session-id>
robot-data segment <session-id>
robot-data build <session-id> --format lerobot
robot-data validate <dataset-version>
robot-data run <session-id> --until validate
```

### 5.1 `program/` 与 `tools/` 的边界

- `program/`：所有正式、持续维护的 Pipeline、CLI、数据模型、后台任务和 PyQt6 GUI；
- `tools/`：现有参考程序、设备厂商 SDK、一次性诊断脚本；
- 正式代码不能依赖 GUI 才能运行；
- GUI 和 CLI 必须调用同一套 `program` 业务接口，避免两套处理逻辑产生不同结果；
- 后续确认解码器稳定后，可以从 `tools/orbbec_loader` 复用必要实现，但正式版本落在 `program/adapters/orbbec.py`。

### 5.2 PyQt6 可视化软件规划

“qtpy6”按项目现有依赖理解为 `PyQt6`。如果未来希望兼容 PySide6，可再通过 `QtPy` 抽象层适配；第一版直接使用 PyQt6 可以减少复杂度。

GUI 定位为 Pipeline 控制台和数据复核工具，不在界面类中直接实现解码、同步或筛选算法。

#### 主界面页面

1. **采集台账**：查看和编辑店铺、工位、日期、硬盘、Session 映射；
2. **硬盘导入**：扫描原盘、显示容量/序列号、计算哈希、发现重复文件；
3. **Bag 审计**：展示 stream、时长、帧数、时间戳和标定完整性；
4. **任务队列**：选择 Session，运行 decode、timeline、alignment、filtering、QA；
5. **对齐检查**：查看 RGB/Depth 时间差曲线、叠加图和点云预览；
6. **片段筛选**：播放 clip，展示特征和 reason code，人工设置 keep/review/reject；
7. **质量报告**：汇总店铺、工位、硬盘、Session 的处理状态和异常；
8. **设置**：编辑配置、输出目录、并发数、Depth 范围和阈值版本。

#### GUI 架构约束

```text
PyQt6 View
    ↓ signals / slots
Controller / ViewModel
    ↓ typed service calls
Pipeline Services
    ↓
Storage + Orbbec Adapter + QA
```

- Qt 主线程只负责界面绘制；
- Bag 解码、哈希、视频生成等耗时任务放入 `QThreadPool/QRunnable` 或受控 worker；
- worker 通过 signal 上报阶段、进度、吞吐、warning 和 error；
- 提供安全取消，但不能在写文件中途留下被视为成功的产物；
- 每个任务具有 `queued/running/succeeded/warning/failed/cancelled` 状态；
- GUI 关闭后任务状态仍写入结构化日志，重新打开能够恢复；
- 大图、视频和点云按需加载，避免一次把完整 Session 放入内存；
- 所有人工审核写入独立 annotation 表，不修改自动预测和原始数据。

#### 第一版 GUI 范围

第一版只实现前期闭环所需功能：

```text
台账导入
→ 选择 Bag/Session
→ Audit
→ Decode
→ RGB–Depth 时间匹配
→ 预览对齐
→ Clip 筛选与人工复核
→ 导出 QA 报告
```

Episode 标注、Robot/Glove 同步、训练格式导出可在核心 Pipeline 稳定后增加。优先保证批处理可靠性和结果可追溯，不先追求复杂视觉效果。

#### CLI 与 GUI 等价性

GUI 中每个按钮都应能映射到一条可复现的 CLI 命令，并在任务详情中显示等价命令和冻结配置。例如：

```bash
python -m program audit <session-path>
python -m program decode <session-id>
python -m program align <session-id>
python -m program filter <session-id>
python -m program qa <session-id>
python -m program gui
```

界面发起任务时保存 `command.json` 或 `run_manifest.json`，确保 GUI 操作也能在无界面服务器上复现。

---

## 6. 数据契约

### 6.1 Session manifest

每次采集对应一个 session，至少记录：

- session ID、任务、场景、操作者；
- 所有输入文件的路径、大小和 SHA256；
- 设备型号、序列号、固件和 SDK；
- 各流的配置、切片顺序和主时钟来源；
- Pipeline 与配置版本；
- 处理状态、警告和质量结论。

### 6.2 Stream 通用字段

```text
stream_name
sample_index
timestamp_ns
device_timestamp_ns
system_timestamp_ns
clock_domain
source_file
source_segment_index
frame_number
valid
quality_flags
```

### 6.3 单位约定

- 时间：ns；
- 平移：m；
- Depth：推荐 `uint16` mm，元数据必须声明；
- 角度：rad；
- 角速度：rad/s；
- 加速度：m/s²；
- 四元数：固定并声明 `xyzw` 或 `wxyz`；
- 图像颜色：明确 RGB/BGR；
- 坐标：明确右手系和各轴方向。

Schema 应使用 JSON Schema 或 Pydantic 自动校验，并带 `schema_version` 以支持升级。

---

## 7. 各处理阶段的工作要点

### Stage 0：样例审计与规范冻结

先确认：

- Bag 内真实包含的 stream profile；
- SDK 时间戳接口的单位和时钟域；
- 6 个 Bag 的真实首尾时间戳；
- Accel/Gyro 是否能够完整回放；
- Depth-to-Color 旋转矩阵缺失原因；
- Robot、Glove 日志格式；
- Action 的真实控制语义。

输出一份样例数据审计报告，所有关键字段都应有明确含义、单位和来源。

### Stage 1：Ingest 与完整性登记

工作内容：

1. 扫描一次采集目录；
2. 识别 Bag、相机 JSON、Robot 和 Glove 日志；
3. 解析 camera、stream、segment index；
4. 计算文件大小和 SHA256；
5. 检查切片缺失、重复、空文件或截断；
6. 检查设备序列号、分辨率和配置是否中途变化；
7. 生成 `manifest.json` 和 `ingest_report.json`；
8. 不修改原始文件。

### Stage 2：Orbbec 无损多流解码

在 `program/decode.py` 和 `program/adapters/orbbec.py` 实现正式提取器，一次回放同时提取 Color、Depth、Accel、Gyro，以及可选左右 IR。每条数据同时记录设备时间戳、系统时间戳、帧号、stream profile、来源 Bag 和 segment index。

推荐输出：

```text
intermediate/decoded/<session_id>/camera_1/
├── rgb/
│   ├── video.mp4
│   └── frames.parquet
├── depth/
│   ├── depth.zarr
│   └── frames.parquet
├── imu/
│   ├── accel.parquet
│   └── gyro.parquet
├── calibration.json
└── decode_report.json
```

关键要求：

- RGB 可以压缩，但必须有逐帧时间索引；
- Depth 使用 Zarr 保存原始 `uint16` 数值，不保存成唯一的伪彩 MP4；
- 记录每帧 Depth scale；
- 不用 `frame_index / FPS` 代替时间戳；
- 输出先写临时文件，完成后原子重命名；
- 支持目录批处理、失败恢复和幂等重跑；
- 预览视频是旁路产物，不能代替正式输出。

### Stage 3：多 Bag 连续时间轴

1. 按 camera、stream、segment index 排序；
2. 读取各段首尾设备时间戳；
3. 判断下一段时间戳连续、重置还是回退；
4. 检测边界重复帧、缺失帧和间隙；
5. 构建 session-relative 时间；
6. 同时保留原始时间戳和修正时间戳；
7. 输出切片边界报告。

不能直接依赖文件修改时间、JSON `recorded_at`、`segment_index × 120 秒` 或固定 FPS；这些只能用于辅助检查。

### Stage 4：标定与坐标树

至少定义：

```text
world
robot_base
robot_end_effector
tool
camera_color
camera_depth
camera_imu
```

核心任务：

- 从 Bag/SDK 读取完整 RGB、Depth 内参与畸变；
- 读取完整 Depth-to-Color 旋转和平移；
- 验证 RGB-D 投影误差；
- 标定固定第三视角相机到 robot base 的外参；
- 保存标定日期、方法、设备序列号和误差；
- 自动检查旋转正交性、行列式、单位和变换方向。

固定相机至少需要维护：

```text
T_camera_color_camera_depth
T_robot_base_camera_color
T_robot_base_robot_end_effector(t)
T_robot_end_effector_tool
```

### Stage 5：多模态时间同步

建议先构建同步索引，不要立刻复制和重采样所有数据：

```text
rgb_frame_index
rgb_timestamp_ns
nearest_depth_index
depth_delta_us
robot_left_index
robot_right_index
robot_interp_alpha
nearest_glove_index
glove_delta_us
sync_valid
sync_quality_flags
```

推荐方法：

| 数据类型 | 同步方式 |
| --- | --- |
| RGB ↔ Depth | 最近邻或硬件对应帧，限制最大误差 |
| Joint/TCP 数值 | 线性插值 |
| 四元数 | SLERP |
| 按钮/夹爪开关 | 前值保持 |
| Action | 按控制语义选择区间归属或前值保持 |
| IMU | 保留高频原始流，需要时按图像窗口聚合 |

必须区分硬件同步、同主机软件同步、跨主机时钟同步和离线相关性校正。每个匹配结果都要保存时间差与有效标记。

### Stage 6：Depth 与几何处理

长期保留：

```text
depth_raw
depth_valid_mask
depth_aligned_to_rgb
```

可配置派生处理包括范围裁剪、无效值、孤立点、飞点、空洞、时间滤波、去畸变、RGB 对齐、点云以及变换到 robot base/world。任何滤波结果都不能覆盖 `depth_raw`。

### Stage 7：数据清洗与 QA

每个 session、stream 和 episode 应自动统计：

- 时间戳单调性、实际采样率和间隔分布；
- 丢帧、重复帧、切片边界时间间隙；
- RGB–Depth、Camera–Robot、Camera–Glove 时间差；
- RGB 黑屏、冻结、曝光和模糊；
- Depth 有效率、全零帧、空洞和跳变；
- Robot/Glove 的 NaN、越界、速度突变和状态冻结；
- Action 与 observation 的时间关系。

阈值配置示例：

```yaml
sync:
  max_rgb_depth_delta_ms: 20
  max_camera_robot_delta_ms: 10
quality:
  max_dropped_frame_ratio: 0.01
  min_depth_valid_ratio: 0.30
episode:
  min_duration_seconds: 2
  max_static_ratio: 0.95
```

质量状态使用：`accepted`、`accepted_with_warnings`、`needs_review`、`rejected`。不合格数据不直接删除，要记录拒绝原因并允许重新处理。

### Stage 8：Episode 切分与标注

Episode 边界来源按优先级选择：

1. 采集端明确 start/stop；
2. 手套按钮、脚踏板或遥操作事件；
3. 机器人任务状态机；
4. 人工标注；
5. 基于运动/静止的自动候选切分。

每个 Episode 至少包含：

```text
episode_id, session_id, task, language_instruction
start_timestamp_ns, end_timestamp_ns
success, termination_reason
operator, scene
quality_status, quality_flags
source_segments
```

Episode 使用时间范围引用 session 数据，最终导出训练格式时再物化，避免跨 Bag Episode 被错误拆分。

### Stage 9：训练样本构建

必须明确：

- `observation_t`：动作执行前可用观测；
- `action_t`：控制器实际接收或执行的动作；
- `observation_t+1`：动作后的观测。

先确认 Action 是目标关节、关节速度、TCP 增量、绝对位姿、力矩、遥操作原始输入，还是控制器实际目标。不能默认把当前 Robot state 当作 Action。

建议先建立内部 canonical dataset，再适配 LeRobot、RLDS、Zarr/Parquet 或训练代码专用格式，避免处理逻辑与某一种训练框架耦合。

### Stage 10：验证与版本发布

发布前检查：

- Schema 全部通过；
- Episode 数量、帧数和时间范围合理；
- 时间戳单调；
- observation/action shape、dtype 和单位一致；
- action 没有明显错位；
- train/validation/test 没有 session 泄漏；
- 标定和坐标系齐全；
- 自动 QA 通过；
- 随机同步回放通过人工检查；
- 任意样本可追溯到原始文件和处理配置。

每个数据集版本包含：

```text
dataset_manifest.json
processing_config.yaml
quality_summary.json
episode_index.parquet
CHANGELOG.md
```

---

## 8. 推荐存储格式

| 数据 | 推荐格式 | 说明 |
| --- | --- | --- |
| RGB | MP4 + Parquet 帧索引 | 兼顾存储与真实时间关系 |
| raw Depth | Zarr `uint16` | 数值无损、压缩、分块、随机访问 |
| IMU | Parquet | 适合高频时序数据 |
| Robot/Action | Parquet | 字段清晰、便于同步和检查 |
| 标定 | JSON | 可读、可验证、可版本化 |
| Episode 索引 | Parquet | 方便筛选和统计 |
| 配置 | YAML | 便于维护 |
| QA | JSON + HTML | 机器判定与人工浏览兼顾 |
| 点云 | 按需 PLY/PCD/Zarr | 不默认长期保存所有帧点云 |

不建议将伪彩 Depth MP4 作为唯一 Depth，不建议仅靠文件名表达时间关系，也不建议强制重采样后丢弃原始时间戳。

---

## 9. 配置、日志与可复现性

所有影响结果的参数必须进入配置：Depth 单位和范围、编码方式、Zarr chunk、同步参考流、最大误差、插值方法、过滤参数、Episode 规则、QA 阈值、Dataset 目标频率和导出 dtype。

每次运行保存冻结后的完整配置。每个 Stage 记录：

```text
stage_name, stage_version
input_manifest_hash, config_hash
started_at, finished_at, status
outputs, warnings, errors, metrics
```

日志应同时支持终端输出和 JSON 结构化记录，批处理时能汇总成功、警告、失败与跳过数量。

---

## 10. 测试策略

### 单元测试

- 时间戳单位转换和连续性；
- Bag 边界拼接；
- 最近邻、线性插值和 SLERP；
- 坐标变换方向；
- Depth scale；
- Schema；
- Episode 时间窗口裁剪。

### 集成测试

准备一个短 Bag fixture，端到端运行：

```text
ingest → decode → timeline → sync → validate
```

验证帧数、首尾时间戳、Depth 数值、IMU 样本和报告。

### 回归测试

固定短样例的各流帧数、关键帧哈希、Depth 统计、同步误差和重投影误差。SDK、解码器或过滤算法修改后自动对比，防止数据含义悄然变化。

---

## 11. 前期 Pipeline 强化方案

当前阶段先不接 Robot 和 Glove，集中跑通相机侧闭环：

```text
Bag 审计 → 多流无损解码 → 连续时间轴
→ RGB–Depth 时间对齐 → Depth–RGB 空间对齐
→ 短窗口切分 → 无效片段筛选 → QA 与人工抽检
```

前期最终产物应是带时间范围、质量状态和原因的 `clips.parquet`，不是一批失去原始时间关系的小视频。

### 11.1 Bag 审计与多流解码

正式批处理前先轻量扫描每个 Bag，记录真实时长、设备序列号、stream profiles、分辨率、格式、FPS、首尾时间戳、帧数、Depth scale、标定完整性和回放错误。

必须确认 Color、Depth、Accel、Gyro 是否真实存在，以及切片间时间戳是否连续。审计失败只标记 `needs_review`，不删除文件。

正式解码应在同一个 Playback/Pipeline 会话中读取 Color、Depth、Accel、Gyro。每帧至少保存：

```text
frame_index, frame_number
device_timestamp_ns, system_timestamp_ns
source_bag, segment_index
width, height, format, valid
```

解码后立即验证时间戳单调性、帧号、帧数、Depth shape/dtype/scale。生成 MP4 不能作为正式解码成功的唯一标准。

### 11.2 多 Bag 连续时间轴

逐 stream 判断边界：

- 时间戳天然连续：直接使用设备时间；
- 每段重置：计算 segment offset，并记录修正原因；
- 边界重叠：用时间戳和图像指纹识别，只在逻辑索引去重；
- 边界缺口：保留真实 gap，禁止伪造图像填补。

同时保存 `raw_timestamp_ns`、`session_timestamp_ns`、`timestamp_correction_ns` 和 `correction_reason`。

offset 优先依据连续 host monotonic 时间、采集事件和边界图像关系，最后才使用上一段实际时长。不能直接使用 `segment_index × 120 秒`。

### 11.3 RGB–Depth 时间对齐

时间对齐和空间对齐分开。先以 RGB 为主时间轴，为每张 RGB 查找最近的 Depth：

```text
j = argmin |t_depth[j] - t_rgb[i]|
delta_us = (t_depth[j] - t_rgb[i]) / 1000
```

输出双方 index、时间戳、`delta_us` 和匹配状态。先统计 delta 的 median、P95、P99 及时间序列，检查固定偏移、周期锯齿、长期漂移和 Bag 边界跳变。若存在稳定固定偏移，可用 median delta 做候选修正，再重新匹配。

初始保守配置：

```yaml
rgb_depth_alignment:
  estimate_constant_offset: true
  warning_delta_ms: 20
  reject_delta_ms: 50
  one_to_one_matching: true
```

若两路约 30 FPS，一个帧周期约 33.3 ms；绝大多数误差应明显小于该值。出现漂移时不能只放宽阈值。默认使用单调一对一匹配，避免多张 RGB 重复引用同一 Depth。

验收指标包括匹配覆盖率、绝对误差 median/P95/P99/max、未匹配率、重复匹配率和 Bag 边界误差。

### 11.4 Depth–RGB 空间对齐

时间匹配通过后：

1. 用 Depth 内参把 `(u, v, z)` 反投影到 Depth 相机坐标；
2. 用完整 `T_color_depth` 变换到 Color 相机坐标；
3. 用 RGB 内参和畸变模型投影到 RGB 像素；
4. 用 z-buffer 处理多个点落到同一像素；
5. 输出 aligned Depth 和 valid mask；
6. 永远保留 raw Depth。

当前旋转矩阵缺失时，禁止把结果标记为正式 aligned Depth。可以生成 debug preview，但状态必须是 `calibration_incomplete`。

人工检查应覆盖近、中、远距离，并生成 RGB/Depth 半透明叠加、边缘叠加和着色点云，重点检查桌缘、手臂和物体轮廓。

### 11.5 短窗口候选切分

不要对整个 120 秒 Bag 只给一个标签。先切重叠窗口：

```yaml
clip_proposal:
  window_seconds: 2.0
  stride_seconds: 1.0
  merge_gap_seconds: 1.0
  min_keep_seconds: 2.0
  context_before_seconds: 0.5
  context_after_seconds: 0.5
```

相邻有效窗口合并并保留上下文，避免动作落在窗口边界而被误判。

### 11.6 无意义片段的分级

1. **技术无效**：黑屏、冻结、解码失败、Depth 无效、同步失败、时间戳大 gap，可高置信度自动拒绝。
2. **内容无效**：长期静止、任务区无人/手/机器人、调设备、遮挡、任务前后等待，先标为候选。
3. **任务价值较低**：失败、恢复、重复或微小动作、无动作观测，是否保留取决于训练目标。

采用 `keep / review / reject` 三段式状态。失败和恢复数据可能有训练价值，不能统一视为垃圾。reject 只在索引排除，不物理删除 raw 或 decoded 数据。

### 11.7 前期筛选特征

每个 2 秒窗口计算：

- `motion_score`：降采样灰度帧差或光流；
- `duplicate_frame_ratio`：pHash、SSIM 或像素差；
- `brightness_mean/std`、黑色和饱和像素比例；
- `blur_score`：Laplacian variance；
- `depth_valid_ratio` 与 `depth_motion`；
- `sync_valid_ratio` 与同步误差；
- `task_roi_motion_score` 与 `background_motion_score`。

任务只发生在桌面或工作区时必须使用 ROI，否则背景人员、屏幕和窗帘会制造假运动。前期人工画 2D ROI；完成 robot base 标定后，再将 3D workspace 投影为 ROI。

RGB 与 Depth 联合判断可减少误判：RGB 变化但 Depth 不变可能只是曝光变化；两者均变化更可能是真实运动。人/手/机器人检测器前期只用于 `review` 加权，未验证准确率前不能作为自动删除的唯一依据。

### 11.8 筛选状态机与原因

```text
if technical_invalid: reject
elif long_static and no_task_roi_activity: review_or_reject
elif sync_or_depth_warning: review
else: keep
```

reason code 建议使用：`BLACK_FRAME`、`OVEREXPOSED`、`CAMERA_OCCLUDED`、`RGB_FROZEN`、`DEPTH_INVALID`、`SYNC_FAILED`、`TIMESTAMP_GAP`、`STATIC_SCENE`、`NO_TASK_ROI_ACTIVITY`、`CALIBRATION_INCOMPLETE`、`MANUAL_KEEP`、`MANUAL_REJECT`。

### 11.9 阈值校准与人工复核

从 6 个 Bag 均匀抽取约 100–300 个窗口，人工标注 `keep/review/reject` 和原因；查看特征在三类中的分布；选择优先保证有效片段召回的保守阈值；再用未参与调参的区间验证。

前期目标建议为：有效片段误删率 `< 1%`，技术坏片段召回率 `> 95%`。静止或无交互片段宁可进入 `review`，不要为了提高自动删除率误删精细操作。

最小人工复核工具可先生成 HTML，展示 RGB 短视频、Depth、对齐叠加、motion/depth/sync 曲线、自动状态和原因。优先复核全部 reject、阈值附近窗口、Bag 边界窗口，并随机抽检 keep。

### 11.10 产物与阶段门

```text
intermediate/<session_id>/
├── audit/{bag_inventory.parquet,audit_report.json}
├── decoded/camera_1/...
├── timeline/{rgb_frames.parquet,depth_frames.parquet,timeline_gaps.parquet}
├── alignment/{rgb_depth_matches.parquet,alignment_metrics.json,previews/}
├── clip_proposals/{clips.parquet,features.parquet,previews/}
└── qa/{qa_report.json,report.html}
```

- **Gate 1 可解码**：所有 Bag 可回放或明确标记损坏；
- **Gate 2 时间轴可信**：边界、gap、重复和修正可解释；
- **Gate 3 时间对齐可信**：覆盖率和 P95 达标，无未解释漂移；
- **Gate 4 空间对齐可信**：完整外参存在，多距离检查通过；
- **Gate 5 筛选可信**：有标注验证集，误删率达标，reject 都有原因；
- **Gate 6 闭环完成**：6 个 Bag 全部完成 audit、decode、timeline、alignment、filtering、QA，任意 clip 可追溯。


### 11.11 采集地点、工位、硬盘与命名规范

前期数据来自多个店铺、工位、日期和硬盘。命名规整必须在批量解码前完成，否则后续容易出现来源不清、同名覆盖、训练集泄漏和无法追溯原盘的问题。

#### 当前采集资产概览

根据现有登记表，目前共有：

- 5 个店铺；
- 6 个“店铺 × 工位”采集点；
- 3 个采集日期：2026-07-09、2026-07-10、2026-07-11；
- 12 个已填写的硬盘编号；
- 12 条“采集点 × 日期 × 硬盘”记录。

| 日期 | 硬盘数量 | 硬盘编号 |
| --- | ---: | --- |
| 2026-07-09 | 5 | 1、3、4、5、8 |
| 2026-07-10 | 5 | 6、7、9、12、13 |
| 2026-07-11 | 2 | 11、17 |
| 合计 | 12 | 1、3、4、5、6、7、8、9、11、12、13、17 |

当前采集矩阵：

| 店铺 | 工位 | 2026-07-09 | 2026-07-10 | 2026-07-11 |
| --- | --- | ---: | ---: | ---: |
| 湖嗦 | 配菜工位 | disk_001 | disk_013 | — |
| 湖嗦 | 出餐工位 | disk_004 | disk_006 | — |
| 船歌饺子 | 包饺子工位 | disk_003 | — | — |
| 还湘 | 配菜工位 | disk_005 | disk_012 | disk_011 |
| 霸王茶姬 | 切水果 | — | disk_007 | — |
| 茶百道 | 切水果煮茶 | disk_008 | disk_009 | disk_017 |

表格中的 `—` 只表示台账未填写，应进一步标为 `not_collected`（确认没采集）、`not_applicable`（当天无计划）、`unknown`（暂不确定）或 `missing_disk`（采集过但数据未找到），不能自动解释成“没有数据”。

#### 稳定 ID 与展示名分离

目录和程序字段使用稳定、无空格的 ASCII ID；中文名称作为 display name 保存到注册表。店名文字以后修正时，只改 display name，不批量改路径。

| 类型 | 稳定 ID | 中文展示名 |
| --- | --- | --- |
| store | `store_husuo` | 湖嗦 |
| store | `store_chuange_jiaozi` | 船歌饺子 |
| store | `store_huanxiang` | 还湘 |
| store | `store_bawangchaji` | 霸王茶姬 |
| store | `store_chabaidao` | 茶百道 |
| station | `prep` | 配菜工位 |
| station | `serving` | 出餐工位 |
| station | `dumpling_wrapping` | 包饺子工位 |
| station | `fruit_cutting` | 切水果 |
| station | `fruit_tea` | 切水果煮茶 |

`store_husuo` 的拼写需要确认“湖嗦”是否为正式店名。确认前保持稳定 ID 不变。工位 ID 表示任务语义，唯一采集点使用 `store_id + station_id`，因为多个店可能存在同名工位。

#### ID 层级

```text
store_id   = store_huanxiang
station_id = prep
site_id    = store_huanxiang__prep
disk_id    = disk_005
date       = 2026-07-09
session_id = 20260709_store_huanxiang__prep_disk005_s001
camera_id  = cam01
segment_id = seg001
```

如果同一硬盘同一天包含多次独立开关录制，递增 `s001`、`s002`。Session 对应一次连续采集，不对应整块硬盘或整个日期。

#### 原始归档目录

```text
raw/
└── batch_202607/
    └── store_huanxiang/
        └── prep/
            └── 2026-07-09/
                └── disk_005/
                    └── 20260709_store_huanxiang__prep_disk005_s001/
                        ├── session_manifest.json
                        ├── source_inventory.csv
                        ├── camera/
                        ├── robot/
                        ├── glove/
                        └── notes/
```

物理硬盘标签建议同时写机器 ID 与人工信息：`disk_005 | 2026-07-09 | 还湘-配菜 | batch_202607`。

如果原盘文件名混乱，不要直接在原盘重命名。归档时复制到规范目录，或先建立逻辑映射，并在 `source_inventory.csv` 保留原始相对路径、规范路径、哈希和复制状态。

#### 文件命名规则

```text
cam01_rgbd_seg001.bag
cam01_intrinsics_seg001.json
robot_state.parquet
robot_action.parquet
glove_state.parquet
events.parquet
session_manifest.json
```

命名约束：

- 全部小写 ASCII，使用下划线，不使用空格；
- 日期统一 `YYYY-MM-DD`，紧凑 ID 可使用 `YYYYMMDD`；
- 编号固定宽度：`disk_005`、`cam01`、`seg001`、`s001`；
- 不使用“最终版”“新版”“备份2”等名称；
- 若 Bag 包含 RGB、Depth、IMU，应使用 `rgbd` 或 `multistream`，不能误写为 `rgb`；
- 版本写入 manifest 或数据集版本；
- 永久保存原始文件名和原始相对路径。

#### 三张核心台账

1. `site_registry.csv`：

```text
store_id, store_name, station_id, station_name, site_id, status, notes
```

2. `disk_registry.csv`：

```text
disk_id, serial_number, capacity_bytes, filesystem
acquired_date, store_id, station_id
custodian, ingest_status, health_status, notes
```

硬盘外壳编号不等于硬盘序列号，两者都要记录。换盒、克隆或混盘时，物理序列号是关键证据。

3. `session_registry.csv`：

```text
session_id, date, store_id, station_id, disk_id
source_relative_path, start_time, end_time
camera_count, bag_count, robot_present, glove_present
ingest_status, qa_status, notes
```

关系为：`site_registry 1 — N session_registry N — 1 disk_registry`。

#### 归档与清点流程

1. 给每块物理盘贴 `disk_NNN` 标签并登记物理序列号；
2. 只读扫描原盘，生成原始文件清单、大小、修改时间和 SHA256；
3. 根据现场表确定 store、station、date；
4. 识别一次或多次连续录制，分配 session ID；
5. 复制到规范 Raw 目录或建立逻辑映射；
6. 复制后重新计算 SHA256，与原盘核对；
7. 写入原路径、规范路径、哈希和复制状态；
8. 完成校验前不格式化、不复用原盘；
9. 无法归属的数据放入 `quarantine/`，禁止凭文件名猜测店铺；
10. 台账确认后才进入 Bag audit 和 decode。

#### 重复、跨盘与数据划分

同一文件可能被复制到多块盘。去重以 SHA256 为主，文件名、大小和修改时间只作候选匹配。重复项记录 `content_hash`、`canonical_copy`、`duplicate_locations` 和 `dedup_status`，不立即删除。

一个 Session 也可能跨两块盘。此时 Session ID 保持不变，每个源文件分别记录 `disk_id`，不能为了目录方便错误拆分。

训练集不能随机按短 clip 拆分，否则相邻背景会同时进入 train 与 validation/test。最小分组键是 `session_id`；同一采集日尽量不跨 split；测试场景泛化时，整家店或整个 `site_id` 留出。

所有处理结果必须保留 `store_id`、`station_id`、`date`、`disk_id`、`session_id` 和原始路径，确保模型样本能追溯到物理硬盘。

#### 当前待确认项

- [ ] 确认“湖嗦”是否为正式店名和准确写法；
- [ ] 为 12 块盘补录物理序列号、容量和文件系统；
- [ ] 将空白单元格分类为未采集、未知或数据暂缺；
- [ ] 确认每块盘是否只对应一个店铺和工位；
- [ ] 确认每块盘内有多少次独立连续录制；
- [ ] 检查跨盘 Session 和盘间重复拷贝；
- [ ] 补录各 Session 的开始/结束时间和现场备注；
- [ ] 将现有 `camera_glove_recording_20260709_145702` 归属到具体 store、station 和 disk_id。
## 12. 分阶段实施计划

### Phase 0：规范冻结与样例审计

- [ ] 定义 session、stream、calibration、episode Schema；
- [ ] 确认时间戳单位和时钟域；
- [ ] 枚举 Bag 内实际数据流；
- [ ] 检查 6 个 Bag 的真实首尾时间戳；
- [ ] 检查 Accel/Gyro 回放；
- [ ] 查明 Depth-to-Color 旋转缺失原因；
- [ ] 明确 Robot、Glove 和 Action 的格式与语义。

验收：形成样例审计报告，关键字段含义、单位和来源明确。

### Phase 1：训练级 Orbbec Extractor MVP

- [ ] 在 `program/` 中实现训练级 Orbbec 解码模块与适配器；
- [ ] 单次回放读取所有流；
- [ ] 输出 RGB 视频及逐帧索引；
- [ ] 输出 raw Depth Zarr；
- [ ] 输出 Accel/Gyro Parquet；
- [ ] 输出完整标定和 decode report；
- [ ] 支持单 Bag、目录批处理、失败恢复和幂等重跑；
- [ ] 添加短 Bag 集成测试。

验收：任意 RGB、Depth、IMU 样本都能追溯到来源 Bag、时间戳和帧号，Depth 可用于几何计算。

### Phase 2：切片拼接与 Camera 内部同步

- [ ] 构建连续时间轴；
- [ ] 检测边界时间戳重置、重复和缺失；
- [ ] 构建 RGB–Depth 同步索引；
- [ ] 分析 IMU 与图像的时间关系；
- [ ] 生成误差统计和同步预览。

验收：普通区间和 Bag 边界的 RGB/Depth 匹配合理，所有异常进入报告。

### Phase 3：标定与 3D 验证

- [ ] 补齐 Depth-to-Color 旋转；
- [ ] 验证畸变模型和 Depth-to-RGB 投影；
- [ ] 生成 aligned Depth 与点云预览；
- [ ] 标定相机到 robot base；
- [ ] 建立坐标树与合法性检查；
- [ ] 保存标定误差报告。

验收：重投影和空间定位误差达到任务要求，阈值有明确记录。

### Phase 4：接入 Robot 与 Glove

- [ ] 实现 Robot/Glove 数据适配器；
- [ ] 确定跨设备时间基准；
- [ ] 实现 Joint/TCP 插值与姿态 SLERP；
- [ ] 按 Action 语义完成对齐；
- [ ] 生成统一同步索引和误差报告；
- [ ] 开发同步回放工具。

验收：给定任意 RGB 帧，可以查询对应 Depth、Robot、Action、Glove 及匹配误差。

### Phase 5：Episode、QA 与训练格式

- [ ] 定义并实现 Episode 切分；
- [ ] 支持人工修订边界；
- [ ] 建立任务、语言和成功状态标签；
- [ ] 实现自动 QA 和 HTML 报告；
- [ ] 建立 canonical dataset；
- [ ] 实现首个训练格式 exporter 与 validator；
- [ ] 制定 train/validation/test 划分；
- [ ] 发布 `v0.1.0`。

验收：数据集可被训练 DataLoader 直接消费，随机样本回放正确，来源和版本完整可追溯。

---

## 13. 优先级

### P0：必须先解决

1. 保存真实时间戳和帧号；
2. 保存原始数值 Depth；
3. 导出 Accel/Gyro；
4. 单次 Bag 回放读取多流；
5. 获取完整 RGB–Depth 外参；
6. 明确 Robot、Glove、Action 的时间和语义。

### P1：形成可用数据集

1. 多 Bag 连续时间轴；
2. Camera–Robot–Glove 同步；
3. Episode 切分；
4. 自动 QA；
5. 同步回放；
6. canonical dataset 与一个 exporter。

### P2：规模化

1. 并行批处理；
2. 增量执行和缓存；
3. 分布式处理；
4. 数据集浏览器；
5. 自动标注；
6. 多相机、多机器人和多任务支持。

---

## 14. 实现前需要确认的关键问题

1. Robot 数据保存在哪里，格式和采样率是什么？
2. Glove 数据保存在哪里，字段和采样率是什么？
3. 相机、Robot、Glove 是否在同一主机采集？
4. 是否共享硬件触发、PTP、NTP 或主机单调时钟？
5. Action 是遥操作输入、控制目标还是控制器实际执行值？
6. 目标模型使用关节空间还是笛卡尔空间 Action？
7. 第三视角相机是否固定，采集中是否可能移动？
8. 是否需要多相机支持？
9. Episode 边界和成功标签从哪里获得？
10. 第一版目标格式是 LeRobot、RLDS 还是现有训练代码格式？
11. 数据规模预计是几十 GB、几 TB 还是更大？
12. RGB 是否要求无损，还是高质量视频足够？

这些问题不阻塞样例审计和 Orbbec Extractor MVP，但会影响同步、Episode 和最终数据集设计。

---

## 15. 第一轮建议交付物

建议首先完成以下最小闭环：

```text
一个 Bag
  → 枚举实际数据流
  → 单次回放提取 RGB + raw Depth + Accel + Gyro
  → 保存时间戳和帧号
  → 保存完整标定
  → 输出 decode_report.json
  → 生成同步预览
  → 验证帧数、时间单调性和 Depth 有效率
```

完成后再用当前 6 个 Bag 测试切片拼接。第一阶段不要优先投入复杂 GUI、过多 Depth 滤波或最终训练格式，先确保不可逆的原始信息完整保留下来。

---

## 16. Pipeline 第一版完成定义

- 原始数据不可变且有哈希登记；
- 所有模态保留真实时间戳和时钟信息；
- raw Depth、IMU 和完整标定不会丢失；
- 多 Bag 可恢复成连续 session；
- Camera、Robot、Glove、Action 可在统一时间轴查询；
- 同步误差和质量可以自动量化；
- Episode 边界、任务和成功状态可管理；
- 至少支持一种训练格式；
- 任意训练样本可追溯到原始文件和配置；
- 数据集通过自动验证和随机同步回放；
- 新数据可通过统一命令重复执行，无需手工改脚本。

