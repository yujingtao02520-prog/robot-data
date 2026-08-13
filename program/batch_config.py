"""批次配置管理模块

提供批次元数据管理、配置加载保存、批次索引等功能。
"""
from __future__ import annotations

import json
import threading
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any


# GUI 中可直接选择的已录制场景。顺序与现场数据登记表保持一致。
STORE_WORKSTATION_PRESETS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("湖嗦", ("配菜工位", "出餐工位")),
    ("船歌饺子", ("包饺子工位",)),
    ("还湘", ("配菜工位",)),
    ("霸王茶姬", ("切水果",)),
    ("茶百道", ("切水果煮茶",)),
    ("北京合生汇拧季柠檬茶店", ("切水果",)),
)

UNSPECIFIED_WORKSTATION_NAME = "未指定工位"


@dataclass
class BatchMetadata:
    """批次元数据

    包含业务相关的元数据字段，用于标识和描述数据批次。
    """
    store_name: str = ""
    location_code: str = ""
    operator: str = ""
    operator_id: str = ""
    collection_date: str = ""  # YYYY-MM-DD 格式
    device_group_id: str = ""
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        """转换为字典"""
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> BatchMetadata:
        """从字典创建实例"""
        return cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__})

    def validate(self) -> list[str]:
        """验证元数据，返回错误列表"""
        errors = []
        if not self.store_name:
            errors.append("商铺名称不能为空")
        if not self.collection_date:
            errors.append("采集日期不能为空")
        else:
            try:
                datetime.strptime(self.collection_date, "%Y-%m-%d")
            except ValueError:
                errors.append("采集日期格式错误，应为 YYYY-MM-DD")
        return errors


@dataclass
class NamingRule:
    """命名规则配置

    支持两种类型：
    - template: 使用预定义模板
    - custom_regex: 使用自定义正则表达式
    """
    type: str = "template"  # "template" 或 "custom_regex"
    template_id: str | None = None
    custom_pattern: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """转换为字典"""
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> NamingRule:
        """从字典创建实例"""
        return cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__})


@dataclass
class ExtractionOptions:
    """固定 D2C 输出和并行处理参数。"""
    write_rgb_images: bool = True
    write_rgb_video: bool = True
    write_imu: bool = True
    depth_chunk_frames: int = 30
    npz_compression_level: int = 1
    npz_workers: int = 2
    npz_max_pending_chunks: int = 4
    playback_rate: float = 1.0
    bag_workers: int = 1
    video_width: int = 1920
    video_height: int = 1080
    video_encoder: str = "h264_nvenc"
    video_preset: str = "p1"
    video_pixel_format: str = "yuv420p"
    video_crf: int = 17
    default_fps: float = 30.0
    max_match_delta_ms: float = 50.0
    max_frames: int | None = None

    def to_dict(self) -> dict[str, Any]:
        """转换为字典"""
        return {k: v for k, v in asdict(self).items() if v is not None}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ExtractionOptions:
        """从字典创建实例"""
        # 过滤掉不存在的字段
        valid_fields = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        return cls(**valid_fields)


