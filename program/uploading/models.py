"""上传领域模型、摊位映射与通用格式规则。"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields
from datetime import date, datetime
import json
import os
from pathlib import Path, PurePosixPath
import re
import shlex
from typing import Mapping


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
    Station(
        "9",
        "北京合生汇拧季柠檬茶店- 切水果人员",
        "住宿和餐饮业/餐饮业/饮料及冷饮服务/其他饮料及冷饮服务/"
        "北京合生汇拧季柠檬茶店/其他调酒和茶艺人员/切水果人员",
    ),
    Station(
        "10",
        "淡马茶室（浙江杭州店）- 切水果煮茶摊位",
        "住宿和餐饮业/餐饮业/饮料及冷饮服务/其他饮料及冷饮服务/"
        "淡马茶室（浙江杭州店）/其他调酒和茶艺人员/切水果煮茶摊位",
    ),
    Station(
        "11",
        "深圳机加工- 机床加工人员",
        "制造业/金属制品业/机械零部件加工/机械零部件加工/"
        "深圳机加工/机械冷加工人员/机床加工人员",
    ),
    Station(
        "12",
        "赵师傅三明治（陕西西安店）- 三明治制作人员",
        "住宿和餐饮业/餐饮业/快餐服务/快餐服务/"
        "赵师傅三明治（陕西西安店）/其他西餐烹饪人员/三明治制作人员",
    ),
)
STATION_BY_ID = {station.station_id: station for station in STATIONS}
SUCCESS_MARKER = ".upload_success"
LEGACY_LOG_PATH = (
    Path(os.environ.get("UPLOAD_LOG_DIR", Path.home() / "upload-tool" / "log"))
    / "upload_log.csv"
)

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
    legacy_uploaded: bool = False
    device_serials: tuple[str, ...] = ()


@dataclass(frozen=True)
class DeviceStationMatch:
    """一次录制目录的设备号归类结果。"""

    status: str
    station_id: str | None
    serials: tuple[str, ...]

    @property
    def description(self) -> str:
        serial_text = "、".join(self.serials)
        if self.status == "matched" and self.station_id in STATION_BY_ID:
            return f"自动：{serial_text} → {STATION_BY_ID[self.station_id].name}"
        if self.status == "conflict":
            return f"{serial_text} → 映射冲突，请人工选择"
        if self.status == "unknown":
            return f"{serial_text} → 未配置，请人工选择"
        return "JSON 中未找到设备编号"


DEFAULT_DEVICE_STATION_MAP_PATH = (
    Path(__file__).resolve().parents[2] / "configs" / "upload_device_station_map.json"
)


def load_device_station_map(path: Path | None = None) -> dict[str, str]:
    """读取设备号到摊位编号的映射；坏配置按空映射处理。"""
    source = (path or DEFAULT_DEVICE_STATION_MAP_PATH).expanduser()
    try:
        payload = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(payload, dict):
        return {}
    raw_mappings = payload.get("mappings", payload)
    if not isinstance(raw_mappings, dict):
        return {}
    result: dict[str, str] = {}
    for raw_serial, raw_value in raw_mappings.items():
        serial = str(raw_serial).strip().upper()
        station_id = (
            raw_value.get("station_id") if isinstance(raw_value, dict) else raw_value
        )
        station_id = str(station_id or "").strip()
        if serial and station_id in STATION_BY_ID:
            result[serial] = station_id
    return result


def recognize_device_station(
    info: RecordingInfo,
    mappings: Mapping[str, str],
) -> DeviceStationMatch:
    """按录制目录里的全部设备号安全归类；相互冲突时不自动选择。"""
    serials = tuple(
        sorted(
            {
                str(value).strip().upper()
                for value in info.device_serials
                if str(value).strip()
            }
        )
    )
    if not serials:
        return DeviceStationMatch("missing", None, ())
    station_ids = {
        str(mappings[serial])
        for serial in serials
        if serial in mappings and str(mappings[serial]) in STATION_BY_ID
    }
    if not station_ids:
        return DeviceStationMatch("unknown", None, serials)
    if len(station_ids) > 1:
        return DeviceStationMatch("conflict", None, serials)
    return DeviceStationMatch("matched", station_ids.pop(), serials)

@dataclass(frozen=True)
class DiskInfo:
    path: Path
    label: str
    total_bytes: int
    free_bytes: int

@dataclass(frozen=True)
class DirectoryFilter:
    """录制目录级的筛选规则，用于在预览中剔除残缺/无关目录。

    注意与 ``UploadSettings.minimum_bag_bytes`` 区分：后者按单个 ``.bag`` 文件
    过滤小包；本规则按整目录的 Bag 数、总大小、名称关键字筛选。
    """

    min_bag_count: int = 0
    min_bytes: int = 0
    name_keyword: str = ""

    def matches(self, info: RecordingInfo) -> tuple[bool, str]:
        """命中返回 ``(True, "")``；未命中返回 ``(False, 原因)``，原因供预览展示。"""
        if self.min_bag_count and info.bag_count < self.min_bag_count:
            return False, f"Bag 数 {info.bag_count} < {self.min_bag_count}"
        if self.min_bytes and info.total_bytes < self.min_bytes:
            return (
                False,
                f"大小 {format_size(info.total_bytes)} < {format_size(self.min_bytes)}",
            )
        keyword = self.name_keyword.strip()
        if keyword and keyword.lower() not in info.path.name.lower():
            return False, f"名称不含「{keyword}」"
        return True, ""

def ssh_control_path() -> str:
    """返回与旧 TUI 兼容的 SSH ControlMaster socket 模板。"""
    runtime = os.environ.get("XDG_RUNTIME_DIR") or "/tmp"
    uid = os.getuid() if hasattr(os, "getuid") else 1000
    return str(Path(runtime) / f"cam-ssh-python-{uid}-%C")


@dataclass(frozen=True)
class UploadSettings:
    server_user: str = "user"
    server_host: str = "192.168.10.59"
    server_port: int = 22
    remote_root: str = "/data/litchi_data"
    minimum_bag_bytes: int = 1024**3
    max_parallel: int = 2
    ledger_path: Path = LEGACY_LOG_PATH
    write_success_marker: bool = True
    use_ssh_control_master: bool = True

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

    def ssh_arguments(self) -> list[str]:
        arguments = ["ssh", "-p", str(self.server_port)]
        if self.use_ssh_control_master and os.name == "posix":
            arguments.extend(
                [
                    "-o",
                    "ControlMaster=auto",
                    "-o",
                    "ControlPersist=10m",
                    "-o",
                    f"ControlPath={ssh_control_path()}",
                ]
            )
        return arguments

    def ssh_transport(self) -> str:
        return shlex.join(self.ssh_arguments())

    def to_dict(self) -> dict[str, object]:
        """序列化为可经 IPC 传输的 dict（ledger_path 转 str 以可 JSON）。"""
        payload = asdict(self)
        payload["ledger_path"] = str(payload["ledger_path"])
        return payload

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> UploadSettings:
        """to_dict 的逆；忽略未知字段，兼容后续新增字段。"""
        names = {f.name for f in fields(cls)}
        kwargs = {k: v for k, v in data.items() if k in names}
        if "ledger_path" in kwargs:
            kwargs["ledger_path"] = Path(str(kwargs["ledger_path"]))
        return cls(**kwargs)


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

    @classmethod
    def from_snapshot(cls, data: dict[str, object]) -> UploadTask:
        """snapshot() 的逆，用于从 IPC 事件/台账重建任务。

        忽略 snapshot 里派生的 station_name（由 station_id 计算），以及
        snapshot 可能新增、但本类尚未识别的字段。
        """
        names = {f.name for f in fields(cls)}
        kwargs = {k: v for k, v in data.items() if k in names}
        if "source_path" in kwargs:
            kwargs["source_path"] = Path(str(kwargs["source_path"]))
        return cls(**kwargs)


@dataclass(frozen=True)
class DiskTag:
    """U 盘的批次标签：别名 + 备注。同一内容周期内按 UUID 复用。"""

    label: str = ""
    note: str = ""

    def is_empty(self) -> bool:
        return not (self.label.strip() or self.note.strip())

    def as_comment(self) -> str:
        parts = [self.label.strip(), self.note.strip()]
        return " · ".join(part for part in parts if part)

