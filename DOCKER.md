# Docker 运行说明与完整依赖

当前镜像面向以下任务：

- Orbbec `.bag` 离线回放和 RGB–Depth 对齐
- RGB JPEG、Depth NPZ、`rgb.mp4`、`imu.csv`、Manifest 导出
- PyQt6 GUI
- `h264_nvenc` GPU 编码；没有 GPU 时可显式改用 `libx264`
- 导出结果验证与资源监控脚本

## 1. 兼容性边界

| 项目 | 要求 | 原因 |
|---|---|---|
| 宿主机 | Linux x86_64 | 随源码携带的 Orbbec 扩展是 Linux x86_64 二进制 |
| 容器 Python | CPython 3.10 | SDK 文件名为 `pyorbbecsdk.cpython-310-x86_64-linux-gnu.so` |
| Docker | 支持 `--gpus all` 的版本 | NVENC 需要 NVIDIA Container Runtime |
| NVIDIA 驱动 | 宿主机安装，且支持当前 GPU | 驱动库由运行时注入容器 |
| NVIDIA Container Toolkit | 宿主机安装并配置给 Docker | 提供 GPU 和 `libnvidia-encode` |
| CUDA Toolkit | 不需要 | 当前程序调用 FFmpeg NVENC，不运行 CUDA 代码 |
| 相机 USB | 离线 Bag 不需要 | 只有以后直接连接相机时才需要映射 USB |

此镜像不能原生运行在 ARM64。要支持 ARM64，必须取得对应架构和 Python 版本的 Orbbec SDK，不能只改 Docker 平台参数。

## 2. 完整依赖

### 宿主机依赖

这些不能只安装在镜像里：

1. Docker Engine
2. NVIDIA 显卡驱动
3. NVIDIA Container Toolkit
4. GUI 模式额外需要宿主机 X11/XWayland 和有效的 `DISPLAY`/`XAUTHORITY`

NVIDIA 官方安装与 Docker Runtime 配置说明：

- <https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html>

Toolkit 安装后，在宿主机执行一次：

```bash
sudo nvidia-ctk runtime configure --runtime=docker
sudo systemctl restart docker
```

### Python 依赖

版本已锁定在 `requirements-docker.txt`：

- Python `3.10.20`
- PyQt6 `6.4.2`
- PyQt6-Qt6 `6.4.2`
- PyQt6-sip `13.10.2`
- NumPy `1.26.4`
- OpenCV Python `4.11.0.86`

Orbbec SDK `2.1.1` 已放在
`tools/orbbec_loader/third_party/pyorbbecsdk`，其中包括 Python 扩展、
`libOrbbecSDK.so.2.8.6`、插件和 `pyorbbecsdk2-2.1.1.dist-info`。
Docker 中不再通过 pip 安装第二份 `pyorbbecsdk2`，避免两个 SDK 相互覆盖。

`pandas` 存在于旧的 `environment.yml`，但当前主程序、验证器和监控器均未导入它，
所以它不是 Docker 运行依赖。

### Linux 容器依赖

`Dockerfile` 已安装：

- 媒体：`ffmpeg`（同时提供 `ffprobe`、`h264_nvenc`、`libx264`）
- OpenGL/EGL：`libgl1`、`libegl1`
- Qt/X11/XCB：`libx11-6`、`libx11-xcb1`、`libxext6`、`libxi6`、
  `libxrender1`、`libxkbcommon0`、`libxkbcommon-x11-0`、全部需要的
  `libxcb-*` 运行库
- 字体和 GUI 基础库：`libfontconfig1`、`libfreetype6`、`libglib2.0-0`、
  `libdbus-1-3`、`libice6`、`libsm6`
- GUI 授权：`xauth`
- 可选相机接入：`libusb-1.0-0`
- 正确转发退出信号和回收子进程：`tini`

NVIDIA 驱动、`libnvidia-encode` 和 `nvidia-smi` 不写入镜像，由
NVIDIA Container Toolkit 在 `docker run` 时注入。

## 3. 构建镜像

在项目根目录执行：

```bash
docker build --tag robot-rgbd:py310 .
```

`.dockerignore` 已排除本地 Conda 环境、原始 Bag、历史输出、中间产物和大型测试数据。
构建上下文仍会保留必须的 64 MB Orbbec SDK。

## 4. 先做运行环境检查

```bash
docker run --rm \
  --gpus all \
  --env NVIDIA_DRIVER_CAPABILITIES=compute,utility,video \
  robot-rgbd:py310 \
  python tools/check_docker_environment.py --require-gpu
```