@dataclass
class BatchConfig:
    """批次配置

    管理一批数据处理的完整配置，包括元数据、命名规则、提取选项等。
    """
    schema: str = "robot_data.batch_config.v1"
    batch_id: str = ""
    metadata: BatchMetadata = field(default_factory=BatchMetadata)
    naming_rule: NamingRule = field(default_factory=NamingRule)
    extraction_options: ExtractionOptions = field(default_factory=ExtractionOptions)
    source_patterns: dict[str, str] = field(default_factory=dict)
    created_at: str = ""
    version: str = "1.0.0"

    def __post_init__(self) -> None:
        """初始化后处理"""
        if not self.created_at:
            self.created_at = datetime.now().isoformat()
        if not self.batch_id:
            # 工位参与批次 ID；可选为空，空值以明确占位符归档。
            if self.metadata.store_name and self.metadata.collection_date:
                station = (
                    self.metadata.location_code.strip()
                    or UNSPECIFIED_WORKSTATION_NAME
                )
                self.batch_id = (
                    f"{self.metadata.store_name}_{station}_"
                    f"{self.metadata.collection_date}"
                )
            else:
                self.batch_id = f"batch_{datetime.now().strftime('%Y%m%d_%H%M%S')}"

    def to_dict(self) -> dict[str, Any]:
        """转换为字典"""
        return {
            "schema": self.schema,
            "batch_id": self.batch_id,
            "metadata": self.metadata.to_dict(),
            "naming_rule": self.naming_rule.to_dict(),
            "extraction_options": self.extraction_options.to_dict(),
            "source_patterns": self.source_patterns,
            "created_at": self.created_at,
            "version": self.version,
        }

    def to_json(self, indent: int = 2) -> str:
        """转换为 JSON 字符串"""
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=indent)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> BatchConfig:
        """从字典创建实例"""
        metadata = BatchMetadata.from_dict(data.get("metadata", {}))
        naming_rule = NamingRule.from_dict(data.get("naming_rule", {}))
        extraction_options = ExtractionOptions.from_dict(data.get("extraction_options", {}))

        return cls(
            schema=data.get("schema", "robot_data.batch_config.v1"),
            batch_id=data.get("batch_id", ""),
            metadata=metadata,
            naming_rule=naming_rule,
            extraction_options=extraction_options,
            source_patterns=data.get("source_patterns", {}),
            created_at=data.get("created_at", ""),
            version=data.get("version", "1.0.0"),
        )

    @classmethod
    def from_json(cls, json_str: str) -> BatchConfig:
        """从 JSON 字符串创建实例"""
        data = json.loads(json_str)
        return cls.from_dict(data)

    @classmethod
    def from_file(cls, path: Path) -> BatchConfig:
        """从文件加载配置"""
        text = path.read_text(encoding="utf-8")
        return cls.from_json(text)

    def save(self, path: Path) -> None:
        """保存配置到文件"""
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.to_json(), encoding="utf-8")

    def validate(self) -> list[str]:
        """验证配置，返回错误列表"""
        errors = []
        if not self.batch_id:
            errors.append("批次 ID 不能为空")
        errors.extend(self.metadata.validate())
        if self.naming_rule.type == "template" and not self.naming_rule.template_id:
            errors.append("模板类型命名规则必须指定 template_id")
        if self.naming_rule.type == "custom_regex" and not self.naming_rule.custom_pattern:
            errors.append("自定义正则类型命名规则必须指定 custom_pattern")
        return errors


@dataclass
class BatchIndexItem:
    """批次索引项

    记录单个 bag 文件的解析结果。
    """
    input_bag: str
    output_dir: str
    camera_number: int | None = None
    segment_index: int | None = None
    device_serial: str = ""
    status: str = "pending"  # pending, succeeded, failed
    matched_frames: int = 0
    manifest_path: str = ""
    error_message: str = ""

    def to_dict(self) -> dict[str, Any]:
        """转换为字典"""
        return asdict(self)


@dataclass
class BatchIndexStatistics:
    """批次统计信息"""
    total_bags: int = 0
    successful: int = 0
    failed: int = 0
    total_frames: int = 0
    total_duration_ms: int = 0

    def to_dict(self) -> dict[str, Any]:
        """转换为字典"""
        return asdict(self)


