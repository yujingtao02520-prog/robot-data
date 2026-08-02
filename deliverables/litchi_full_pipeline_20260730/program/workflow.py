"""现场 Bag 入库、D2C 处理与统计的可恢复全流程编排。

每条 route 对应一个门店/工位/日期，且不会修改现场源目录：

incoming_root/<route.source>
    -> server_root/raw/<门店_工位>/<日期>/...
    -> server_root/processed/<门店_工位>/<日期>/...
    -> server_root/reports/<门店_工位>/<日期>/...
"""
from __future__ import annotations

import csv
from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import subprocess
import sys
import time
from typing import Any, Callable, Iterable
import uuid

from program.batch_config import BatchConfig
from program.extractor import batch_directory_parts


WORKFLOW_SCHEMA = "robot_data.full_workflow.v1"
ProgressCallback = Callable[[str], None]
INVENTORY_FIELDS = [
    "source_relative_path",
    "file_name",
    "file_size_bytes",
    "modified_at",
    "bag_duration_ms",
    "quality_status",
    "quality_reason",
    "sdk_color_size",
    "sdk_depth_size",
    "archive_status",
    "archive_path",
    "archive_sidecar_path",
    "processing_status",
    "output_dir",
    "manifest_path",
    "validation_status",
    "validation_path",
    "error",
]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _resolved(path: Path | str, base: Path | None = None) -> Path:
    value = Path(path).expanduser()
    if not value.is_absolute() and base is not None:
        value = base / value
    return value.resolve()


