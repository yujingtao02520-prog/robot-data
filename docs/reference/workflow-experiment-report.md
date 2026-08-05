# 测试数据全流程实验报告

## 实验对象

- 输入：tests/camera_1_rgb_depth_010
- Manifest 状态：succeeded
- 匹配帧数：3,626
- 输出文件数：3,752
- 输出总大小：2,423,550,522 bytes

本实验使用仓库中已有的完整 D2C 测试输出，真实执行了“输出验收”和“统计分析”两个可独立阶段。

## 阶段输入与输出

| 阶段 | 输入 | 输出 | 结果 |
| --- | --- | --- | --- |
| 输出验收 | tests/camera_1_rgb_depth_010 | validation.json | rejected，4 项连续性检查未通过 |
| 统计分析 | 测试输出 + validation.json | analysis/analysis.json、analysis/analysis.md | succeeded |

## 验收结果

未通过的检查：

- rgb_sdk_frame_numbers_contiguous
- depth_sdk_frame_numbers_contiguous
- rgb_timestamps_monotonic
- depth_timestamps_monotonic

这说明文件已经成功提取且产物结构可读取，但 RGB/Depth 的 SDK 帧号和时间序列存在不连续或非单调事件。Manifest 的 succeeded 只表示提取过程完成，不能替代独立质量验收。

## 空间统计

| 产物 | 文件数 | 大小（bytes） | 约占总量 |
| --- | ---: | ---: | ---: |
| RGB JPEG | 3,626 | 860,807,480 | 35.5% |
| Aligned Depth NPZ | 121 | 1,405,747,142 | 58.0% |
| 顶层文件（视频、IMU、CSV、Manifest 等） | 5 | 156,995,900 | 6.5% |
| 全部输出 | 3,752 | 2,423,550,522 | 100% |

Aligned Depth NPZ 是主要空间占用，后续容量规划应优先按深度数据规模估算。

## 结论

- 可分阶段工作流能够直接对既有 processed 输出执行验收和分析，不依赖现场 incoming 挂载。
- 测试输出的文件结构、帧数量和分析读取均正常，但独立验收结论为 rejected。
- 正式工作流应以 validation 状态作为发布门槛，不能只看 manifest 状态。
- 下一步应检查帧号跳变和时间戳非单调事件发生在 Bag 边界、回放起点还是采集阶段。
