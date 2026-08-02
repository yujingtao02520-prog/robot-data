"""SSH/rsync 命令、输出解析与单任务传输执行。"""
from __future__ import annotations

import os
import re
import shlex
import shutil
import signal
import subprocess
import threading
from typing import Callable, Iterable

from program.uploading.models import (
    PROGRESS_PATTERN,
    SUCCESS_MARKER,
    SUMMARY_PREFIXES,
    UploadSettings,
    UploadTask,
    parse_size_to_bytes,
    ssh_control_path,
)
from program.uploading.scanning import bag_transfer_plan


_RSYNC_INFO_FLAGS: tuple[str, ...] | None = None


def detect_rsync_info_flags() -> tuple[str, ...]:
    """复刻旧 TUI：rsync >= 3.1 使用 name0 获取可靠的当前文件名。"""
    global _RSYNC_INFO_FLAGS
    if _RSYNC_INFO_FLAGS is not None:
        return _RSYNC_INFO_FLAGS
    fallback = ("--info=progress2", "--stats")
    try:
        result = subprocess.run(
            ["rsync", "--version"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=2,
            check=False,
        )
        match = re.search(r"rsync\s+version\s+(\d+)\.(\d+)", result.stdout)
        if match and (int(match.group(1)), int(match.group(2))) >= (3, 1):
            _RSYNC_INFO_FLAGS = ("--info=name0,progress2", "--stats")
        else:
            _RSYNC_INFO_FLAGS = fallback
    except (OSError, subprocess.SubprocessError):
        _RSYNC_INFO_FLAGS = fallback
    return _RSYNC_INFO_FLAGS


def remote_directory(task: UploadTask, settings: UploadSettings) -> str:
    root = settings.remote_root.rstrip("/")
    relative = task.station.relative_path.strip("/")
    return f"{root}/{relative}/{task.shoot_date}/"


def build_rsync_command(
    task: UploadTask,
    settings: UploadSettings,
    excluded_bags: Iterable[str],
) -> list[str]:
    command = [
        "rsync",
        "-avh",
        "--partial",
        "--append-verify",
    ]
    command.extend(detect_rsync_info_flags())
    command.extend(f"--exclude={path}" for path in excluded_bags)
    command.extend(
        [
            "-e",
            settings.ssh_transport(),
            str(task.source_path.expanduser().resolve()),
            f"{settings.target}:{remote_directory(task, settings)}",
        ]
    )
    return command


def build_remote_mkdir_command(
    task: UploadTask,
    settings: UploadSettings,
) -> list[str]:
    remote = remote_directory(task, settings)
    return [
        *settings.ssh_arguments(),
        settings.target,
        f"mkdir -p -- {shlex.quote(remote)}",
    ]


def close_ssh_control(settings: UploadSettings) -> None:
    if not settings.use_ssh_control_master or os.name != "posix":
        return
    command = [
        "ssh",
        "-p",
        str(settings.server_port),
        "-o",
        f"ControlPath={ssh_control_path()}",
        "-O",
        "exit",
        settings.target,
    ]
    try:
        subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        pass
def classify_rsync_line(line: str) -> tuple:
    stripped = line.strip()
    if not stripped:
        return ("other", "")
    match = PROGRESS_PATTERN.search(stripped)
    if match:
        return (
            "progress",
            float(match.group(2)),
            match.group(3),
            match.group(4),
            match.group(1),
        )
    if stripped.startswith(SUMMARY_PREFIXES):
        return ("other", stripped)
    if re.fullmatch(r"[\d.,]+\s*\d{1,3}%", stripped):
        return ("other", stripped)
    return ("file", stripped)


def read_process_output(source) -> Iterable[str]:
    """按 CR/LF/NUL 拆分 rsync 的实时输出。"""
    buffer = bytearray()
    separators = (0x0D, 0x0A, 0x00)
    while True:
        try:
            chunk = os.read(source, 4096) if isinstance(source, int) else source.read(4096)
        except OSError:
            break
        if not chunk:
            break
        for byte in chunk:
            if byte in separators:
                if buffer:
                    yield buffer.decode("utf-8", errors="ignore")
                    buffer.clear()
            else:
                buffer.append(byte)
    if buffer:
        yield buffer.decode("utf-8", errors="ignore")
UpdateCallback = Callable[[UploadTask, str], None]
ProcessCallback = Callable[[UploadTask, subprocess.Popen | None], None]


def execute_upload_task(
    task: UploadTask,
    settings: UploadSettings,
    *,
    update: UpdateCallback,
    process_changed: ProcessCallback,
    cancel_event: threading.Event,
) -> None:
    """执行单个上传任务；调用方负责并发调度和台账写入。"""
    task.validate()
    settings.validate()
    if shutil.which("rsync") is None:
        raise RuntimeError("未找到 rsync，请先安装 rsync")
    if shutil.which("ssh") is None:
        raise RuntimeError("未找到 ssh，请先安装 OpenSSH 客户端")
    if cancel_event.is_set():
        raise InterruptedError("上传已取消")

    all_bags, excluded = bag_transfer_plan(
        task.source_path, settings.minimum_bag_bytes
    )
    task.bag_count = len(all_bags)
    task.filtered_bags = len(excluded)
    task.remote_path = remote_directory(task, settings)
    if not all_bags:
        raise RuntimeError("录制目录中没有 .bag 文件，拒绝标记为上传完成")
    if len(excluded) == len(all_bags):
        raise RuntimeError(
            f"全部 {len(all_bags)} 个 Bag 都小于过滤阈值；未执行上传，"
            "请降低阈值或关闭小 Bag 过滤"
        )
    update(task, f"将上传 {len(all_bags) - len(excluded)} 个 Bag，过滤 {len(excluded)} 个")

    mkdir = subprocess.run(
        build_remote_mkdir_command(task, settings),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=30,
        check=False,
    )
    if mkdir.returncode != 0:
        detail = (mkdir.stdout or "").strip()
        raise RuntimeError(f"创建服务器目录失败：{detail or mkdir.returncode}")

    command = build_rsync_command(task, settings, excluded)
    diagnostic_lines: list[str] = []
    master_fd: int | None = None
    try:
        if os.name == "posix":
            import pty

            master_fd, slave_fd = pty.openpty()
            process = subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=slave_fd,
                stderr=slave_fd,
                start_new_session=True,
            )
            os.close(slave_fd)
            output = master_fd
        else:
            process = subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            )
            output = process.stdout
        process_changed(task, process)
        for line in read_process_output(output):
            if cancel_event.is_set():
                break
            kind = classify_rsync_line(line)
            if kind[0] == "progress":
                _, percent, speed, eta, transferred = kind
                task.progress = percent
                task.speed = speed
                task.eta = eta
                task.transferred = transferred
                task.transferred_bytes = parse_size_to_bytes(transferred)
                update(task, f"{percent:.0f}% · {speed} · 剩余 {eta}")
            elif kind[0] == "file":
                task.current_file = kind[1]
                lowered = kind[1].lower()
                if any(token in lowered for token in ("error", "failed", "connection", "ssh:", "rsync:")):
                    diagnostic_lines.append(kind[1])
                    diagnostic_lines = diagnostic_lines[-8:]
                update(task, kind[1])
            elif kind[1]:
                lowered = str(kind[1]).lower()
                if any(token in lowered for token in ("error", "failed", "connection", "ssh:", "rsync:")):
                    diagnostic_lines.append(str(kind[1]))
                    diagnostic_lines = diagnostic_lines[-8:]
        return_code = process.wait()
        if cancel_event.is_set():
            raise InterruptedError("上传已取消")
        if return_code != 0:
            detail = "；".join(diagnostic_lines[-3:])
            suffix = f"：{detail}" if detail else ""
            raise RuntimeError(f"rsync 退出码 {return_code}{suffix}")
        if settings.write_success_marker:
            try:
                (task.source_path / SUCCESS_MARKER).touch(exist_ok=True)
            except OSError as exc:
                update(task, f"上传成功，但写入旧成功标记失败：{exc}")
        task.progress = 100.0
        task.speed = ""
        task.eta = ""
        update(task, "上传完成")
    finally:
        process_changed(task, None)
        if master_fd is not None:
            try:
                os.close(master_fd)
            except OSError:
                pass


def stop_process(process: subprocess.Popen, *, pause: bool | None = None) -> None:
    """控制整个 rsync 进程组；pause=None 表示终止。"""
    if process.poll() is not None:
        return
    if os.name != "posix":
        if pause is None:
            process.terminate()
            return
        raise RuntimeError("当前操作系统不支持暂停/继续")
    process_group = os.getpgid(process.pid)
    if pause is True:
        os.killpg(process_group, signal.SIGSTOP)
    elif pause is False:
        os.killpg(process_group, signal.SIGCONT)
    else:
        # A paused process cannot act on SIGTERM until continued. Keep this
        # GUI-triggered operation non-blocking.
        os.killpg(process_group, signal.SIGCONT)
        os.killpg(process_group, signal.SIGTERM)
