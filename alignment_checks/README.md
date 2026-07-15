# RGB-Depth 对齐抽检

本目录用于保存输出数据的 RGB/Depth 可视化抽检结果。

- `camera_1_rgb_depth_001_contact_sheet.jpg`：同一输出帧序号在约 10 s、48 s、86 s 的 RGB（左）与 Depth 伪彩（右）并排图。
- 并排图只能检查场景内容与运动是否时间同步，不能证明像素级空间对齐。
- 当前数据记录的是 `raw_depth`，RGB 为 1920×1080，Depth 为 640×576；Depth→Color 旋转外参缺失，因此不能生成可信的 D2C 叠加图。

当前样本 `camera_1_rgb_depth_001`：

- RGB/Depth 均为 2910 帧、30 fps 编码、97 s；
- 时间差 median 约 1.038 ms，P95 约 1.044 ms，最大 1.059 ms；
- Depth 块为 `[N, 576, 640] uint16`；首块非零像素占比约 67.29%。
