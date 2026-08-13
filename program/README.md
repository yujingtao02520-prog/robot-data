# RGB-D 数据解析器

当前版本固定使用 Orbbec SDK 的 Depth→Color（D2C）对齐，并输出：

```text
<output>/<bag_stem>/
├── rgb/
│   ├── frame_000000.jpg
│   └── ...
├── depth/
│   ├── aligned_depth_00000.npz
│   └── ...
├── rgb.mp4
├── rgb_depth_matches.csv
├── imu.csv
├── camera_intrinsics.json
└── manifest.json
```

- RGB JPEG：Bag 为 MJPG 时直接保存，不二次编码、不降低 1920×1080 分辨率；
- Aligned Depth：`AlignFilter(COLOR_STREAM)` 输出 RGB 坐标系下的 1920×1080 `uint16`；
- NPZ：默认每 30 帧一块，Deflate level 1，两个异步压缩线程；
- RGB 视频：从连续 JPEG 序列生成 1920×1080 H.264，默认使用 NVENC；
- IMU：独立回放 ACCEL/GYRO 流并合并写入 `imu.csv`，避免被 30 Hz RGB-D 聚合节流；
- 标定：从 `Pipeline.get_camera_param()` 提取内参、畸变和 Depth→Color 外参 R/T。

新结果不生成 Depth 伪彩视频、RGB/Depth overlay 文件或 Color→Depth 输出。

## 使用

```bash
conda activate "$(pwd)/.conda-env"

# GUI
python -m program gui

# 默认：完整性优先，1×回放、1 个 Bag 进程
python -m program extract INPUT.bag --output "parsed data"

# 多 Bag，允许 1～4 个进程
python -m program extract BAG_1.bag BAG_2.bag BAG_3.bag \
  --output "parsed data" --workers 4 --playback-rate 2

# 前 60 帧测试
python -m program extract INPUT.bag \
  --output "intermediate/smoke" --max-frames 60
```

# 服务器数据布局：结果直接写入每个 Bag 同级的 raw_data 目录
# 已位于 raw_data 的 Bag 会原地更新 rgb/、depth/、rgb.mp4、imu.csv 和 manifest.json。
python -m program extract RAW_DATA/camera_1_rgb_depth_001.bag \
  --raw-data-output --video-encoder libx264 --video-preset ultrafast

## 代码模块结构

程序入口和操作方式不变，内部按职责拆分：

- `program/gui/main_window.py`：只负责导航、统一样式和关闭保护；
- `program/gui/extract_page.py`：D2C/IMU 批量解析队列；
- `program/gui/upload/`：上传页面、选择对话框、调度线程；
- `program/uploading/`：上传模型、扫描、传输和台账持久化；
- `program/upload.py` 与 `program/gui/upload_page.py`：兼容旧导入的轻量门面。

## GUI 批量任务队列

GUI 左侧的“00 数据上传”已整合旧 `upload_tui.py` 的生产流程：

- 扫描单个 `camera_glove_recording_*` 目录、任意根目录，或跨多个 `/media` 挂载盘批量勾选；跨盘表可为每个录制目录单独选择摊位；
- 从目录名读取拍摄日期，并按 8 个世纪金源门店／摊位映射写入服务器文件树；
- 与旧 TUI 一致，默认排除小于 1 GiB 的 Bag；可按现场规则调整阈值，JSON 等配套文件不受影响；
- 使用 rsync 断点续传和 SSH 连接复用，支持运行时调整并发、单项/全部暂停继续、取消和安全停止；
- 历史台账支持恢复指定任务、批量恢复失败/中断任务，以及合并其他 GUI/旧 TUI 台账；检测到旧项目摊位映射不同时会先展示差异并询问是否修正；
- 默认沿用旧台账 `~/upload-tool/log/upload_log.csv`，记录输入、归类、耗时、传输量、当前文件和错误；
- 默认兼容旧 TUI，在成功后写入源目录 `.upload_success`；可取消勾选以保持源盘只读；
- 没有 Bag 或全部 Bag 被过滤时会直接失败，禁止误标为上传完成。

开始上传前需要保证 SSH 密钥或现有 SSH 认证可用；服务器用户、地址、端口、
目标根目录、过滤阈值、并发数、成功标记和台账路径均可在页面顶部修改。

