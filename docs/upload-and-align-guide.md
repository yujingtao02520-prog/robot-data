# 荔枝数据包解析软件核心功能手册

- 版本：V1.0
- 软件模块：数据包回传解析模块
- 适用镜像：docker.litchibot.internal/data-platform/upload-and-align:20260804
- 编制日期：2026-08-04

> 本精简版仅说明日常使用需要的五项核心功能：数据上传、全流程处理、D2C 解析、报告生成和结果查看。

## 1. 核心功能

本软件用于处理 Orbbec RGB-D + IMU 数据包，并生成可验收、可查看的数据结果。

| 模块 | 核心用途 |
| --- | --- |
| 00 数据上传 | 扫描移动硬盘，将现场数据上传并归档 |
| 01 全流程调度 | 依次执行质检、归档、解析、验收和统计 |
| 02 D2C 批量解析 | 单独处理或补处理一个或多个 Bag |
| 03 综合统计报告 | 汇总处理状态、异常和验收结果 |
| 04 结果查看 | 预览 RGB、Depth Overlay、视频和标签 |

![图 1 软件项目总览](assets/01_overview.png)

## 2. 数据上传

适用于把移动硬盘中的现场录制数据上传到服务器。

![图 2 数据上传页面](assets/02_upload.png)

操作步骤：

1. 打开“00 数据上传”。
2. 选择移动硬盘、工位和远端数据目录。
3. 点击扫描，确认 Bag 数量、大小和目标位置。
4. 选择任务并开始上传。
5. 上传结束后确认任务状态为“完成”。

> 默认过滤小于 1 GiB 的 Bag。运行期间不要拔出移动硬盘。

## 3. 全流程处理

全流程会依次完成入库质检、分类归档、D2C 解析、结果验收和统计分析。

![图 3 全流程调度页面](assets/03_workflow.png)

操作步骤：

1. 打开“01 全流程调度”。
2. 选择并读取 workflow JSON 配置。
3. 检查输入目录、服务器目录和处理路线。
4. 保持五个处理阶段全部选中。
5. 保持“Orbbec SDK RGB-D 试读”开启。
6. 点击“运行完整流程”，等待状态变为 completed。

命令行运行：

~~~bash
python -m program workflow configs/full_workflow.json
~~~

## 4. D2C 批量解析

适用于单独解析或补处理 Bag，不执行上传和完整入库流程。

![图 4 D2C 批量解析页面](assets/04_extract.png)

操作步骤：

1. 打开“02 D2C 批量解析”。
2. 添加一个或多个 Bag，设置输出目录。
3. 检查任务列表和解析参数。
4. 点击开始，等待任务完成。
5. 失败时查看任务错误信息，修复后重新加入队列。

参数建议：

- 新来源数据：1× 回放、1 Bag 并发。
- 已验证数据：可使用 4× 回放、2 Bag 并发。
- 有 NVIDIA GPU：使用 h264_nvenc。
- 无 GPU：使用 libx264。

## 5. 综合统计报告

报告模块只读取现有处理结果，不会重新解析 Bag。

![图 5 综合统计报告页面](assets/05_report.png)

操作步骤：

1. 打开“03 综合统计报告”。
2. 选择数据根目录或工作流目录。
3. 点击“生成/刷新报告”。
4. 完成后打开 report.html。
5. 检查处理失败数和验收拒绝数是否为 0。

## 6. 结果查看

结果查看用于抽查处理后的 RGB-D 数据、视频和标签。

![图 6 结果查看页面](assets/06_viewer.png)

操作步骤：

1. 打开“04 结果查看”。
2. 选择 processed 输出根目录并刷新。
3. 展开批次目录，选择一个 Bag。
4. 检查 Manifest 状态、帧数和时长。
5. 预览 RGB、Depth Overlay 和 RGB 视频。

## 7. 核心输出

| 输出 | 格式 | 用途 |
| --- | --- | --- |
| rgb/frame_XXXXXX.jpg | JPEG | RGB 图像帧 |
| depth/aligned_depth_XXXXX.npz | NPZ | 对齐到 RGB 的深度帧 |
| rgb_depth_matches.csv | CSV | RGB 与 Depth 帧匹配关系 |
| rgb.mp4 | H.264 MP4 | RGB 视频 |
| imu.csv | CSV | 加速度计和陀螺仪数据 |
| manifest.json | JSON | 单 Bag 状态、帧数和产物索引 |
| report.html | HTML | 整体处理和验收报告 |

## 8. 完成判定

成功标准：工作流状态为 completed；manifest.json 的 status 为 succeeded；validation JSON 的 status 为 accepted；failed_checks 为空；报告中的 processing_failed 和 validation_rejected 均为 0。

完成后至少随机选择一个 Bag，抽查 RGB、Depth Overlay、视频和 IMU 数据。
