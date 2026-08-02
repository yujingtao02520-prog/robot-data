"""Persistent multi-source/multi-output extraction task queue."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
from typing import Any, Iterable


QUEUE_SCHEMA = "robot_data.task_queue.v1"


def _resolved(path: Path | str) -> Path:
    return Path(path).expanduser().resolve()


def task_id_for_source(source_dir: Path) -> str:
    source = _resolved(source_dir)
    digest = hashlib.sha1(str(source).encode("utf-8")).hexdigest()[:8]
    return f"{source.name}-{digest}"


def default_output_dir(source_dir: Path, output_base: Path | None = None) -> Path:
    source = _resolved(source_dir)
    name = f"{source.name}_align_v3"
    if output_base is not None:
        return _resolved(output_base) / name
    return source.with_name(name)


@dataclass
class ExtractionTask:
    source_dir: Path
    output_dir: Path
    bags: tuple[Path, ...]
    task_id: str = ""
    status: str = "pending"
    progress: float = 0.0
    error: str = ""

    def __post_init__(self) -> None:
        self.source_dir = _resolved(self.source_dir)
        self.output_dir = _resolved(self.output_dir)
        self.bags = tuple(sorted(_resolved(path) for path in self.bags))
        if not self.task_id:
            self.task_id = task_id_for_source(self.source_dir)

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "source_dir": str(self.source_dir),
            "output_dir": str(self.output_dir),
            "bags": [str(path) for path in self.bags],
            "status": self.status,
            "progress": round(float(self.progress), 6),
            "error": self.error,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ExtractionTask":
        return cls(
            task_id=str(data.get("task_id") or ""),
            source_dir=Path(data["source_dir"]),
            output_dir=Path(data["output_dir"]),
            bags=tuple(Path(path) for path in data.get("bags") or ()),
            status=str(data.get("status") or "pending"),
            progress=float(data.get("progress") or 0.0),
            error=str(data.get("error") or ""),
        )


def tasks_from_bags(
    bag_paths: Iterable[Path],
    output_base: Path | None = None,
) -> list[ExtractionTask]:
    grouped: dict[Path, list[Path]] = {}
    for path in bag_paths:
        bag = _resolved(path)
        if bag.suffix.lower() != ".bag":
            continue
        grouped.setdefault(bag.parent, []).append(bag)
    return [
        ExtractionTask(
            source_dir=source,
            output_dir=default_output_dir(source, output_base),
            bags=tuple(bags),
        )
        for source, bags in sorted(grouped.items(), key=lambda item: str(item[0]))
    ]


def discover_tasks(root: Path, output_base: Path | None = None) -> list[ExtractionTask]:
    root = _resolved(root)
    bags = [
        path
        for path in root.rglob("*.bag")
        if not any(
            "_align" in part.lower()
            for part in path.relative_to(root).parts[:-1]
        )
    ]
    return tasks_from_bags(bags, output_base)


def save_task_queue(
    path: Path,
    tasks: Iterable[ExtractionTask],
    *,
    defaults: dict[str, Any] | None = None,
) -> None:
    target = _resolved(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema": QUEUE_SCHEMA,
        "defaults": defaults or {},
        "tasks": [task.to_dict() for task in tasks],
    }
    temporary = target.with_name(f".{target.name}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    temporary.replace(target)


def load_task_queue(path: Path) -> tuple[list[ExtractionTask], dict[str, Any]]:
    source = _resolved(path)
    data = json.loads(source.read_text(encoding="utf-8"))
    if data.get("schema") != QUEUE_SCHEMA:
        raise ValueError(f"不支持的任务队列格式：{data.get('schema')}")
    tasks = [ExtractionTask.from_dict(item) for item in data.get("tasks") or ()]
    return tasks, dict(data.get("defaults") or {})
