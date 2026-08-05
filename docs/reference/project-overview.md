# 机器人 RGB-D 数据处理 Pipeline：当前实现

> 更新日期：2026-07-20。数据查看页支持从已有 RGB/Depth 输出动态生成对齐叠加。

## 1. 当前输出目标

项目把 Orbbec `.bag` 转换为同一 RGB 像素坐标系下的数据：

- 1920×1080 RGB JPEG；
- 1920×1080 D2C aligned Depth NPZ；
- 1920×1080 RGB H.264 NVENC 视频；
- RGB/Depth 帧号与时间戳匹配表；
- RGB、Depth 内参、畸变和 Depth→Color 外参；
- 完整性、性能和输出路径 manifest。

不再生成 Depth 伪彩视频、RGB/Depth Overlay 文件或 C2D 低分辨率 RGB。

## 2. 数据流

```mermaid
flowchart LR
    B["Orbbec Bag"] --> P["每 Bag 独立 SDK 进程"]
    P --> A["AlignFilter(COLOR_STREAM)"]
    A --> J["RGB MJPG 直写 JPEG"]
    A --> Q["Aligned Depth chunk 队列"]
    Q --> Z["异步 Deflate level-1 NPZ"]
    J --> V["FFmpeg JPEG 序列输入"]
    V --> N["1920×1080 h264_nvenc RGB 视频"]
    P --> C["帧号和时间戳 CSV"]
    P --> K["Pipeline.get_camera_param"]
    K --> E["内参、畸变、Depth→Color R/T"]
    J --> M["manifest v2"]
    Z --> M
    N --> M
    C --> M
    E --> M
```

`extract_many` 使用 spawn 型 `ProcessPoolExecutor` 调度 1～4 个 Bag。每个子进程拥有自己的 SDK Pipeline、D2C AlignFilter、NPZ 线程池和 FFmpeg/NVENC 进程。

## 3. D2C 空间对齐

每个聚合 FrameSet 同时取得 Color 和 Depth，然后调用：

```python
align_filter = AlignFilter(OBStreamType.COLOR_STREAM)
aligned_frames = align_filter.process(frames).as_frame_set()
aligned_color = aligned_frames.get_color_frame()
aligned_depth = aligned_frames.get_depth_frame()
```

SDK 内部的几何过程为：

```text
Depth 像素 + 深度
    -> 使用 Depth 内参反投影到三维点 p_d
    -> 使用外参 p_c = R_d2c * p_d + t_d2c
    -> 使用 RGB 内参投影到 RGB 像素 (u_c, v_c)
    -> 遮挡和深度竞争处理
    -> 1920×1080 aligned Depth
```

D2C 不会降低 RGB 分辨率。Bag 中的 MJPG 彩色帧验证 JPEG 标记后原样写入；只有非 MJPG 输入才使用 JPEG quality 95 回退编码。

## 4. RGB 视频

数据提取完成后，代码检查 `rgb/frame_000000.jpg` 到最后一帧连续存在，然后调用 FFmpeg：

```text
JPEG 序列
  -> 以相机 FPS 读取
  -> Lanczos 缩放到配置尺寸，默认 1920×1080
  -> yuv420p
  -> h264_nvenc，preset p1
  -> rgb.mp4
```

数据查看页以 RGB、动态 Overlay、RGB 视频三栏展示，并在用户选择帧时，按 `frame_index` 懒加载已有 aligned Depth NPZ，并与对应 RGB JPEG 动态混合；这一过程只读，不影响导出性能，也不产生额外目录。

因此：

- JPEG 是主数据，MJPG 输入没有额外有损重编码；
- `rgb.mp4` 是用于查看的派生视频，会经历 H.264 编码；
- 视频内容只包含 RGB，不包含 Depth 色带或 overlay；
- manifest 会记录编码器、尺寸、FPS、帧数、耗时和文件大小。

## 5. Aligned Depth NPZ

默认每 30 帧写一个标准 NumPy NPZ：

| 数组 | 类型 | 含义 |
| --- | --- | --- |
| `depth_raw` | `uint16[N,1080,1920]` | RGB 网格中的 aligned Depth |
| `frame_index` | `int64[N]` | 从 0 连续增长的导出序号 |
| `rgb_timestamp_us` | `int64[N]` | RGB 设备时间戳 |
| `depth_timestamp_us` | `int64[N]` | Depth 设备时间戳 |
| `depth_scale_mm` | `float32[N]` | 每帧的毫米缩放 |

