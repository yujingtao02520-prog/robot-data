# RGB-D 数据解析器 MVP

该版本从 Orbbec `.bag` 一次回放提取匹配的 RGB-D frameset，并输出：

- `rgb.mp4`：RGB 预览/训练视频；
- `depth/depth_XXXXX.npz`：分块压缩的原始 `uint16` Depth；
- `depth_preview.mp4`：Depth 伪彩预览；
- `rgb_depth_overlay.mp4`：通过 Orbbec `AlignFilter` 对齐到 RGB 后的半透明叠加预览；
- `rgb_depth_matches.csv`：逐帧 RGB/Depth 时间戳、误差和 Depth 块索引；
- `camera_intrinsics.json`：从 Bag/SDK 补全的内参、畸变与 Depth→Color 外参；
- `manifest.json`：输入、输出、帧数、时间匹配与空间对齐状态。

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

### 解析任务控制

- 每个 Bag 成功后会立即显示完成日志，并从待处理清单中移除；
- “暂停”调用 Orbbec SDK 的原生回放暂停，不关闭当前输出文件；
- “继续”从同一回放位置接着处理，不会从头开始；
- “停止任务”会安全结束当前任务，已经成功的 Bag 保留，未完成 Bag 留在清单；
- 再次开始时会自动识别并跳过目标目录中属于同一输入 Bag 的成功结果。

> “暂停/继续”只在当前 GUI 进程内续传；停止或关闭程序后的未完成 Bag 会从头重跑。

### 查看已经解析的数据

1. 打开“数据查看”标签页；
2. 选择解析输出根目录（例如 `out put`），也可以直接选择某一个包含
   `manifest.json` 的 Bag 输出目录；
3. 左侧按批次选择 Bag，右侧会同步显示 RGB、原始 Depth 预览和 RGB+Aligned Depth；
4. 使用“上一帧 / 播放 / 下一帧”或帧滑块检查轮廓是否贴合；
5. 点击“修改标签”编辑批次 ID、门店、工位、日期、操作人、硬盘/设备组和备注。

输出根目录下可以包含多个 Bag 子目录。没有视频预览的失败 Bag 仍会显示
manifest 状态，但预览区会提示对应文件不存在。

从 Bag 节点进入时可选择只修改当前 Bag，或同步到当前批次全部 Bag；从批次
节点进入时会保持整批标签一致。保存使用原子替换，并在每个 Bag 输出目录中
保留上一次版本 `manifest.json.bak`。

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

在 GUI 中点击“选择商铺 / 工位 / 日期”，商铺和工位使用现场登记的联动
下拉选项，日期使用日历选择器。确认后输出结构为
`parsed data/<店名>_<工位>/<日期>/<bag_stem>/`，例如
`parsed data/茶百道_切水果煮茶/2026-07-10/camera_1_rgb_depth_001/`。
Bag 子目录保持原始名称。没有批次配置的 CLI 调用仍输出为
`parsed data/<bag_stem>/`；数据查看页兼容并可递归读取两种结构。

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

提取时默认保留上述原始 Depth，同时额外使用 SDK `AlignFilter(COLOR_STREAM)`
生成叠加预览。对齐会产生空洞和视场裁切，因此叠加视频只用于质量检查，
不能替代原始 `uint16` Depth。若不需要叠加，可在 CLI 使用
`--no-rgb-depth-overlay`，或在批次配置的“提取选项”中关闭空间对齐。


### Color→Depth 对齐效果

如需比较 Color→Depth 效果，可增加 `--color-to-depth`。该选项使用与
`orbbec_rgbd_pipeline` 默认方向相同的 SDK `AlignFilter(DEPTH_STREAM)`，输出：

- `color_to_depth_rgb.mp4`：重投影到 Depth 网格的低分辨率 RGB；
- `color_to_depth_depth_preview.mp4`：同一 Depth 网格的彩色深度预览；
- `color_to_depth_overlay.mp4`：两者的半透明叠加。

当前 Bag 的彩色流为 MJPG，而 SDK 不能直接对 MJPG 执行 C2D。因此提取器会先用
SDK `FormatConvertFilter(MJPG_TO_RGB888)` 解压彩色帧，再交给
`AlignFilter(DEPTH_STREAM)` 配准。该选项默认关闭，以免在常规批量导出时增加计算量。