“批量解析”页支持一次扫描一个根目录，并按“包含 Bag 的源目录”自动拆分任务。每个任务使用独立输出根目录：默认写到源目录同级的 `<源目录名>_align_v3`，也可先指定统一输出根目录，或直接编辑任务表中的输出目录。历史 `_align*` 输出目录不会被再次扫描。

任务队列可保存/加载为 JSON；执行时按任务顺序运行，单个任务失败不会阻断后续任务。任务表显示每项进度，底部显示按待处理 Bag 数量加权的整体进度。RGB-D、IMU、FFmpeg 视频编码分别占一个连续进度阶段，界面以 35 ms 动画插值显示，避免进度条整段跳跃。

正式全量数据请保留默认的 `1×` 和 `1` 个 Bag 进程。选择 2×/4×或多进程时，GUI 会在启动前提示完整性风险。

主要参数：

- `--playback-rate {1,2,4}`：SDK Bag 回放倍率；
- `--workers {1,2,3,4}`：独立 Bag 进程数；
- `--depth-chunk-frames`：每个 NPZ 的帧数，默认 30；
- `--raw-data-output`：将每个 Bag 的结果直接写入同级 `raw_data`；此模式不填写 `--output`。
- `--npz-compression-level`：Deflate 级别，默认 1；
- `--npz-workers`：每 Bag 的 NPZ 压缩线程数，默认 2；
- `--video-width/--video-height`：RGB 视频尺寸，默认 1920×1080；
- `--video-encoder`：默认 `h264_nvenc`；
- `--no-rgb-video`：不生成 `rgb.mp4`；
- `--no-rgb-images`：不写 JPEG；生成 RGB 视频时不能关闭 JPEG；
- `--no-imu`：不生成 `imu.csv`（默认导出）；
- `--max-frames`：只用于测试的 RGB-D 帧数上限；IMU 启用时仍导出完整 Bag 的 IMU。

## IMU CSV 内容

`imu.csv` 合并保存加速度计和陀螺仪样本：

```text
timestamp_us,system_timestamp_us,type,x,y,z,temperature,frame_index
```

- `type=accel` 时，`x/y/z` 单位为 `m/s²`；
- `type=gyro` 时，`x/y/z` 单位为 `rad/s`；
- 两个时间戳的单位均为微秒，`temperature` 为摄氏度；
- `manifest.json` 的 `imu.accel` 和 `imu.gyro` 记录样本数、名义采样率和按设备时间戳计算的经验采样率。

如果 Bag 缺少 ACCEL 或 GYRO 流，启用了 IMU 的主任务会明确失败并在 manifest 中记录错误；可用 `--no-imu` 或 GUI 取消勾选后仅提取 RGB-D。

## NPZ 内容

```python
import numpy as np

with np.load("depth/aligned_depth_00000.npz") as chunk:
    depth_raw = chunk["depth_raw"]              # [N, 1080, 1920], uint16
    frame_index = chunk["frame_index"]          # 连续导出序号
    rgb_timestamp_us = chunk["rgb_timestamp_us"]
    depth_timestamp_us = chunk["depth_timestamp_us"]
    depth_scale_mm = chunk["depth_scale_mm"]
```

毫米深度为 `depth_raw * depth_scale_mm`。无效、遮挡或 RGB 视场外像素为 0。

## 数据查看中的动态叠加

“数据查看”页以 RGB、动态 Overlay、RGB 视频三栏展示，并直接读取已有的 `rgb/frame_*.jpg` 和 `depth/aligned_depth_*.npz`，按 `frame_index` 动态生成 D2C Overlay。有效 Depth 使用 TURBO 对数伪彩以 45% 透明度覆盖，Depth=0 区域保留 RGB。该功能只读，不会创建新的 overlay 文件，也不需要重新解析 Bag。

## 并行结构

每个 Bag 在独立 spawn 进程中创建 SDK Pipeline。进程内部使用线程池异步压缩 NPZ，提交新 chunk 前先回收已完成 Future，只有队列真正满时才暂停回放。RGB-D Pipeline 关闭后，IMU 使用 `ANY_SITUATION` 模式独立回放；RGB 视频再由 FFmpeg/NVENC 从 JPEG 序列生成。
