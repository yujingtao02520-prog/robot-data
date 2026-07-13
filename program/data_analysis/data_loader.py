"""数据加载器模块

提供三级缓存的数据加载功能：manifest 缓存、CSV 元数据缓存、CSV 数据懒加载。
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from program.data_analysis.manifest_parser import BagManifest
from program.data_analysis.statistics import BatchSummary, StatisticsCalculator


@dataclass
class BagItem:
    """Bag 项目"""
    input_bag: str
    output_dir: Path
    status: str
    matched_frames: int
    rejected_framesets: int
    duration_ms: int
    manifest: BagManifest | None = None
    csv_row_count: int = 0
    has_csv: bool = False
    has_rgb_video: bool = False
    has_depth_preview: bool = False

    @classmethod
    def from_manifest(cls, manifest: BagManifest) -> BagItem:
        """从 BagManifest 创建"""
        return cls(
            input_bag=manifest.input_bag,
            output_dir=Path(manifest.output_dir),
            status=manifest.status,
            matched_frames=manifest.matched_frames,
            rejected_framesets=manifest.rejected_framesets,
            duration_ms=manifest.duration_ms,
            manifest=manifest,
            has_csv=True,  # 假设存在，后续检查
            has_rgb_video=manifest.has_rgb_video,
            has_depth_preview=manifest.has_depth_preview,
        )


@dataclass
class BatchItem:
    """批次项目"""
    batch_id: str
    store_name: str = ""
    location_code: str = ""
    operator: str = ""
    collection_date: str = ""
    device_group_id: str = ""
    bags: list[BagItem] = field(default_factory=list)
    total_frames: int = 0
    total_duration_ms: int = 0
    status: str = "completed"  # completed, partial, failed

    def add_bag(self, bag: BagItem) -> None:
        """添加 bag"""
        self.bags.append(bag)
        self.total_frames += bag.matched_frames
        self.total_duration_ms += bag.duration_ms

    def get_summary(self) -> BatchSummary:
        """获取批次统计摘要"""
        manifests = []
        for bag in self.bags:
            if bag.manifest:
                manifests.append({
                    "status": bag.manifest.status,
                    "matched_frames": bag.manifest.matched_frames,
                    "duration_ms": bag.manifest.duration_ms,
                    "match_delta_us": bag.manifest.match_delta_stats.__dict__,
                    "batch_info": {"batch_id": self.batch_id},
                })

        summary = StatisticsCalculator.calculate_batch_summary(manifests)
        summary.batch_id = self.batch_id
        return summary


class DataLoader:
    """数据加载器

    提供三级缓存策略：
    1. manifest 缓存：内存缓存所有 manifest.json
    2. CSV 元数据缓存：缓存 CSV 的基本统计信息
    3. CSV 数据懒加载：仅在需要时加载完整数据
    """

    def __init__(self, output_dir: Path):
        self.output_dir = output_dir.expanduser().resolve()
        # 一级缓存：manifest 数据
        self._manifest_cache: dict[Path, BagManifest] = {}
        # 二级缓存：CSV 元数据（行数、列名等）
        self._csv_metadata_cache: dict[Path, dict[str, Any]] = {}
        # 三级缓存：完整 CSV 数据（LRU，最多缓存 10 个）
        self._csv_data_cache: dict[Path, Any] = {}
        self._csv_cache_max_size = 10

    def scan_batches(self) -> list[BatchItem]:
        """扫描所有批次

        Returns:
            批次列表，按 batch_id 分组
        """
        if not self.output_dir.exists():
            return []

        # 按批次分组
        batches_dict: dict[str, BatchItem] = {}

        # 支持选择包含多个 Bag 的输出根目录，也支持直接选择单个 Bag 输出目录。
        if (self.output_dir / "manifest.json").is_file():
            bag_dirs = [self.output_dir]
        else:
            bag_dirs = [path for path in self.output_dir.iterdir() if path.is_dir()]

        for bag_dir in bag_dirs:
            if not bag_dir.is_dir():
                continue

            manifest = self.load_manifest(bag_dir)
            if not manifest:
                continue

            # 获取批次信息
            batch_id = "未分类"
            store_name = ""
            location_code = ""
            operator = ""
            collection_date = ""
            device_group_id = ""

            if manifest.batch_info:
                batch_id = manifest.batch_info.batch_id or batch_id
                store_name = manifest.batch_info.store_name
                location_code = manifest.batch_info.location_code
                operator = manifest.batch_info.operator
                collection_date = manifest.batch_info.collection_date
                device_group_id = manifest.batch_info.device_group_id

            # 创建或获取批次项目
            if batch_id not in batches_dict:
                batches_dict[batch_id] = BatchItem(
                    batch_id=batch_id,
                    store_name=store_name,
                    location_code=location_code,
                    operator=operator,
                    collection_date=collection_date,
                    device_group_id=device_group_id,
                )

            # 检查 CSV 文件是否存在
            csv_path = bag_dir / "rgb_depth_matches.csv"
            has_csv = csv_path.exists()
            row_count = 0
            if has_csv:
                row_count = self._get_csv_row_count(csv_path)

            bag_item = BagItem(
                input_bag=manifest.input_bag,
                output_dir=bag_dir,
                status=manifest.status,
                matched_frames=manifest.matched_frames,
                rejected_framesets=manifest.rejected_framesets,
                duration_ms=manifest.duration_ms,
                manifest=manifest,
                csv_row_count=row_count,
                has_csv=has_csv,
                has_rgb_video=manifest.has_rgb_video,
                has_depth_preview=manifest.has_depth_preview,
            )

            batches_dict[batch_id].add_bag(bag_item)

        # 转换为列表并排序
        batches = list(batches_dict.values())
        batches.sort(key=lambda b: b.batch_id)

        return batches

    def load_manifest(self, bag_dir: Path) -> BagManifest | None:
        """加载 manifest.json

        Args:
            bag_dir: bag 输出目录

        Returns:
            BagManifest 实例，如果加载失败返回 None
        """
        if bag_dir in self._manifest_cache:
            return self._manifest_cache[bag_dir]

        manifest_path = bag_dir / "manifest.json"
        if not manifest_path.exists():
            return None

        try:
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest = BagManifest.from_dict(data)
            self._manifest_cache[bag_dir] = manifest
            return manifest
        except (json.JSONDecodeError, OSError):
            return None

    def get_manifest(self, bag_dir: Path) -> BagManifest | None:
        """获取 manifest（从缓存）"""
        return self._manifest_cache.get(bag_dir)

    def _get_csv_row_count(self, csv_path: Path) -> int:
        """获取 CSV 文件行数（不加载完整数据）"""
        if csv_path in self._csv_metadata_cache:
            return self._csv_metadata_cache[csv_path].get("row_count", 0)

        try:
            with open(csv_path, "r", encoding="utf-8") as f:
                # 跳过标题行，计算数据行数
                count = sum(1 for _ in f) - 1
                if count < 0:
                    count = 0
                self._csv_metadata_cache[csv_path] = {"row_count": count}
                return count
        except OSError:
            return 0

    def get_csv_metadata(self, bag_dir: Path) -> dict[str, Any] | None:
        """获取 CSV 元数据

        Args:
            bag_dir: bag 输出目录

        Returns:
            元数据字典，包含 row_count, columns 等
        """
        csv_path = bag_dir / "rgb_depth_matches.csv"
        if not csv_path.exists():
            return None

        if csv_path in self._csv_metadata_cache and "columns" in self._csv_metadata_cache[csv_path]:
            return self._csv_metadata_cache[csv_path]

        try:
            import pandas as pd
            # 只读取前几行获取列信息
            df_sample = pd.read_csv(csv_path, nrows=1)
            columns = list(df_sample.columns)

            metadata = {
                "path": str(csv_path),
                "row_count": self._get_csv_row_count(csv_path),
                "columns": columns,
                "column_count": len(columns),
            }
            self._csv_metadata_cache[csv_path] = metadata
            return metadata
        except Exception:
            return {
                "path": str(csv_path),
                "row_count": self._get_csv_row_count(csv_path),
                "columns": [],
                "column_count": 0,
            }

    def load_csv_data(self, bag_dir: Path, force: bool = False) -> Any | None:
        """加载 CSV 数据

        Args:
            bag_dir: bag 输出目录
            force: 是否强制重新加载

        Returns:
            pandas DataFrame，如果加载失败返回 None
        """
        csv_path = bag_dir / "rgb_depth_matches.csv"
        if not csv_path.exists():
            return None

        # 从缓存获取
        if not force and csv_path in self._csv_data_cache:
            return self._csv_data_cache[csv_path]

        try:
            import pandas as pd
            df = pd.read_csv(csv_path)

            # LRU 缓存控制
            if len(self._csv_data_cache) >= self._csv_cache_max_size:
                # 移除最旧的缓存
                oldest = next(iter(self._csv_data_cache))
                del self._csv_data_cache[oldest]

            self._csv_data_cache[csv_path] = df
            return df
        except Exception:
            return None

    def clear_cache(self) -> None:
        """清除所有缓存"""
        self._manifest_cache.clear()
        self._csv_metadata_cache.clear()
        self._csv_data_cache.clear()