最后应输出：

```text
OVERALL: accepted
```

`ffmpeg -encoders` 中出现 `h264_nvenc` 只说明 FFmpeg 编译时包含 NVENC；
上面的 `--require-gpu` 检查同时确认容器已获得 NVIDIA 设备和 `video` 驱动能力。

## 5. 无界面转换原始 Bag（推荐）

下面的输入目录只读挂载，输出目录可写挂载。使用宿主机 UID/GID，避免产物归 root。

```bash
docker run --rm \
  --gpus all \
  --shm-size=2g \
  --user "$(id -u):$(id -g)" \
  --env HOME=/tmp \
  --env NVIDIA_DRIVER_CAPABILITIES=compute,utility,video \
  --volume "/绝对路径/输入目录:/data/input:ro" \
  --volume "/绝对路径/输出目录:/data/output" \
  robot-rgbd:py310 \
  python -m program extract \
    /data/input/camera_1_rgb_depth_001.bag \
    --output /data/output \
    --playback-rate 1 \
    --workers 1 \
    --video-encoder h264_nvenc
```

保证完整性时保持：

- `--playback-rate 1`
- 首次基准使用 `--workers 1`
- 不加 `--max-frames`
- 不加 `--no-imu`

一个任务处理多个 Bag：

```bash
docker run --rm \
  --gpus all \
  --shm-size=2g \
  --user "$(id -u):$(id -g)" \
  --env HOME=/tmp \
  --env NVIDIA_DRIVER_CAPABILITIES=compute,utility,video \
  --volume "/绝对路径/输入目录:/data/input:ro" \
  --volume "/绝对路径/输出目录:/data/output" \
  robot-rgbd:py310 \
  python -m program extract \
    /data/input/a.bag /data/input/b.bag \
    --output /data/output \
    --playback-rate 1 \
    --workers 2
```

CPU 编码回退：

```bash
docker run --rm \
  --user "$(id -u):$(id -g)" \
  --env HOME=/tmp \
  --volume "/绝对路径/输入目录:/data/input:ro" \
  --volume "/绝对路径/输出目录:/data/output" \
  robot-rgbd:py310 \
  python -m program extract /data/input/a.bag \
    --output /data/output \
    --playback-rate 1 \
    --workers 1 \
    --video-encoder libx264 \
    --video-preset ultrafast
```

## 6. 启动 GUI

X11/XWayland 环境下：

```bash
docker run --rm \
  --gpus all \
  --shm-size=2g \
  --user "$(id -u):$(id -g)" \
  --env HOME=/tmp \
  --env DISPLAY \
  --env XAUTHORITY=/tmp/host.xauthority \
  --env NVIDIA_DRIVER_CAPABILITIES=compute,utility,video \
  --volume /tmp/.X11-unix:/tmp/.X11-unix:rw \
  --volume "${XAUTHORITY}:/tmp/host.xauthority:ro" \
  --volume "/绝对路径/原始数据:/data/input:ro" \
  --volume "/绝对路径/输出目录:/data/output" \
  robot-rgbd:py310
```

如果 `${XAUTHORITY}` 为空，先在宿主机执行 `echo "$XAUTHORITY"` 查明实际文件。
不要直接用 `xhost +`，它会放宽整个 X Server 的访问控制。

## 7. 可选：容器直接连接 Orbbec 相机

当前离线 Bag 转换无需以下设置。以后如果要读取实体相机：

1. 在宿主机安装仓库中的
   `tools/orbbec_loader/third_party/pyorbbecsdk/shared/99-obsensor-libusb.rules`
2. 重新加载 udev 规则
3. 容器增加 `--device /dev/bus/usb:/dev/bus/usb`

不要为离线转换使用 `--privileged`。

## 8. 数据持久化和容器资源说明

- Bag 与输出都应通过 volume/bind mount 保存；容器删除不会丢数据。
- 不要把 97 GB 工作目录直接 COPY 到镜像；当前 `.dockerignore` 已防止这一点。
- 容器中的资源监控脚本能准确看到任务进程树和 GPU；若要获得完整宿主机级
  CPU/磁盘统计，应在宿主机外层运行 `tools/monitor_command.py`。
- 多 Bag 并发仍受 SSD/NFS 吞吐、Orbbec 解码和 NPZ 压缩限制。5090 只承担
  `rgb.mp4` 编码，不能替代 Bag/Depth/IMU 的 CPU 解析。
