from __future__ import annotations

import os
import sys
from importlib.machinery import EXTENSION_SUFFIXES
from pathlib import Path


LOADER_ROOT = Path(__file__).resolve().parent
THIRD_PARTY_DIR = LOADER_ROOT / "third_party"
LOCAL_ORBBEC_PACKAGE = THIRD_PARTY_DIR / "pyorbbecsdk"


def _local_sdk_extension() -> Path | None:
    for suffix in EXTENSION_SUFFIXES:
        candidate = LOCAL_ORBBEC_PACKAGE / f"pyorbbecsdk{suffix}"
        if candidate.exists():
            return candidate
    return None


def add_local_sdk_to_path() -> None:
    """Prefer the vendored Orbbec Python package when it is present."""

    if not LOCAL_ORBBEC_PACKAGE.exists():
        return
    if _local_sdk_extension() is None:
        return

    third_party = str(THIRD_PARTY_DIR)
    if third_party not in sys.path:
        sys.path.insert(0, third_party)

    package_dir = str(LOCAL_ORBBEC_PACKAGE)
    ld_library_path = os.environ.get("LD_LIBRARY_PATH", "")
    paths = [path for path in ld_library_path.split(os.pathsep) if path]
    if package_dir not in paths:
        os.environ["LD_LIBRARY_PATH"] = os.pathsep.join([package_dir, *paths])


def sdk_runtime_note() -> str:
    if not LOCAL_ORBBEC_PACKAGE.exists():
        return "未发现本地 third_party/pyorbbecsdk，将尝试使用环境中安装的 pyorbbecsdk。"
    extension = _local_sdk_extension()
    if extension is None:
        bundled_extensions = ", ".join(path.name for path in LOCAL_ORBBEC_PACKAGE.glob("pyorbbecsdk*.so"))
        detail = f"当前包含：{bundled_extensions}。" if bundled_extensions else ""
        return (
            "已发现本地 Orbbec SDK，但没有匹配当前 Python/CPU 架构的二进制扩展；"
            f"{detail}将尝试使用环境中安装的 pyorbbecsdk2。"
        )
    return f"使用本地 third_party/pyorbbecsdk 运行时：{extension.name}。"
