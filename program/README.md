# RGB-D 数据解析器 MVP

该版本从 Orbbec `.bag` 一次回放提取匹配的 RGB-D frameset，并输出：

- `rgb.mp4`：RGB 预览/训练视频；
- `depth/depth_XXXXX.npz`：分块压缩的原始 `uint16` Depth；
- `depth_preview.mp4`：Depth 伪彩预览；
- `rgb_depth_matches.csv`：逐帧 RGB/Depth 时间戳、误差和 Depth 块索引；
- `manifest.json`：输入、输出、帧数和匹配误差统计。

## GUI

使用项目根目录的 Conda 环境：

```bash
conda activate "$(pwd)/.conda-env"
python -m program gui
```

也可以直接运行：

```bash
python -m program
```

## CLI

```bash
python -m program extract \
  "original data/camera_glove_recording_20260709_145702/camera_1_rgb_depth_001.bag" \
  --output "parsed data"
```

快速验证前 60 对帧：

```bash
python -m program extract INPUT.bag \
  --output "intermediate/smoke_test" --max-frames 60
```

Depth 块中的数组：

```python
data = numpy.load("depth/depth_00000.npz")
depth_raw = data["depth_raw"]       # [N, H, W], uint16
frame_index = data["frame_index"]
timestamp_us = data["timestamp_us"]
```

真实毫米值为 `depth_raw * depth_scale_mm`。逐帧 scale 记录在匹配 CSV 中。
