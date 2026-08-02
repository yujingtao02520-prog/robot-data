"""录制目录、Bag 与移动盘的只读发现逻辑。"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess

from program.uploading.models import (
    DiskInfo,
    RECORDING_PATTERN,
    SUCCESS_MARKER,
    RecordingInfo,
    date_from_recording_name,
    normalize_date,
)


def _disk_name(path: Path) -> str:
    parts = path.resolve().parts
    if len(parts) >= 4 and parts[1] == "media":
        return parts[3]
    return path.parent.name


def inspect_recording(
    path: Path,
    minimum_bag_bytes: int,
    shoot_date: str | None = None,
) -> RecordingInfo:
    source = path.expanduser().resolve()
    normalized_date = normalize_date(shoot_date) if shoot_date else None
    normalized_date = normalized_date or date_from_recording_name(source.name)
    if normalized_date is None:
        raise ValueError(f"录制目录名称中没有有效日期：{source.name}")
    bag_count = small_bag_count = total_bytes = 0
    # 每个相机只抽取首尾两个内参 JSON，既能发现中途换设备，又不会为几百段
    # Bag 重复解析几百份内容相同的 JSON。
    identity_candidates: dict[str, tuple[Path, Path]] = {}
    for root, _directories, files in os.walk(source):
        for name in files:
            candidate = Path(root) / name
            try:
                size = candidate.stat().st_size
            except OSError:
                continue
            total_bytes += size
            if candidate.suffix.lower() == ".bag":
                bag_count += 1
                if size < minimum_bag_bytes:
                    small_bag_count += 1
            if name.lower().endswith("_intrinsics.json"):
                match = re.match(r"^(camera_\d+)", name, re.IGNORECASE)
                key = match.group(1).lower() if match else name.lower()
                first, last = identity_candidates.get(key, (candidate, candidate))
                identity_candidates[key] = (min(first, candidate), max(last, candidate))
    device_serials: set[str] = set()
    for pair in identity_candidates.values():
        for candidate in dict.fromkeys(pair):
            try:
                payload = json.loads(candidate.read_text(encoding="utf-8"))
                device = payload.get("device", {}) if isinstance(payload, dict) else {}
                serial = device.get("serial_number", "") if isinstance(device, dict) else ""
            except (OSError, ValueError):
                continue
            normalized = str(serial).strip().upper()
            if normalized:
                device_serials.add(normalized)
    return RecordingInfo(
        path=source,
        shoot_date=normalized_date,
        disk_name=_disk_name(source),
        bag_count=bag_count,
        small_bag_count=small_bag_count,
        total_bytes=total_bytes,
        legacy_uploaded=(source / SUCCESS_MARKER).is_file(),
        device_serials=tuple(sorted(device_serials)),
    )
def list_media_disks(root: Path = Path("/media")) -> list[DiskInfo]:
    """枚举 ``root``（默认 ``/media``）下当前已挂载的可移动盘。

    覆盖两种常见挂载形式：``/media/<卷标>`` 与 ``/media/<用户>/<卷标>``。
    用 ``os.path.ismount`` 区分真正的挂载点，避免把普通目录误当作 U 盘；
    ``root`` 可注入以便测试。
    """
    base = root.expanduser()
    try:
        entries = sorted(base.iterdir()) if base.is_dir() else []
    except OSError:
        return []
    candidates: list[Path] = []
    for entry in entries:
        if not entry.is_dir():
            continue
        if os.path.ismount(entry):
            candidates.append(entry)
            continue
        try:
            sub_entries = sorted(entry.iterdir())
        except OSError:
            continue
        for sub in sub_entries:
            if sub.is_dir() and os.path.ismount(sub):
                candidates.append(sub)
    disks: list[DiskInfo] = []
    seen: set[Path] = set()
    for path in candidates:
        try:
            resolved = path.resolve(strict=True)
        except OSError:
            continue
        if resolved in seen:
            continue
        try:
            usage = shutil.disk_usage(str(path))
        except OSError:
            continue
        seen.add(resolved)
        disks.append(
            DiskInfo(
                path=resolved,
                label=path.name,
                total_bytes=usage.total,
                free_bytes=usage.free,
            )
        )
    return disks
def discover_recordings(
    root: Path,
    minimum_bag_bytes: int,
    *,
    include_root: bool = False,
    fallback_date: str | None = None,
) -> list[RecordingInfo]:
    """递归发现录制目录；手动模式可把任意根目录作为单个任务。"""
    source = root.expanduser().resolve()
    if not source.is_dir():
        raise FileNotFoundError(f"扫描目录不存在：{source}")
    candidates: list[Path] = []
    if RECORDING_PATTERN.fullmatch(source.name):
        candidates.append(source)
    else:
        for current, directories, _files in os.walk(source):
            current_path = Path(current)
            matched = [
                name for name in directories if RECORDING_PATTERN.fullmatch(name)
            ]
            candidates.extend(current_path / name for name in matched)
            directories[:] = [name for name in directories if name not in matched]
    if not candidates and include_root:
        candidates.append(source)
    results: list[RecordingInfo] = []
    errors: list[str] = []
    for path in sorted(candidates, key=lambda item: str(item)):
        try:
            results.append(
                inspect_recording(
                    path,
                    minimum_bag_bytes,
                    shoot_date=fallback_date if path == source else None,
                )
            )
        except ValueError as exc:
            errors.append(str(exc))
    if not results and errors:
        raise ValueError("；".join(errors))
    return results


def bag_transfer_plan(
    source_path: Path, minimum_bag_bytes: int
) -> tuple[list[str], list[str]]:
    """返回 (全部 Bag 相对路径, 被阈值排除的 Bag 相对路径)。"""
    source = source_path.expanduser().resolve()
    all_bags: list[str] = []
    small: list[str] = []
    for root, _directories, files in os.walk(source):
        for name in files:
            if not name.lower().endswith(".bag"):
                continue
            full_path = Path(root) / name
            relative = full_path.relative_to(source).as_posix()
            all_bags.append(relative)
            try:
                if minimum_bag_bytes and full_path.stat().st_size < minimum_bag_bytes:
                    small.append(relative)
            except OSError:
                continue
    return sorted(all_bags), sorted(small)


def find_small_bags(source_path: Path, minimum_bag_bytes: int) -> list[str]:
    return bag_transfer_plan(source_path, minimum_bag_bytes)[1]
def disk_uuid(mount_path: Path) -> str | None:
    """尽力取挂载点的文件系统 UUID；取不到返回 ``None``。

    用 ``lsblk -nbo UUID,MOUNTPOINT`` 列举后按 resolve 的挂载点匹配。lsblk 缺失、
    非 Linux 或匹配失败时返回 ``None``——此时标签本次会话仍可用，只是不按 UUID
    持久化（盘格式化后 UUID 变化，旧标签自然失效，符合现场复用流程）。
    """
    if shutil.which("lsblk") is None:
        return None
    try:
        target = str(mount_path.resolve())
    except OSError:
        return None
    try:
        result = subprocess.run(
            ["lsblk", "-nbo", "UUID,MOUNTPOINT"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