def _atomic_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def _atomic_csv(path: Path, rows: Iterable[dict[str, Any]], fields: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    with temporary.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    temporary.replace(path)


def _file_tree_statistics(root: Path) -> dict[str, int]:
    """统计普通文件数量及其字节数。"""
    if not root.exists():
        return {"file_count": 0, "total_bytes": 0}
    file_count = total_bytes = 0
    for path in root.rglob("*"):
        if path.is_file() and not path.is_symlink():
            file_count += 1
            total_bytes += path.stat().st_size
    return {"file_count": file_count, "total_bytes": total_bytes}


@dataclass(frozen=True)
class BagQualityOptions:
    """现场 Bag 的入库门槛。SDK 试读不会写出派生文件。"""

    minimum_size_bytes: int = 1
    minimum_stable_age_seconds: int = 0
    sdk_probe: bool = True
    probe_timeout_seconds: float = 10.0

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "BagQualityOptions":
        data = data or {}
        fields = cls.__dataclass_fields__
        return cls(**{key: value for key, value in data.items() if key in fields})

    def validate(self) -> None:
        if self.minimum_size_bytes < 1:
            raise ValueError("quality.minimum_size_bytes 必须至少为 1")
        if self.minimum_stable_age_seconds < 0:
            raise ValueError("quality.minimum_stable_age_seconds 不能小于 0")
        if self.probe_timeout_seconds <= 0:
            raise ValueError("quality.probe_timeout_seconds 必须大于 0")


@dataclass(frozen=True)
class WorkflowRoute:
    """一个现场来源目录及其应归属的业务批次。"""

    source: Path
    batch: BatchConfig

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "WorkflowRoute":
        if not data.get("source"):
            raise ValueError("每条 route 都必须提供 source")
        batch_data = data.get("batch") or data.get("batch_config")
        if not isinstance(batch_data, dict):
            raise ValueError("每条 route 都必须提供 batch 对象")
        return cls(
            source=Path(str(data["source"])),
            batch=BatchConfig.from_dict(batch_data),
        )

    def destination_parts(self) -> tuple[str, str]:
        errors = self.batch.metadata.validate()
        if errors:
            raise ValueError(f"批次 {self.batch.batch_id} 元数据无效：{'；'.join(errors)}")
        store_station, collection_date = batch_directory_parts(self.batch)
        if not store_station or not collection_date:
            raise ValueError(f"批次 {self.batch.batch_id} 无法生成门店/工位/日期目录")
        return store_station, collection_date


@dataclass(frozen=True)
class WorkflowConfig:
    incoming_root: Path
    server_root: Path
    routes: tuple[WorkflowRoute, ...]
    quality: BagQualityOptions = field(default_factory=BagQualityOptions)
    schema: str = WORKFLOW_SCHEMA

    @classmethod
    def from_file(
        cls,
        path: Path,
        *,
        incoming_root: Path | None = None,
        server_root: Path | None = None,
    ) -> "WorkflowConfig":
        source = path.expanduser().resolve()
        data = json.loads(source.read_text(encoding="utf-8"))
        if data.get("schema", WORKFLOW_SCHEMA) != WORKFLOW_SCHEMA:
            raise ValueError(f"不支持的全流程配置格式：{data.get('schema')}")
        base = source.parent
        configured_incoming = incoming_root or data.get("incoming_root")
        configured_server = server_root or data.get("server_root")
        if not configured_incoming or not configured_server:
            raise ValueError("配置必须提供 incoming_root 和 server_root")
        routes_data = data.get("routes") or []
        if not routes_data:
            raise ValueError("配置至少需要一条 routes 记录")
        return cls(
            incoming_root=_resolved(configured_incoming, base),
            server_root=_resolved(configured_server, base),
            routes=tuple(WorkflowRoute.from_dict(item) for item in routes_data),
            quality=BagQualityOptions.from_dict(data.get("quality")),
            schema=data.get("schema", WORKFLOW_SCHEMA),
        )

    def validate(self) -> None:
        self.quality.validate()
        if not self.incoming_root.is_dir():
            raise FileNotFoundError(f"现场数据根目录不存在：{self.incoming_root}")
        for route in self.routes:
            source = self.incoming_root / route.source
            if not source.is_dir():
                raise FileNotFoundError(f"来源目录不存在：{source}")
            route.destination_parts()


def _probe_bag_with_sdk(path: Path, timeout_seconds: float) -> dict[str, Any]:
    """只读取一帧 RGB-D，确认当前 Orbbec SDK 可解码 Bag。"""
    # 延迟导入，使仅查看配置/库存时无需加载二进制 SDK。
    from program.extractor import _load_runtime

    _, _, sdk = _load_runtime()
    playback = sdk["PlaybackDevice"](str(path))
    duration_ms = max(0, int(playback.get_duration()))
    pipeline = None
    try:
        pipeline = sdk["Pipeline"](playback)
        config = sdk["Config"]()
        config.enable_stream(sdk["OBSensorType"].COLOR_SENSOR)
        config.enable_stream(sdk["OBSensorType"].DEPTH_SENSOR)
        try:
            aggregate_mode = sdk["OBFrameAggregateOutputMode"].OB_FRAME_AGGREGATE_OUTPUT_ALL_TYPE_FRAME_REQUIRE
            config.set_frame_aggregate_output_mode(aggregate_mode)
        except Exception:
            # 较早 SDK 没有此选项，后续仍会检查双流是否齐全。
            pass
        pipeline.start(config)
        deadline = time.monotonic() + timeout_seconds
        while time.monotonic() < deadline:
            frames = pipeline.wait_for_frames(100)
            if frames is None:
                continue
            color = frames.get_color_frame()
            depth = frames.get_depth_frame()
            if color is None or depth is None:
                continue
            color_size = [int(color.get_width()), int(color.get_height())]
            depth_size = [int(depth.get_width()), int(depth.get_height())]
            if min(*color_size, *depth_size) <= 0:
                raise RuntimeError("RGB 或 Depth 帧尺寸无效")
            return {
                "duration_ms": duration_ms,
                "color_size": color_size,
                "depth_size": depth_size,
            }
        raise RuntimeError(f"{timeout_seconds:g} 秒内未读到同时包含 RGB 和 Depth 的帧")
    finally:
        if pipeline is not None:
            try:
                pipeline.stop()
            except Exception:
                pass


def inspect_bag(
    path: Path,
    options: BagQualityOptions,
    *,
    skip_sdk_probe: bool = False,
) -> dict[str, Any]:
    """返回可序列化的入库检查记录；不会修改现场文件。"""
    source = path.resolve()
    item: dict[str, Any] = {
        "source_path": str(source),
        "source_relative_path": "",
        "file_name": source.name,
        "file_size_bytes": 0,
        "modified_at": None,
        "bag_duration_ms": None,
        "quality_status": "rejected",
        "quality_reason": "",
        "sdk_probe": None,
        "archive_status": "pending",
        "archive_path": "",
        "archive_sidecar_path": "",
        "processing_status": "pending",
        "output_dir": "",
        "manifest_path": "",
        "validation_status": "pending",
        "validation_path": "",
        "error": "",
    }
    if not source.is_file() or source.suffix.lower() != ".bag":
        item["quality_reason"] = "不是可读取的 .bag 常规文件"
        return item
    stat = source.stat()
    item["file_size_bytes"] = stat.st_size
    item["modified_at"] = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat()
    if stat.st_size < options.minimum_size_bytes:
        item["quality_reason"] = f"文件小于最小阈值 {options.minimum_size_bytes} bytes"
        return item
    age = max(0.0, time.time() - stat.st_mtime)
    if age < options.minimum_stable_age_seconds:
        item["quality_status"] = "deferred"
        item["quality_reason"] = (
            f"文件仅稳定 {age:.1f} 秒，小于要求的 {options.minimum_stable_age_seconds} 秒"
        )
        return item
    if options.sdk_probe and not skip_sdk_probe:
        try:
            probe = _probe_bag_with_sdk(source, options.probe_timeout_seconds)
        except Exception as exc:
            item["quality_reason"] = f"SDK RGB-D 试读失败：{exc}"
            return item
        item["sdk_probe"] = probe
        item["bag_duration_ms"] = probe.get("duration_ms")
    else:
        item["sdk_probe"] = {"status": "skipped"}
    item["quality_status"] = "accepted"
    item["quality_reason"] = "通过文件和 RGB-D 可读性检查"
    return item


def _copy_file_atomically(source: Path, target: Path) -> str:
    """复制并校验文件大小；已有同大小文件可安全复用。"""
    source = source.resolve()
    target = target.resolve()
    if source == target:
        return "already_present"
    target.parent.mkdir(parents=True, exist_ok=True)
    source_size = source.stat().st_size
    if target.exists():
        if target.is_file() and target.stat().st_size == source_size:
            return "already_present"
        raise FileExistsError(f"目标路径已存在且大小不一致：{target}")
    temporary = target.with_name(f".{target.name}.{uuid.uuid4().hex}.partial")
    try:
        shutil.copy2(source, temporary)
        if temporary.stat().st_size != source_size:
            raise IOError(f"传输后文件大小不一致：{source} -> {target}")
        temporary.replace(target)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise
    return "copied"


def _companion_intrinsics_path(bag: Path) -> Path | None:
    candidate = bag.with_name(f"{bag.stem}_intrinsics.json")
    return candidate if candidate.is_file() else None


def _route_roots(config: WorkflowConfig, route: WorkflowRoute) -> dict[str, Path]:
    store_station, collection_date = route.destination_parts()
    return {
        layer: config.server_root / layer / store_station / collection_date
        for layer in ("raw", "processed", "reports")
    }


def _flatten_record(record: dict[str, Any]) -> dict[str, Any]:
    probe = record.get("sdk_probe") or {}
    return {
        "source_relative_path": record["source_relative_path"],
        "file_name": record["file_name"],
        "file_size_bytes": record["file_size_bytes"],
        "modified_at": record["modified_at"],
        "bag_duration_ms": record["bag_duration_ms"],
        "quality_status": record["quality_status"],
        "quality_reason": record["quality_reason"],
        "sdk_color_size": "x".join(str(value) for value in probe.get("color_size") or []),
        "sdk_depth_size": "x".join(str(value) for value in probe.get("depth_size") or []),
        "archive_status": record["archive_status"],
        "archive_path": record["archive_path"],
        "archive_sidecar_path": record["archive_sidecar_path"],
        "processing_status": record["processing_status"],
        "output_dir": record["output_dir"],
        "manifest_path": record["manifest_path"],
        "validation_status": record["validation_status"],
        "validation_path": record["validation_path"],
        "error": record["error"],
    }


def _summary(records: list[dict[str, Any]], roots: dict[str, Path]) -> dict[str, Any]:
    accepted = [item for item in records if item["quality_status"] == "accepted"]
    rejected = [item for item in records if item["quality_status"] == "rejected"]
    deferred = [item for item in records if item["quality_status"] == "deferred"]
    archived = [item for item in records if item["archive_status"] in {"copied", "already_present"}]
    processed = [item for item in records if item["processing_status"] == "succeeded"]
    processing_failed = [item for item in records if item["processing_status"] == "failed"]
    validation_accepted = [item for item in records if item["validation_status"] == "accepted"]
    validation_rejected = [
        item for item in records if item["validation_status"] in {"rejected", "failed"}
    ]
    modified = sorted(item["modified_at"] for item in records if item["modified_at"])
    durations = [
        int(item["bag_duration_ms"])
        for item in accepted
        if item["bag_duration_ms"] is not None
    ]
    return {
        "bag_counts": {
            "discovered": len(records),
            "accepted": len(accepted),
            "rejected": len(rejected),
            "deferred": len(deferred),
            "archived": len(archived),
            "processed": len(processed),
            "processing_failed": len(processing_failed),
            "validation_accepted": len(validation_accepted),
            "validation_rejected": len(validation_rejected),
        },
        "bag_size_bytes": {
            "discovered": sum(int(item["file_size_bytes"]) for item in records),
            "accepted": sum(int(item["file_size_bytes"]) for item in accepted),
            "rejected": sum(int(item["file_size_bytes"]) for item in rejected),
        },
        "time": {
            "source_modified_first": modified[0] if modified else None,
            "source_modified_last": modified[-1] if modified else None,
            "bag_duration_ms_total": sum(durations),
            "bag_duration_ms_known_count": len(durations),
        },
        "file_tree": {layer: _file_tree_statistics(root) for layer, root in roots.items()},
    }


def _write_route_report(
    route: WorkflowRoute,
    roots: dict[str, Path],
    records: list[dict[str, Any]],
    stage: str,
    started_at: str,
) -> dict[str, Any]:
    report_root = roots["reports"]
    payload = {
        "schema": "robot_data.full_workflow_route_report.v1",
        "generated_at": _now(),
        "started_at": started_at,
        "stage": stage,
        "batch": route.batch.to_dict(),
        "roots": {name: str(path) for name, path in roots.items()},
        "summary": _summary(records, roots),
        "bags": records,
    }
    _atomic_json(report_root / "workflow_status.json", payload)
    flattened = [_flatten_record(record) for record in records]
    _atomic_csv(report_root / "bag_inventory.csv", flattened, INVENTORY_FIELDS)
    _atomic_csv(
        report_root / "bad_bags.csv",
        [
            row
            for row in flattened
            if row["quality_status"] in {"rejected", "deferred"}
        ],
        INVENTORY_FIELDS,
    )
    return payload


def _validation_script() -> Path:
    return Path(__file__).resolve().parents[1] / "tools" / "validate_rgbd_export.py"


def _validate_export(output_dir: Path, validation_path: Path) -> dict[str, Any]:
    """运行独立验收器；验收失败是记录结果，不中断其它 Bag。"""
    validation_path.parent.mkdir(parents=True, exist_ok=True)
    completed = subprocess.run(
        [
            sys.executable,
            str(_validation_script()),
            str(output_dir),
            "--result-json",
            str(validation_path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if validation_path.is_file():
        result = json.loads(validation_path.read_text(encoding="utf-8"))
        result["validator_return_code"] = completed.returncode
        return result
    stderr = completed.stderr.strip() or completed.stdout.strip()
    raise RuntimeError(f"验收器没有生成结果（exit={completed.returncode}）：{stderr}")


def _existing_successful_manifest(output_dir: Path) -> dict[str, Any] | None:
    manifest_path = output_dir / "manifest.json"
    if not manifest_path.is_file():
        return None
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception:
        return None
    return manifest if manifest.get("status") == "succeeded" else None


def _write_global_summary(
    config: WorkflowConfig,
    route_reports: list[dict[str, Any]],
) -> dict[str, Any]:
    total_counts: dict[str, int] = {}
    total_sizes: dict[str, int] = {}
    all_successful = True
    stalls: list[dict[str, Any]] = []
    for report in route_reports:
        summary = report["summary"]
        counts = summary["bag_counts"]
        sizes = summary["bag_size_bytes"]
        for name, value in counts.items():
            total_counts[name] = total_counts.get(name, 0) + int(value)
        for name, value in sizes.items():
            total_sizes[name] = total_sizes.get(name, 0) + int(value)
        all_successful = (
            all_successful
            and counts["processing_failed"] == 0
            and counts["validation_rejected"] == 0
        )
        metadata = report["batch"]["metadata"]
        stalls.append(
            {
                "store_name": metadata.get("store_name", ""),
                "workstation": metadata.get("location_code", ""),
                "collection_date": metadata.get("collection_date", ""),
                "batch_id": report["batch"].get("batch_id", ""),
                "summary": summary,
                "report_path": str(Path(report["roots"]["reports"]) / "workflow_status.json"),
            }
        )
    payload = {
        "schema": "robot_data.full_workflow_summary.v1",
        "generated_at": _now(),
        "incoming_root": str(config.incoming_root),
        "server_root": str(config.server_root),
        "status": "completed" if all_successful else "completed_with_issues",
        "totals": {"bag_counts": total_counts, "bag_size_bytes": total_sizes},
        "stalls": stalls,
    }
    root = config.server_root / "reports"
    _atomic_json(root / "workflow_summary.json", payload)
    _atomic_csv(
        root / "workflow_summary.csv",
        [
            {
                "store_name": stall["store_name"],
                "workstation": stall["workstation"],
                "collection_date": stall["collection_date"],
                "batch_id": stall["batch_id"],
                **stall["summary"]["bag_counts"],
                **{
                    f"size_{name}": value
                    for name, value in stall["summary"]["bag_size_bytes"].items()
                },
            }
            for stall in stalls
        ],
        [
            "store_name",
            "workstation",
            "collection_date",
            "batch_id",
            "discovered",
            "accepted",
            "rejected",
            "deferred",
            "archived",
            "processed",
            "processing_failed",
            "validation_accepted",
            "validation_rejected",
            "size_discovered",
            "size_accepted",
            "size_rejected",
        ],
    )
    return payload


def run_workflow(
    config: WorkflowConfig,
    *,
    skip_sdk_probe: bool = False,
    progress: ProgressCallback | None = None,
) -> dict[str, Any]:
    """兼容旧调用，完整流程统一由可选择阶段的执行器处理。"""
    from program.workflow_stages import run_selected_workflow

    return run_selected_workflow(
        config,
        skip_sdk_probe=skip_sdk_probe,
        progress=progress,
    )

