# Upload and Align

Orbbec RGB-D + IMU 数据包上传、解析、对齐、验收与报告工具。

![软件项目总览](docs/assets/01_overview.png)

## 核心能力

- 扫描并上传现场录制目录，支持断点续传和传输台账。
- 对 Bag 执行大小、稳定状态和 RGB-D 可读性检查。
- 按门店、工位和采集日期归档原始数据。
- 将 Depth 对齐到 RGB 坐标系，导出 JPEG、NPZ、MP4 和 IMU CSV。
- 生成逐帧 RGB-Depth 匹配关系、Manifest、独立验收和 HTML 报告。
- 提供 PyQt6 GUI、完整工作流和单 Bag 命令行模式。

## 发布信息

| 项目 | 当前值 |
| --- | --- |
| Harbor 镜像 | `docker.litchibot.internal/data-platform/upload-and-align:20260804` |
| 平台 | Linux AMD64 |
| 基础镜像 | `python:3.10.20-slim-bookworm` |
| 本地展开大小 | 394.6 MiB |
| 默认命令 | `python -m program gui` |

## 快速开始

拉取镜像：

```bash
docker pull docker.litchibot.internal/data-platform/upload-and-align:20260804
```

查看命令行帮助：

```bash
docker run --rm \
  docker.litchibot.internal/data-platform/upload-and-align:20260804 \
  python -m program --help
```

运行完整工作流：

```bash
python -m program workflow configs/full_workflow.example.json
```

运行图形界面：

```bash
python -m program gui
```

GUI 容器需要宿主机提供 X11/XWayland 显示服务；GPU/NVENC 模式还需要 NVIDIA Container Toolkit。

## 仓库结构

```text
.
├── program/             # 主程序、GUI、工作流和报告逻辑
├── tools/               # Orbbec SDK、环境检查和验证工具
├── configs/             # 工作流及命名配置示例
├── tests/               # 自动化测试
├── alignment_checks/    # 外参验证脚本
├── docs/                # 操作手册与技术资料
├── Dockerfile
├── environment.yml
└── requirements-docker.txt
```

原始 Bag、处理输出、运行报告、本地 Conda 环境和交付压缩包不进入 Git。它们由 `.gitignore` 隔离，避免误提交大文件。

## 文档

- [核心功能操作手册](docs/upload-and-align-guide.md)
- [文档索引](docs/README.md)
- [Docker 运行说明](docs/reference/docker.md)
- [完整工作流指南](docs/reference/full-workflow-guide.md)
- [RGB-D 对齐技术报告](docs/reference/rgbd-alignment-technical-report.md)
- [数据质量评估指南](docs/reference/evaluation-guide.md)

## 验收标准

一次处理需同时满足：

- 工作流状态为 `completed`。
- 单 Bag `manifest.json` 状态为 `succeeded`。
- 独立 validation JSON 状态为 `accepted`。
- `failed_checks` 为空。
- `processing_failed` 和 `validation_rejected` 均为 0。

## 开发环境

使用 `environment.yml` 创建本地环境：
