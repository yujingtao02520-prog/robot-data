"""可恢复的现场录制目录上传后端。

该模块从旧版 ``upload_tui.py`` 抽离出与界面无关的规则：摊位文件树映射、
录制目录扫描、小 Bag 过滤、rsync 命令构造和 CSV 台账。源目录始终只读，
上传成功状态只写入项目台账，不再向移动硬盘写 ``.upload_success``。
"""
from __future__ import annotations

import csv
from dataclasses import dataclass, field
from datetime import date, datetime
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import shutil
import signal
import subprocess
import threading
from typing import Callable, Iterable
import uuid


@dataclass(frozen=True)
class Station:
    station_id: str
    name: str
    relative_path: str


STATIONS = (
    Station(
        "1",
        "湖嗦（世纪金源店）- 出餐人员",
        "住宿和餐饮业/餐饮业/正餐服务/正餐服务/湖嗦（世纪金源店）/"
        "其他中餐烹饪人员/出餐人员",
    ),
    Station(
        "2",
        "湖嗦（世纪金源店）- 配菜人员",
        "住宿和餐饮业/餐饮业/正餐服务/正餐服务/湖嗦（世纪金源店）/"
        "其他中餐烹饪人员/配菜人员",
    ),
    Station(
        "3",
        "船歌饺子（世纪金源店）- 包饺子人员",
        "住宿和餐饮业/餐饮业/正餐服务/正餐服务/船歌饺子（世纪金源店）/"
        "中式面点师/包饺子人员",
    ),
    Station(
        "4",
        "还湘（世纪金源店）- 切菜1号员工（右）",
        "住宿和餐饮业/餐饮业/正餐服务/正餐服务/还湘（世纪金源店）/"
        "其他中餐烹饪人员/切菜1号员工（右）",
    ),
    Station(
        "5",
        "茶百道（世纪金源店）- 切水果、煮茶人员",
        "住宿和餐饮业/餐饮业/饮料及冷饮服务/其他饮料及冷饮服务/"
        "茶百道（世纪金源店）/其他调酒和茶艺人员/切水果、煮茶人员",
    ),
    Station(
        "6",
        "霸王茶姬（世纪金源店）- 切水果人员",
        "住宿和餐饮业/餐饮业/饮料及冷饮服务/其他饮料及冷饮服务/"
        "霸王茶姬（世纪金源店）/其他调酒和茶艺人员/切水果人员",
    ),
    Station(
        "7",
        "船歌饺子（世纪金源店）- 凉菜摊位",
        "住宿和餐饮业/餐饮业/正餐服务/正餐服务/船歌饺子（世纪金源店）/"
        "其他中餐烹饪人员/凉菜摊位",
    ),
    Station(
        "8",
        "还湘（世纪金源店）- 切菜2号员工（左）",
        "住宿和餐饮业/餐饮业/正餐服务/正餐服务/还湘（世纪金源店）/"
        "其他中餐烹饪人员/切菜2号员工（左）",
    ),
)
STATION_BY_ID = {station.station_id: station for station in STATIONS}

LOG_FIELDS = [
    "task_id",
    "created_at",
    "started_at",
    "ended_at",
    "duration_sec",
    "source_path",
    "folder_name",
    "disk_name",
    "station_id",
    "station_name",
    "shoot_date",
    "status",
    "transferred_bytes",
    "transferred_text",
    "error",
    "comment",
    "restored_from",
    "bag_count",
    "filtered_bags",
    "source_bytes",
    "remote_path",
]

RECORDING_PATTERN = re.compile(
    r"^camera_glove_recording_(\d{8})(?:[_-].*)?$",
    re.IGNORECASE,
)
PROGRESS_PATTERN = re.compile(
    r"([\d.,]+[KMGTP]?B?)\s+(\d+)%\s+([\d.,]+[a-zA-Z/]+)\s+([\d:]+)"
)
SUMMARY_PREFIXES = (
    "Number of",
    "Total file size",
    "Total transferred file size",
    "Literal data",
    "Matched data",
    "File list",
    "sent ",
    "received ",
    "total size",
    "speedup",
    "rsync error",
)
SIZE_PATTERN = re.compile(r"([\d.]+)\s*([KMGTP]?B?|B)", re.IGNORECASE)
SIZE_MULTIPLIERS = {
    "": 1,
    "B": 1,
    "K": 1024,
    "KB": 1024,
    "M": 1024**2,
    "MB": 1024**2,
    "G": 1024**3,
    "GB": 1024**3,
    "T": 1024**4,
    "TB": 1024**4,
    "P": 1024**5,
    "PB": 1024**5,
}


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def normalize_date(value: str) -> str | None:
    """接受 YYYYMMDD、YYYY-MM-DD、YYYY/MM/DD 或 YYYY.M.D。"""
    compact = re.fullmatch(r"(\d{4})(\d{2})(\d{2})", value.strip())
    separated = re.fullmatch(
        r"(\d{4})[./-](\d{1,2})[./-](\d{1,2})",
        value.strip(),
    )
    match = compact or separated
    if match is None:
        return None
    try:
        parsed = date(*(int(part) for part in match.groups()))
    except ValueError:
        return None
    return f"{parsed.year}.{parsed.month}.{parsed.day}"


