#!/usr/bin/env python3
"""Validate the runtime dependencies used by the Docker image."""

from __future__ import annotations

import argparse
import importlib
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _command_output(command: list[str]) -> tuple[bool, str]:
    try:
        result = subprocess.run(
            command,
            check=False,
            capture_output=True,
            text=True,
            timeout=20,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, str(exc)
    output = (result.stdout + "\n" + result.stderr).strip()
    return result.returncode == 0, output


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--require-gpu",
        action="store_true",
        help="同时要求 NVIDIA GPU、NVENC 驱动能力和 nvidia-smi 可用",
    )
    parser.add_argument(
        "--no-gui",
        action="store_true",
        help="跳过 PyQt6 校验（用于无 GUI 的纯对齐镜像 align）",
    )
    args = parser.parse_args()

    failures: list[str] = []
    warnings: list[str] = []

    def accepted(name: str, detail: str) -> None:
        print(f"[accepted] {name}: {detail}")

    def rejected(name: str, detail: str) -> None:
        failures.append(f"{name}: {detail}")
        print(f"[rejected] {name}: {detail}")

    def warning(name: str, detail: str) -> None:
        warnings.append(f"{name}: {detail}")
        print(f"[warning] {name}: {detail}")

    if sys.version_info[:2] == (3, 10):
        accepted("Python", platform.python_version())
    else:
        rejected("Python", f"需要 3.10，当前为 {platform.python_version()}")

    if platform.machine() == "x86_64":
        accepted("CPU 架构", "x86_64")
    else:
        rejected("CPU 架构", f"vendored Orbbec SDK 不支持 {platform.machine()}")

    packages = ["numpy", "cv2"]
    if not args.no_gui:
        packages.append("PyQt6.QtCore")
    for package in packages:
        try:
            module = importlib.import_module(package)
            version = getattr(module, "__version__", "可导入")
            accepted(package, str(version))
        except Exception as exc:
            rejected(package, str(exc))

    try:
        from tools.orbbec_loader.runtime import add_local_sdk_to_path, sdk_runtime_note

        add_local_sdk_to_path()
        sdk = importlib.import_module("pyorbbecsdk")
        accepted("Orbbec SDK", f"{getattr(sdk, '__version__', '未知版本')}；{sdk_runtime_note()}")
    except Exception as exc:
        rejected("Orbbec SDK", str(exc))

    for executable in ("ffmpeg", "ffprobe"):
        path = shutil.which(executable)
        if path:
            accepted(executable, path)
        else:
            rejected(executable, "PATH 中未找到")

    ffmpeg_ok, encoders = _command_output(["ffmpeg", "-hide_banner", "-encoders"])
    if not ffmpeg_ok:
        rejected("FFmpeg 编码器", encoders or "无法读取编码器列表")
    else:
        for encoder in ("h264_nvenc", "libx264"):
            if encoder in encoders:
                accepted("FFmpeg 编码器", encoder)
            else:
                rejected("FFmpeg 编码器", f"缺少 {encoder}")

    driver_capabilities = os.environ.get("NVIDIA_DRIVER_CAPABILITIES", "")
    has_video_capability = (
        "all" in driver_capabilities.split(",")
        or "video" in driver_capabilities.split(",")
    )
    if has_video_capability:
        accepted("NVIDIA_DRIVER_CAPABILITIES", driver_capabilities)
    elif args.require_gpu:
        rejected("NVIDIA_DRIVER_CAPABILITIES", "必须包含 video（建议 compute,utility,video）")
    else:
        warning("NVIDIA_DRIVER_CAPABILITIES", "构建阶段无 GPU 正常；运行时必须包含 video")

    gpu_ok, gpu_output = _command_output(
        [
            "nvidia-smi",
            "--query-gpu=name,driver_version",
            "--format=csv,noheader",
        ]
    )
    if gpu_ok:
        accepted("NVIDIA GPU", gpu_output.replace("\n", "; "))
    elif args.require_gpu:
        rejected("NVIDIA GPU", gpu_output or "nvidia-smi 不可用")
    else:
        warning("NVIDIA GPU", "构建阶段不要求；转换容器运行时用 --gpus all")

    if failures:
        print(f"\nOVERALL: rejected ({len(failures)} 项失败，{len(warnings)} 项警告)")
        return 1
    if warnings:
        print(f"\nOVERALL: warning ({len(warnings)} 项运行时检查待完成)")
        return 0
    print("\nOVERALL: accepted")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
