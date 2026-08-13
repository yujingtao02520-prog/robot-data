"""上传单实例锁、CSV 台账与移动盘偏好持久化。"""
from __future__ import annotations

import csv
from datetime import datetime
import json
import os
from pathlib import Path
import threading
import uuid

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows fallback
    fcntl = None

from program.uploading.models import (
    DirectoryFilter,
    DiskTag,
    LOG_FIELDS,
    UploadTask,
    _now,
)


class UploadInstanceLock:
    """与旧 upload-tui 共用锁名，阻止两个管理器重复上传。"""

    def __init__(self, path: Path | None = None) -> None:
        runtime = os.environ.get("XDG_RUNTIME_DIR") or "/tmp"
        uid = os.getuid() if hasattr(os, "getuid") else 1000
        self.path = path or Path(runtime) / f"camera_dataset_upload_tui_{uid}.lock"
        self._stream = None

    def acquire(self) -> bool:
        if fcntl is None:
            return True
        self.path.parent.mkdir(parents=True, exist_ok=True)
        stream = self.path.open("w", encoding="utf-8")
        try:
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            stream.close()
            return False
        self._stream = stream
        return True

    def release(self) -> None:
        stream, self._stream = self._stream, None
        if stream is None:
            return
        if fcntl is not None:
            try:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
        stream.close()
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

    def reload(self) -> None:
        """重读磁盘（daemon 为唯一写者时，GUI 缓存会 stale）。"""
        with self._lock:
            self._rows.clear()
            self._load()

    def rows(self) -> list[dict[str, str]]:
        with self._lock:
            return [dict(self._rows[key]) for key in sorted(self._rows)]

    def next_task_id(self) -> int:
        with self._lock:
            return max(self._rows, default=0) + 1

    def get_row(self, task_id: int) -> dict[str, str] | None:
        with self._lock:
            row = self._rows.get(int(task_id))
            return dict(row) if row is not None else None

    def merge_from(self, source_path: Path) -> tuple[int, int]:
        """无损合并旧 TUI/其他 GUI 台账，冲突 ID 自动重编号。"""
        source = source_path.expanduser().resolve()
        if source == self.path or not source.is_file():
            return 0, 0
        incoming = UploadLedger(source).rows()
        added = skipped = 0
        with self._lock:
            signatures = {
                (
                    row.get("created_at", ""),
                    row.get("source_path", ""),
                    row.get("station_id", ""),
                    row.get("shoot_date", ""),
                    row.get("status", ""),
                )
                for row in self._rows.values()
            }
            next_id = max(self._rows, default=0) + 1
            for row in incoming:
                signature = (
                    row.get("created_at", ""),
                    row.get("source_path", ""),
                    row.get("station_id", ""),
                    row.get("shoot_date", ""),
                    row.get("status", ""),
                )
                if signature in signatures:
                    skipped += 1
                    continue
                try:
                    requested_id = int(row.get("task_id") or 0)
                except ValueError:
                    requested_id = 0
                task_id = requested_id if requested_id > 0 and requested_id not in self._rows else next_id
                while task_id in self._rows:
                    task_id += 1
                next_id = max(next_id, task_id + 1)
                copied = {key: row.get(key, "") or "" for key in LOG_FIELDS}
                if task_id != requested_id and requested_id:
                    copied["restored_from"] = copied.get("restored_from") or f"import:{requested_id}"
                copied["task_id"] = str(task_id)
                self._rows[task_id] = copied
                signatures.add(signature)
                added += 1
            if added:
                self._flush_locked()
        return added, skipped

    def completed_paths(self) -> set[str]:
        with self._lock:
            return {
                row["source_path"]
                for row in self._rows.values()
                if row.get("status") == "completed"
                and not self._all_bags_were_filtered(row)
            }

    @staticmethod
    def _all_bags_were_filtered(row: dict[str, str]) -> bool:
        """识别旧实现曾产生的“全 Bag 被过滤但仍完成”的不可信记录。"""
        try:
            bag_count = int(row.get("bag_count") or 0)
            filtered_bags = int(row.get("filtered_bags") or 0)
        except (TypeError, ValueError):
            return False
        return bag_count > 0 and filtered_bags >= bag_count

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
            row = self._task_row(task)
            self._rows[task.task_id] = {
                key: str(row.get(key, "") or "") for key in LOG_FIELDS
            }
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

class UploadPrefs:
    """原子读写 U 盘标签（按 UUID）与默认筛选规则。

    存储结构：``{"tags": {uuid: {"label": ..., "note": ...}}, "default_filter": {...}}``。
    写入用 tmp+replace 原子替换，与 ``UploadLedger`` 一致。
    """

    def __init__(self, path: Path) -> None:
        self.path = path.expanduser().resolve()
        self._lock = threading.Lock()
        self._tags: dict[str, dict[str, str]] = {}
        self._filter = DirectoryFilter()
        self._load()

    def _load(self) -> None:
        if not self.path.is_file():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(data, dict):
            return
        raw_tags = data.get("tags")
        if isinstance(raw_tags, dict):
            self._tags = {
                str(key): {
                    "label": str(value.get("label", "")) if isinstance(value, dict) else "",
                    "note": str(value.get("note", "")) if isinstance(value, dict) else "",
                }
                for key, value in raw_tags.items()
            }
        filt = data.get("default_filter")
        if isinstance(filt, dict):
            try:
                self._filter = DirectoryFilter(
                    min_bag_count=int(filt.get("min_bag_count", 0) or 0),
                    min_bytes=int(filt.get("min_bytes", 0) or 0),
                    name_keyword=str(filt.get("name_keyword", "") or ""),
                )
            except (TypeError, ValueError):
                pass

    def tag_for(self, uuid_value: str | None) -> DiskTag:
        if not uuid_value:
            return DiskTag()
        with self._lock:
            entry = self._tags.get(uuid_value, {})
        return DiskTag(label=entry.get("label", ""), note=entry.get("note", ""))

    def set_tag(self, uuid_value: str, tag: DiskTag) -> None:
        with self._lock:
            if tag.is_empty():
                self._tags.pop(uuid_value, None)
            else:
                self._tags[uuid_value] = {"label": tag.label, "note": tag.note}
            self._flush_locked()

    def default_filter(self) -> DirectoryFilter:
        with self._lock:
            return self._filter

    def set_default_filter(self, filt: DirectoryFilter) -> None:
        with self._lock:
            self._filter = filt
            self._flush_locked()

    def _flush_locked(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "tags": self._tags,
            "default_filter": {
                "min_bag_count": self._filter.min_bag_count,
                "min_bytes": self._filter.min_bytes,
                "name_keyword": self._filter.name_keyword,
            },
        }
        temporary = self.path.with_name(f".{self.path.name}.{uuid.uuid4().hex}.tmp")
        try:
            temporary.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            temporary.replace(self.path)
        finally:
            if temporary.exists():
                temporary.unlink()


def upload_task_from_row(row: dict[str, str], task_id: int) -> UploadTask:
    """按旧 TUI ``re <ID>`` 语义从台账生成一个新的待上传任务。"""
    source = Path(row.get("source_path", "")).expanduser()
    task = UploadTask(
        task_id=task_id,
        source_path=source,
        station_id=row.get("station_id", ""),
        shoot_date=row.get("shoot_date", ""),
        disk_name=row.get("disk_name", ""),
        comment=row.get("comment", ""),
        bag_count=int(row.get("bag_count") or 0),
        source_bytes=int(row.get("source_bytes") or 0),
        restored_from=row.get("task_id", ""),
    )
    task.validate()
    return task