def date_from_recording_name(name: str) -> str | None:
    match = RECORDING_PATTERN.fullmatch(name)
    return normalize_date(match.group(1)) if match else None


def format_size(value: int | float) -> str:
    size = float(value)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


def parse_size_to_bytes(value: str) -> int:
    match = SIZE_PATTERN.match(value.strip()) if value else None
    if match is None:
        return 0
    try:
        return int(float(match.group(1)) * SIZE_MULTIPLIERS[match.group(2).upper()])
    except (KeyError, ValueError):
        return 0


@dataclass(frozen=True)
class RecordingInfo:
    path: Path
    shoot_date: str
    disk_name: str
    bag_count: int
    small_bag_count: int
    total_bytes: int


def _disk_name(path: Path) -> str:
    parts = path.resolve().parts
    if len(parts) >= 4 and parts[1] == "media":
        return parts[3]
    return path.parent.name


def inspect_recording(path: Path, minimum_bag_bytes: int) -> RecordingInfo:
    source = path.expanduser().resolve()
    shoot_date = date_from_recording_name(source.name)
    if shoot_date is None:
        raise ValueError(f"录制目录名称中没有有效日期：{source.name}")
    bag_count = small_bag_count = total_bytes = 0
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
    return RecordingInfo(
        path=source,
        shoot_date=shoot_date,
        disk_name=_disk_name(source),
        bag_count=bag_count,
        small_bag_count=small_bag_count,
        total_bytes=total_bytes,
    )


def discover_recordings(root: Path, minimum_bag_bytes: int) -> list[RecordingInfo]:
    """递归发现录制目录；命中后停止深入该目录，避免重复任务。"""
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
    return [
        inspect_recording(path, minimum_bag_bytes)
        for path in sorted(candidates, key=lambda item: str(item))
    ]


def find_small_bags(source_path: Path, minimum_bag_bytes: int) -> list[str]:
    source = source_path.expanduser().resolve()
    small: list[str] = []
    for root, _directories, files in os.walk(source):
        for name in files:
            if not name.lower().endswith(".bag"):
                continue
            full_path = Path(root) / name
            try:
                if full_path.stat().st_size < minimum_bag_bytes:
                    small.append(full_path.relative_to(source).as_posix())
            except OSError:
                continue
    return sorted(small)


@dataclass(frozen=True)
class UploadSettings:
    server_user: str = "user"
    server_host: str = "192.168.10.59"
    server_port: int = 22
    remote_root: str = "/data/shijijingyuan"
    minimum_bag_bytes: int = 1024**3
    max_parallel: int = 2
    ledger_path: Path = Path("reports/upload_log.csv")

    def validate(self) -> None:
        if not self.server_user.strip() or not self.server_host.strip():
            raise ValueError("服务器用户和地址不能为空")
        if self.server_user.startswith("-") or self.server_host.startswith("-"):
            raise ValueError("服务器用户或地址格式无效")
        if re.search(r"[\s@]", self.server_user) or re.search(r"[\s/]", self.server_host):
            raise ValueError("服务器用户或地址格式无效")
        if not 1 <= self.server_port <= 65535:
            raise ValueError("SSH 端口必须在 1–65535 之间")
        if not PurePosixPath(self.remote_root).is_absolute():
            raise ValueError("服务器文件树根目录必须是绝对路径")
        if "\n" in self.remote_root or "\r" in self.remote_root:
            raise ValueError("服务器文件树根目录包含非法换行")
        if ".." in PurePosixPath(self.remote_root).parts:
            raise ValueError("服务器文件树根目录不能包含 ..")
        if self.minimum_bag_bytes < 0:
            raise ValueError("小 Bag 过滤阈值不能小于 0")
        if not 1 <= self.max_parallel <= 8:
            raise ValueError("并发数必须在 1–8 之间")

    @property
    def target(self) -> str:
        return f"{self.server_user}@{self.server_host}"

    def ssh_transport(self) -> str:
        return f"ssh -p {self.server_port}"


