# Litchi D2C Aligner 独立复制版

这个目录是从数据处理项目中抽出的 Orbbec Bag 对齐程序。它只负责：

1. 回放一个或多个 `.bag`；
2. 使用 Orbbec SDK `AlignFilter(COLOR_STREAM)` 将 Depth 对齐到 RGB；
3. 导出 RGB JPEG、分块 Aligned Depth NPZ、RGB 视频、IMU、帧匹配表、标定和 manifest。

它不包含原始 Bag、上传工具、服务器地址、网站代码、账号或密钥。

## 兼容环境

- Ubuntu/Linux x86_64；
- CPython 3.10；
- 内置 Orbbec Python 扩展：CPython 3.10 x86_64；
- FFmpeg（生成 `rgb.mp4` 时使用）；
- NVIDIA GPU + NVENC 是默认视频编码方式。

Windows、ARM、Python 3.11/3.12/3.13 不能直接使用包内的 SDK 二进制。若环境不同，需要安装匹配平台的 `pyorbbecsdk2`，并替换 `tools/orbbec_loader/third_party/pyorbbecsdk`。

## 安装

推荐 Conda：

```bash
cd litchi_d2c_aligner_20260730
conda env create -f environment.yml
conda activate litchi-d2c-aligner
sudo apt-get install ffmpeg
python self_check.py
```

也可在已有 Python 3.10 环境中：

```bash
python -m pip install -r requirements.txt
python self_check.py
```

## GUI 使用

```bash
./run_gui.sh
```

操作顺序：

1. “添加 Bag”或“扫描目录”；
2. 选择输出目录；
3. 正式处理保持 `1×` 和 `1` 个 Bag 进程；
4. 点击“开始对齐”。

GUI 支持暂停和安全停止。

## 命令行使用

```bash
python align_cli.py INPUT.bag --output OUTPUT_DIR
```

多个 Bag：

```bash
python align_cli.py A.bag B.bag -o OUTPUT_DIR --workers 1 --playback-rate 1
```

前 60 帧冒烟测试：

```bash
python align_cli.py INPUT.bag -o smoke_output --max-frames 60 --no-rgb-video
```

没有 NVIDIA/NVENC 时：

```bash
python align_cli.py INPUT.bag -o OUTPUT_DIR --video-encoder libx264
```

## 输出

每个 Bag 对应一个子目录：

```text
OUTPUT_DIR/
└── BAG_NAME/
    ├── rgb/frame_000000.jpg
    ├── depth/aligned_depth_00000.npz
    ├── rgb.mp4
    ├── rgb_depth_matches.csv
    ├── imu.csv
    ├── camera_intrinsics.json
    └── manifest.json
```

默认一个 NPZ 保存 30 帧，对齐深度为 `uint16`，数组键为 `depth_raw`。`rgb_depth_matches.csv` 保存 RGB/Depth 帧号、时间戳差、NPZ 分块名和块内偏移。`manifest.json` 保存完整性检查、帧数、尺寸、性能和输出清单。

读取示例：

```python
import numpy as np

with np.load("depth/aligned_depth_00000.npz") as chunk:
    depth = chunk["depth_raw"]          # [N, H, W], uint16
    frame_index = chunk["frame_index"]
    depth_scale_mm = chunk["depth_scale_mm"]
```

## 完整性建议

- 正式数据使用 `1×` 回放和 `1` 个 Bag 进程；
- 优先把 Bag 放到本机 NVMe，再将输出写回服务器；
- `2×/4×` 或多 Bag 并行必须先做帧数、时间戳和 `manifest.json` 完整性验证；
- 挂载盘速度不足时，SDK 回放、NPZ 压缩和网络写入会互相形成背压。

## 代码入口

- `align_cli.py`：命令行入口；
- `align_gui.py`：精简 GUI；
- `program/extractor.py`：核心对齐与输出；
- `program/depth_visualization.py`：深度预览辅助；
- `tools/orbbec_loader/runtime.py`：内置 SDK 加载；
- `third_party_licenses/`：第三方许可证。
