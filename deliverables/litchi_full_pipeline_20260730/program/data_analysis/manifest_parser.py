"""manifest.json 解析模块

解析已解析数据的 manifest.json 文件，提供结构化的数据访问。
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass
class MatchDeltaStats:
    """时间差统计数据"""
    median: float
    p95: float
    p99: float
    max: int
    exceeded_count: int

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> MatchDeltaStats:
        """从字典创建实例"""
        return cls(
            median=float(data.get("median", 0.0)),
            p95=float(data.get("p95", 0.0)),
            p99=float(data.get("p99", 0.0)),
            max=int(data.get("max", 0)),
            exceeded_count=int(data.get("exceeded_count", 0)),
        )


@dataclass
class BatchInfo:
    """批次信息"""
    batch_id: str
    store_name: str = ""
    location_code: str = ""
    operator: str = ""
    operator_id: str = ""
    collection_date: str = ""
    device_group_id: str = ""
    notes: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> BatchInfo:
        """从字典创建实例"""
        tags = data.get("metadata_tags", {})
        return cls(
            batch_id=data.get("batch_id", ""),
            store_name=tags.get("store_name", ""),
            location_code=tags.get("location_code", ""),
            operator=tags.get("operator", ""),
            operator_id=tags.get("operator_id", ""),
            collection_date=tags.get("collection_date", ""),
            device_group_id=tags.get("device_group_id", ""),
            notes=tags.get("notes", ""),
        )


@dataclass
class BagManifest:
    """Bag 解析后的 manifest 数据"""
    schema: str
    status: str
    input_bag: str
    output_dir: str
    duration_ms: int
    elapsed_seconds: float
    matched_frames: int
    rejected_framesets: int
    rgb_size: tuple[int, int]
    depth_size: tuple[int, int]
    depth_chunks: list[str]
    depth_scale_mm_min: float
    depth_scale_mm_max: float
    match_delta_stats: MatchDeltaStats
    batch_info: BatchInfo | None
    has_rgb_images: bool
    has_aligned_depth: bool
    has_rgb_video: bool
    has_depth_preview: bool
    has_rgb_depth_overlay: bool
    has_color_to_depth_overlay: bool
    calibration_status: str
    device_serial: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> BagManifest:
        """从字典创建实例"""
        rgb_size = data.get("rgb_size", [])
        depth_size = data.get("aligned_depth_size") or data.get("depth_size", [])

        match_delta = MatchDeltaStats.from_dict(
            data.get("match_delta_us", {})
        )

        batch_info = None
        if "batch_info" in data:
            batch_info = BatchInfo.from_dict(data["batch_info"])

        calibration = data.get("calibration", {})
        outputs = data.get("outputs", {})

        return cls(
            schema=data.get("schema", ""),
            status=data.get("status", ""),
            input_bag=data.get("input_bag", ""),
            output_dir=data.get("output_dir", ""),
            duration_ms=int(data.get("duration_ms", 0)),
            elapsed_seconds=float(data.get("elapsed_seconds", 0.0)),
            matched_frames=int(data.get("matched_frames", 0)),
            rejected_framesets=int(data.get("rejected_framesets", 0)),
            rgb_size=(int(rgb_size[0]) if rgb_size else 0, int(rgb_size[1]) if len(rgb_size) > 1 else 0),
            depth_size=(int(depth_size[0]) if depth_size else 0, int(depth_size[1]) if len(depth_size) > 1 else 0),
            depth_chunks=data.get("depth_chunks", []),
            depth_scale_mm_min=float(data.get("depth_scale_mm_min", 0.0)),
            depth_scale_mm_max=float(data.get("depth_scale_mm_max", 0.0)),
            match_delta_stats=match_delta,
            batch_info=batch_info,
            has_rgb_images=outputs.get("rgb_directory") is not None,
            has_aligned_depth=outputs.get("aligned_depth_directory") is not None,
            has_rgb_video=outputs.get("rgb_video") is not None,
            has_depth_preview=outputs.get("depth_preview") is not None,
            has_rgb_depth_overlay=outputs.get("rgb_depth_overlay") is not None,
            has_color_to_depth_overlay=outputs.get("color_to_depth_overlay") is not None,
            calibration_status=calibration.get("status", "unknown"),
            device_serial=calibration.get("device_serial", ""),
        )

    @classmethod
    def from_file(cls, path: Path) -> BagManifest | None:
        """从 manifest.json 文件加载"""
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return cls.from_dict(data)
        except (FileNotFoundError, json.JSONDecodeError) as e:
            return None

    def get_frame_rate(self) -> float:
        """计算平均帧率"""
        if self.duration_ms > 0 and self.matched_frames > 0:
            return self.matched_frames / (self.duration_ms / 1000.0)
        return 0.0

    def get_success_rate(self) -> float:
        """计算成功率"""
        total = self.matched_frames + self.rejected_framesets
        if total > 0:
            return self.matched_frames / total * 100
        return 0.0


def load_manifest(bag_dir: Path) -> BagManifest | None:
    """加载 bag 目录中的 manifest.json

    Args:
        bag_dir: bag 输出目录

    Returns:
        BagManifest 实例，如果加载失败返回 None
    """
    manifest_path = bag_dir / "manifest.json"
    return BagManifest.from_file(manifest_path)