@dataclass
class UploadTask:
    task_id: int
    source_path: Path
    station_id: str
    shoot_date: str
    disk_name: str = ""
    comment: str = ""
    bag_count: int = 0
    source_bytes: int = 0
    status: str = "pending"
    progress: float = 0.0
    speed: str = ""
    eta: str = ""
    transferred: str = ""
    transferred_bytes: int = 0
    current_file: str = ""
    error: str = ""
    filtered_bags: int = 0
    restored_from: str = ""
    remote_path: str = ""
    created_at: str = field(default_factory=_now)
    started_at: str = ""
    ended_at: str = ""

    def validate(self) -> None:
        if not self.source_path.expanduser().is_dir():
            raise FileNotFoundError(f"来源录制目录不存在：{self.source_path}")
        if self.station_id not in STATION_BY_ID:
            raise ValueError(f"未知摊位编号：{self.station_id}")
        normalized = normalize_date(self.shoot_date)
        if normalized is None:
            raise ValueError(f"拍摄日期无效：{self.shoot_date}")
        self.shoot_date = normalized

    @property
    def station(self) -> Station:
        return STATION_BY_ID[self.station_id]

    def snapshot(self) -> dict[str, object]:
        return {
            "task_id": self.task_id,
            "source_path": str(self.source_path),
            "station_id": self.station_id,
            "station_name": self.station.name,
            "shoot_date": self.shoot_date,
            "disk_name": self.disk_name,
            "comment": self.comment,
            "bag_count": self.bag_count,
            "source_bytes": self.source_bytes,
            "status": self.status,
            "progress": self.progress,
            "speed": self.speed,
            "eta": self.eta,
            "transferred": self.transferred,
            "transferred_bytes": self.transferred_bytes,
            "current_file": self.current_file,
            "error": self.error,
            "filtered_bags": self.filtered_bags,
            "restored_from": self.restored_from,
            "remote_path": self.remote_path,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
        }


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
        "--info=progress2",
        "--stats",
    ]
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
        "ssh",
        "-p",
        str(settings.server_port),
        settings.target,
        f"mkdir -p -- {shlex.quote(remote)}",
    ]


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


class UploadLedger:
    """原子更新的一任务一行 CSV 台账，可兼容旧台账字段。"""

    def __init__(self, path: Path) -> None:
        self.path = path.expanduser().resolve()
        self._lock = threading.Lock()
        self._rows: dict[int, dict[str, str]] = {}
        self._load()

    def _load(self) -> None:
        if not self.path.is_file():
            return
        try:
            with self.path.open("r", encoding="utf-8", newline="") as stream:
                for row in csv.DictReader(stream):
                    try:
                        task_id = int(row.get("task_id", ""))
                    except ValueError:
                        continue
                    self._rows[task_id] = {key: row.get(key, "") for key in LOG_FIELDS}
        except OSError:
            return

    def rows(self) -> list[dict[str, str]]:
        with self._lock:
            return [dict(self._rows[key]) for key in sorted(self._rows)]

    def next_task_id(self) -> int:
        with self._lock:
            return max(self._rows, default=0) + 1

    def completed_paths(self) -> set[str]:
        with self._lock:
            return {
                row["source_path"]
                for row in self._rows.values()
                if row.get("status") == "completed"
            }

    def mark_unfinished_interrupted(self) -> int:
        changed = 0
        with self._lock:
            for row in self._rows.values():
                if row.get("status") in {"pending", "running", "paused"}:
                    row["status"] = "interrupted"
                    row["ended_at"] = _now()
                    previous = row.get("error", "")
                    row["error"] = (
                        f"{previous}；程序退出前未完成" if previous else "程序退出前未完成"
                    )
                    changed += 1
            if changed:
                self._flush_locked()
        return changed

    def upsert(self, task: UploadTask) -> None:
        with self._lock:
            self._rows[task.task_id] = self._task_row(task)
            self._flush_locked()

    def _task_row(self, task: UploadTask) -> dict[str, object]:
        duration = ""
        if task.started_at and task.ended_at:
            try:
                duration = str(
                    int(
                        (
                            datetime.fromisoformat(task.ended_at)
                            - datetime.fromisoformat(task.started_at)
                        ).total_seconds()
                    )
                )
            except ValueError:
                duration = ""
        return {
            "task_id": task.task_id,
            "created_at": task.created_at,
            "started_at": task.started_at,
            "ended_at": task.ended_at,
            "duration_sec": duration,
            "source_path": str(task.source_path),
            "folder_name": task.source_path.name,
            "disk_name": task.disk_name,
            "station_id": task.station_id,
            "station_name": task.station.name,
            "shoot_date": task.shoot_date,
            "status": task.status,
            "transferred_bytes": task.transferred_bytes,
            "transferred_text": task.transferred,
            "error": task.error,
            "comment": task.comment,
            "restored_from": task.restored_from,
            "bag_count": task.bag_count,
            "filtered_bags": task.filtered_bags,
            "source_bytes": task.source_bytes,
            "remote_path": task.remote_path,
        }

    def _flush_locked(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(f".{self.path.name}.{uuid.uuid4().hex}.tmp")
        try:
            with temporary.open("w", encoding="utf-8", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=LOG_FIELDS)
                writer.writeheader()
                for task_id in sorted(self._rows):
                    writer.writerow(
                        {
                            key: self._rows[task_id].get(key, "")
                            for key in LOG_FIELDS
                        }
                    )
            temporary.replace(self.path)
        finally:
            if temporary.exists():
                temporary.unlink()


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

    excluded = find_small_bags(task.source_path, settings.minimum_bag_bytes)
    task.filtered_bags = len(excluded)
    task.remote_path = remote_directory(task, settings)
    update(task, f"已过滤 {len(excluded)} 个小于阈值的 Bag")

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
                update(task, kind[1])
        return_code = process.wait()
        if cancel_event.is_set():
            raise InterruptedError("上传已取消")
        if return_code != 0:
            raise RuntimeError(f"rsync 退出码 {return_code}")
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