@dataclass
class BatchIndex:
    """批次索引

    记录整个批次的处理状态和统计信息。
    """
    schema: str = "robot_data.batch_index.v1"
    batch_id: str = ""
    batch_config_path: str = ""
    created_at: str = ""
    completed_at: str = ""
    status: str = "pending"  # pending, running, completed, failed
    metadata: dict[str, Any] = field(default_factory=dict)
    statistics: BatchIndexStatistics = field(default_factory=BatchIndexStatistics)
    items: list[BatchIndexItem] = field(default_factory=list)

    def __post_init__(self) -> None:
        """初始化后处理"""
        if not self.created_at:
            self.created_at = datetime.now().isoformat()

    def to_dict(self) -> dict[str, Any]:
        """转换为字典"""
        return {
            "schema": self.schema,
            "batch_id": self.batch_id,
            "batch_config_path": self.batch_config_path,
            "created_at": self.created_at,
            "completed_at": self.completed_at,
            "status": self.status,
            "metadata": self.metadata,
            "statistics": self.statistics.to_dict(),
            "items": [item.to_dict() for item in self.items],
        }

    def to_json(self, indent: int = 2) -> str:
        """转换为 JSON 字符串"""
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=indent)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> BatchIndex:
        """从字典创建实例"""
        stats_data = data.get("statistics", {})
        statistics = BatchIndexStatistics(**{
            k: v for k, v in stats_data.items() if k in BatchIndexStatistics.__dataclass_fields__
        })

        items = [
            BatchIndexItem(**{k: v for k, v in item_data.items() if k in BatchIndexItem.__dataclass_fields__})
            for item_data in data.get("items", [])
        ]

        return cls(
            schema=data.get("schema", "robot_data.batch_index.v1"),
            batch_id=data.get("batch_id", ""),
            batch_config_path=data.get("batch_config_path", ""),
            created_at=data.get("created_at", ""),
            completed_at=data.get("completed_at", ""),
            status=data.get("status", "pending"),
            metadata=data.get("metadata", {}),
            statistics=statistics,
            items=items,
        )

    @classmethod
    def from_json(cls, json_str: str) -> BatchIndex:
        """从 JSON 字符串创建实例"""
        data = json.loads(json_str)
        return cls.from_dict(data)

    @classmethod
    def from_file(cls, path: Path) -> BatchIndex:
        """从文件加载索引"""
        text = path.read_text(encoding="utf-8")
        return cls.from_json(text)

    def save(self, path: Path) -> None:
        """保存索引到文件"""
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.to_json(), encoding="utf-8")

    def add_item(self, item: BatchIndexItem) -> None:
        """添加索引项"""
        self.items.append(item)
        self.statistics.total_bags = len(self.items)

    def update_item(self, input_bag: str, **updates: Any) -> None:
        """更新索引项"""
        for item in self.items:
            if item.input_bag == input_bag:
                for key, value in updates.items():
                    if hasattr(item, key):
                        setattr(item, key, value)
                break

    def update_statistics(self) -> None:
        """更新统计信息"""
        self.statistics.successful = sum(1 for item in self.items if item.status == "succeeded")
        self.statistics.failed = sum(1 for item in self.items if item.status == "failed")
        self.statistics.total_frames = sum(item.matched_frames for item in self.items if item.status == "succeeded")

    def mark_started(self) -> None:
        """标记批次为运行中"""
        self.status = "running"

    def mark_completed(self) -> None:
        """标记批次为完成"""
        self.status = "completed"
        self.completed_at = datetime.now().isoformat()
        self.update_statistics()

    def mark_failed(self, error: str) -> None:
        """标记批次为失败"""
        self.status = "failed"
        self.completed_at = datetime.now().isoformat()


def load_batch_config(path: Path) -> BatchConfig:
    """加载批次配置文件

    Args:
        path: 配置文件路径

    Returns:
        BatchConfig 实例
    """
    return BatchConfig.from_file(path)


def save_batch_config(config: BatchConfig, path: Path) -> None:
    """保存批次配置文件

    Args:
        config: 批次配置实例
        path: 保存路径
    """
    config.save(path)


def validate_batch_config(config: BatchConfig) -> list[str]:
    """验证批次配置

    Args:
        config: 批次配置实例

    Returns:
        错误列表，空列表表示验证通过
    """
    return config.validate()