压缩使用 ZIP Deflate level 1。每 Bag 默认两个线程、最多四个待处理 chunk。提交前先回收已经完成的 Future，只有队列真正满时才调用 SDK pause/resume。

## 6. 标定提取

取得首个有效 FrameSet 后调用 `Pipeline.get_camera_param()`，写入：

- RGB/Depth 的 `fx, fy, cx, cy` 和 3×3 相机矩阵；
- RGB/Depth 畸变参数；
- Depth→Color 3×3 旋转矩阵；
- Depth→Color 三维毫米平移向量。

最终保存到 `camera_intrinsics.json`，并在 manifest 中记录标定来源和 D2C 状态。

## 7. 输出目录

```text
<output_root>/<store>_<station>/<date>/<bag_stem>/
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

没有批次配置时使用 `<output_root>/<bag_stem>/`。

## 8. Manifest 关键字段

```text
outputs.rgb_directory
outputs.aligned_depth_directory
outputs.rgb_video
outputs.imu_csv

rgb_storage
imu
aligned_depth_storage
rgb_video
spatial_alignment
frame_integrity
performance.rgb_video_seconds
performance.imu_seconds
```

解析器仍识别旧 manifest 的 `depth_preview` 字段，目的是兼容历史结果；新提取不会生成该文件。

## 9. 完整性验证

`tools/benchmark_d2c.py` 会检查：

- JPEG 数量和首尾 JPEG 标记；
- NPZ 成员、dtype、1920×1080 尺寸；
- 跨 chunk 的连续 `frame_index`；
- RGB/Depth SDK 帧号是否有缺号、重复或回退；
- RGB/Depth 设备时间戳是否单调以及是否有异常大间隔；
- `rgb.mp4` 是否为 H.264 1920×1080；
- RGB 视频帧数、JPEG 数量和 Depth 帧数是否完全一致。

此前的完整性能报告使用 Depth 伪彩视频，视频产物改变后其端到端耗时不再代表当前版本。当前版本需要用更新后的基准工具重新跑全量性能测试，才能形成新的 RGB 视频耗时结论。

## 10. 推荐默认值

- `playback_rate=1`（完整性优先）
- `bag_workers=1`（完整性优先）
- `depth_chunk_frames=30`
- `npz_compression_level=1`
- `npz_workers=2`
- `npz_max_pending_chunks=4`
- `video_width=1920`
- `video_height=1080`
- `video_encoder=h264_nvenc`
- `video_preset=p1`

## 11. 代码入口

| 文件 | 职责 |
| --- | --- |
| `program/extractor.py` | D2C、JPEG、aligned NPZ、RGB NVENC 视频和 Bag 调度 |
| `program/__main__.py` | CLI 参数 |
| `program/batch_config.py` | 批次配置和默认选项 |
| `program/gui/main_window.py` | 仅负责主窗口、模块导航、统一样式和关闭保护 |
| `program/gui/extract_page.py` | D2C/IMU 批量解析页面、任务队列与平滑进度 |
| `program/upload.py` | 上传后端兼容门面，旧导入路径保持有效 |
| `program/uploading/models.py` | 摊位映射、任务/设置模型和通用格式规则 |
| `program/uploading/scanning.py` | 移动盘、录制目录和 Bag 的只读发现 |
| `program/uploading/transport.py` | SSH/rsync 命令、进度解析和传输执行 |
| `program/uploading/persistence.py` | 单实例锁、CSV 台账和 U 盘偏好 |
| `program/gui/upload/page.py` | 上传页面状态与用户操作编排 |
| `program/gui/upload/dialogs.py` | 跨盘选择、U 盘标签和目录筛选对话框 |
| `program/gui/upload/workers.py` | 扫描线程与可恢复上传调度器 |
| `program/gui/upload_page.py` | 上传 GUI 兼容入口，旧导入路径保持有效 |
| `program/task_queue.py` | 多输入/多输出任务模型、递归发现与 JSON 持久化 |
| `program/gui/batch_config_dialog.py` | 压缩、倍率和并发配置 |
| `program/gui/data_viewer/viewer_page.py` | RGB JPEG、aligned Depth 动态 Overlay 与 RGB 视频查看 |
| `tools/benchmark_d2c.py` | 全量倍率、并发和逐文件完整性验证 |

## 12. 当前边界

- 相机 IMU 已导出为 `imu.csv`；机器人状态、手套数据和 Episode 暂未导出；
- D2C 的遮挡空洞和 RGB 视场外零值是几何现象；
- RGB 视频是有损可视化产物，训练时优先读取 JPEG；
- 并发性能与目标磁盘、Bag 内容和 GPU 编码能力有关。
