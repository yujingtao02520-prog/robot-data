"""NTFS 移动盘发现与受控的一键修复。

修复操作只面向未挂载、可写且有 UUID 的 NTFS 分区。设备路径在每个写入阶段前
都按 UUID 重新解析，避免热插拔后 ``/dev/sdX`` 变化导致误操作。
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
from typing import Callable, Iterable


ProgressCallback = Callable[[str], None]
CommandRunner = Callable[[list[str], int], subprocess.CompletedProcess[str]]
PASSWORDLESS_HELPER_PATH = Path("/usr/local/libexec/litchi-ntfs-repair")


@dataclass(frozen=True)
class NtfsVolume:
    device: Path
    uuid: str
    model: str
    serial: str
    size_bytes: int
    transport: str = ""
    mountpoints: tuple[str, ...] = ()
    read_only: bool = False

    @property
    def mounted(self) -> bool:
        return bool(self.mountpoints)

    @property
    def repairable(self) -> bool:
        return (
            self.transport == "usb"
            and bool(self.uuid)
            and not self.mounted
            and not self.read_only
        )

    @property
    def status_text(self) -> str:
        if self.transport != "usb":
            return "非 USB 外接盘，禁止自动修复"
        if self.mounted:
            return f"已挂载：{self.mountpoints[0]}"
        if self.read_only:
            return "设备只读，不能修复"
        if not self.uuid:
            return "缺少 UUID，拒绝自动修复"
        return "未挂载，可检查修复"


@dataclass(frozen=True)
class NtfsRepairResult:
    uuid: str
    device: Path
    mountpoint: str
    messages: tuple[str, ...]


def _default_runner(
    command: list[str], timeout: int
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=timeout,
        check=False,
    )


def passwordless_ntfs_repair_helper() -> Path | None:
    """返回可信的 root-owned 受限助手；不信任可被普通用户修改的文件。"""
    try:
        metadata = PASSWORDLESS_HELPER_PATH.stat()
    except OSError:
        return None
    if (
        metadata.st_uid != 0
        or not stat.S_ISREG(metadata.st_mode)
        or metadata.st_mode & (stat.S_IWGRP | stat.S_IWOTH)
        or not os.access(PASSWORDLESS_HELPER_PATH, os.X_OK)
    ):
        return None
    return PASSWORDLESS_HELPER_PATH


def _mountpoints(item: dict) -> tuple[str, ...]:
    raw = item.get("mountpoints")
    if raw is None:
        raw = [item.get("mountpoint")]
    elif isinstance(raw, str):
        raw = [raw]
    return tuple(str(value) for value in raw if value)


def parse_lsblk_json(text: str) -> list[NtfsVolume]:
    """解析 ``lsblk --json``，并把磁盘型号/序列号继承给 NTFS 分区。"""
    try:
        payload = json.loads(text)
    except (TypeError, ValueError) as exc:
        raise RuntimeError(f"无法解析磁盘列表：{exc}") from exc
    roots = payload.get("blockdevices") if isinstance(payload, dict) else None
    if not isinstance(roots, list):
        raise RuntimeError("磁盘列表缺少 blockdevices")

    volumes: list[NtfsVolume] = []

    def visit(item: object, inherited: dict[str, str]) -> None:
        if not isinstance(item, dict):
            return
        metadata = {
            "model": str(item.get("model") or inherited.get("model") or "").strip(),
            "serial": str(item.get("serial") or inherited.get("serial") or "").strip(),
            "transport": str(
                item.get("tran") or inherited.get("transport") or ""
            ).strip().lower(),
        }
        fstype = str(item.get("fstype") or "").strip().lower()
        device = str(item.get("path") or "").strip()
        if fstype in {"ntfs", "ntfs3"} and device.startswith("/dev/"):
            try:
                size = int(item.get("size") or 0)
            except (TypeError, ValueError):
                size = 0
            volumes.append(
                NtfsVolume(
                    device=Path(device),
                    uuid=str(item.get("uuid") or "").strip(),
                    model=metadata["model"],
                    serial=metadata["serial"],
                    size_bytes=max(0, size),
                    transport=metadata["transport"],
                    mountpoints=_mountpoints(item),
                    read_only=str(item.get("ro") or "0").strip().lower()
                    not in {"0", "false", "no", ""},
                )
            )
        for child in item.get("children") or []:
            visit(child, metadata)

    for root in roots:
        visit(root, {})
    return sorted(volumes, key=lambda volume: (volume.model, volume.uuid, str(volume.device)))


def discover_ntfs_volumes(
    *, runner: CommandRunner = _default_runner
) -> list[NtfsVolume]:
    if shutil.which("lsblk") is None:
        raise RuntimeError("未找到 lsblk，无法枚举磁盘")
    result = runner(
        [
            "lsblk",
            "--json",
            "--bytes",
            "--output",
            "NAME,PATH,TYPE,MODEL,SERIAL,SIZE,FSTYPE,UUID,MOUNTPOINTS,RO,TRAN",
        ],
        15,
    )
    if result.returncode != 0:
        raise RuntimeError(_failure_detail("读取磁盘列表失败", result))
    return parse_lsblk_json(result.stdout or "")


def _failure_detail(prefix: str, result: subprocess.CompletedProcess[str]) -> str:
    lines = [line.strip() for line in (result.stdout or "").splitlines() if line.strip()]
    detail = "；".join(lines[-4:])
    return f"{prefix}：{detail or f'退出码 {result.returncode}'}"


def _hardware_error(output: str) -> bool:
    lowered = output.lower()
    return any(
        token in lowered
        for token in (
            "i/o error",
            "input/output error",
            "device offline",
            "failed to read",
            "failed to write",
            "read-only file system",
        )
    )


def _target_for_uuid(
    uuid: str,
    *,
    discoverer: Callable[[], list[NtfsVolume]],
) -> NtfsVolume:
    matches = [volume for volume in discoverer() if volume.uuid == uuid]
    if not matches:
        raise RuntimeError(f"未找到 UUID 为 {uuid} 的 NTFS 分区；它可能已被拔出")
    if len(matches) != 1:
        raise RuntimeError(f"发现多个 UUID 为 {uuid} 的分区，拒绝自动修复")
    volume = matches[0]
    if volume.transport != "usb":
        raise RuntimeError("目标不是 USB 外接盘，拒绝自动修复内部磁盘")
    if volume.mounted:
        raise RuntimeError(f"分区已挂载到 {volume.mountpoints[0]}，拒绝在线修复")
    if volume.read_only:
        raise RuntimeError("设备处于只读状态，拒绝修复")
    if not volume.device.is_absolute() or not str(volume.device).startswith("/dev/"):
        raise RuntimeError("解析出的设备路径不安全，拒绝修复")
    return volume


def repair_ntfs_volume(
    uuid: str,
    *,
    progress: ProgressCallback | None = None,
    runner: CommandRunner = _default_runner,
    discoverer: Callable[[], list[NtfsVolume]] | None = None,
    privileged_helper: Path | None = None,
) -> NtfsRepairResult:
    """只读诊断通过后清除 NTFS 脏标记，并通过 UDisks 重新挂载。"""
    normalized_uuid = str(uuid).strip()
    if not normalized_uuid or any(character.isspace() for character in normalized_uuid):
        raise ValueError("NTFS UUID 无效")
    required_tools = ["lsblk", "pkexec", "udisksctl"]
    if privileged_helper is None:
        required_tools.append("ntfsfix")
    for tool in required_tools:
        if shutil.which(tool) is None:
            raise RuntimeError(f"未找到 {tool}，无法自动修复")
    if privileged_helper is not None and not privileged_helper.is_absolute():
        raise RuntimeError("免密修复助手路径必须是绝对路径")

    if discoverer is None:
        discoverer = lambda: discover_ntfs_volumes(runner=runner)
    messages: list[str] = []

    def report(message: str) -> None:
        messages.append(message)
        if progress:
            progress(message)

    volume = _target_for_uuid(normalized_uuid, discoverer=discoverer)
    report(f"目标确认：{volume.model or volume.device.name} · {normalized_uuid}")
    if privileged_helper is None:
        report("正在请求管理员授权并执行只读 NTFS 检查…")
        dry_run_command = ["pkexec", "ntfsfix", "-n", str(volume.device)]
    else:
        report("正在通过受限免密助手执行只读 NTFS 检查…")
        dry_run_command = [
            "pkexec", str(privileged_helper), "check", normalized_uuid,
        ]
    dry_run = runner(dry_run_command, 300)
    if dry_run.returncode != 0:
        raise RuntimeError(_failure_detail("只读 NTFS 检查失败，未写入磁盘", dry_run))
    if _hardware_error(dry_run.stdout or ""):
        raise RuntimeError("只读检查发现硬件 I/O 错误；请先检查供电、线缆和硬盘盒")
    report("只读检查通过；MFT、镜像和引导区可处理。")

    volume = _target_for_uuid(normalized_uuid, discoverer=discoverer)
    report("正在修复基础 NTFS 元数据并清除脏标记…")
    repair_command = (
        ["pkexec", "ntfsfix", "-d", str(volume.device)]
        if privileged_helper is None
        else ["pkexec", str(privileged_helper), "repair", normalized_uuid]
    )
    repaired = runner(repair_command, 600)
    if repaired.returncode != 0:
        raise RuntimeError(_failure_detail("NTFS 有限修复失败", repaired))
    if _hardware_error(repaired.stdout or ""):
        raise RuntimeError("修复期间出现硬件 I/O 错误；已停止后续挂载")
    report("NTFS 有限修复完成，正在重新挂载…")

    volume = _target_for_uuid(normalized_uuid, discoverer=discoverer)
    mounted = runner(["udisksctl", "mount", "-b", str(volume.device)], 120)
    if mounted.returncode != 0:
        raise RuntimeError(_failure_detail("修复完成，但重新挂载失败", mounted))

    refreshed = [item for item in discoverer() if item.uuid == normalized_uuid]
    if len(refreshed) != 1 or not refreshed[0].mounted:
        raise RuntimeError("挂载命令返回成功，但未找到挂载点；请刷新磁盘列表")
    mountpoint = refreshed[0].mountpoints[0]
    report(f"修复并挂载成功：{mountpoint}")
    return NtfsRepairResult(
        uuid=normalized_uuid,
        device=refreshed[0].device,
        mountpoint=mountpoint,
        messages=tuple(messages),
    )


def repairable_volumes(volumes: Iterable[NtfsVolume]) -> list[NtfsVolume]:
    return [volume for volume in volumes if volume.repairable]
