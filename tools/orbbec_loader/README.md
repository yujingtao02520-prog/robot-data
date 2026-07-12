# Orbbec Bag Loader

这是一个独立的 `.bag` 转 MP4 工具。整个运行模块位于本目录，不导入父目录中的 Python 文件，也不依赖父目录的 `third_party/`。

## GUI

推荐使用 Python 3.10（本目录附带的 Orbbec SDK 二进制是 CPython 3.10 x86_64 版本）：

```bash
cd loader
PYTHON_BIN=/home/descfly/miniconda3/envs/rc_gloves/bin/python ./run_loader.sh
```

也可以在 `loader` 的父目录运行：

```bash
/home/descfly/miniconda3/envs/rc_gloves/bin/python -m loader
```

GUI 支持选择或拖入 `.bag` 文件、指定输出目录、单独选择 RGB/Depth，以及配置 Depth 显示范围和 2D/3D 渲染。

## 命令行

在 `loader` 目录直接运行：

```bash
/home/descfly/miniconda3/envs/rc_gloves/bin/python converter.py input.bag
```

默认在 Bag 同目录生成：

- `input_rgb.mp4`
- `input_depth.mp4`

只导出某一路或指定目录：

```bash
python converter.py input.bag --rgb --output-dir ./output
python converter.py input.bag --depth --depth-render 3d --output-dir ./output
```

## 安装依赖

```bash
python3.10 -m pip install -r requirements.txt
```

`third_party/pyorbbecsdk/` 已包含本机 SDK 运行时。若复制此 `loader/` 到另一台机器，目标机需要是兼容的 x86_64 Linux，并使用 Python 3.10；其他系统请安装对应平台的 `pyorbbecsdk2`。

## 目录边界

运行所需文件都在这里：

```text
loader/
├── __init__.py
├── __main__.py
├── converter.py
├── gui.py
├── runtime.py
├── run_loader.sh
├── requirements.txt
└── third_party/
    └── pyorbbecsdk/
```
