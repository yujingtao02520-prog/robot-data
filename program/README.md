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

### 查看已经解析的数据

1. 打开“数据查看”标签页；
2. 选择解析输出根目录（例如 `out put`），也可以直接选择某一个包含
   `manifest.json` 的 Bag 输出目录；
3. 左侧按批次选择 Bag，右侧会显示 manifest 信息、RGB 和 Depth 预览；
4. 使用“上一帧 / 播放 / 下一帧”或帧滑块检查 RGB-D 对齐结果。

输出根目录下可以包含多个 Bag 子目录。没有视频预览的失败 Bag 仍会显示
manifest 状态，但预览区会提示对应文件不存在。

### 复用命名规则

在批次配置窗口的“命名规则”标签页中：

- “导入已保存规则”可读取独立命名规则 JSON、完整批次配置 JSON，或带
  `templates` 数组的命名模板库；
- “导出当前规则”会保存为独立 JSON，之后可直接导入复用；
- 项目现有模板库位于 `configs/naming_templates.json`。

独立规则文件格式如下：

```json
{
  "schema": "robot_data.naming_rule.v1",
  "naming_rule": {
    "type": "template",
    "template_id": "camera_sequence",
    "custom_pattern": null
  }
}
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
