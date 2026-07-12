"""命名规则引擎模块

提供命名模板管理和文件名解析/生成功能。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from program.batch_config import BatchMetadata, NamingRule


@dataclass
class ParsedBagName:
    """解析后的 Bag 文件名信息

    从文件名中提取的结构化信息。
    """
    camera_number: int | None = None
    segment_index: int | None = None
    task_id: str = ""
    episode_index: int | None = None
    store_name: str = ""
    location_code: str = ""
    raw_name: str = ""
    matched: bool = True
    error_message: str = ""

    def to_dict(self) -> dict[str, Any]:
        """转换为字典，过滤 None 值"""
        return {k: v for k, v in {
            "camera_number": self.camera_number,
            "segment_index": self.segment_index,
            "task_id": self.task_id if self.task_id else None,
            "episode_index": self.episode_index,
            "store_name": self.store_name if self.store_name else None,
            "location_code": self.location_code if self.location_code else None,
            "raw_name": self.raw_name,
            "matched": self.matched,
            "error_message": self.error_message if self.error_message else None,
        }.items() if v is not None}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ParsedBagName:
        """从字典创建实例"""
        return cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__})


@dataclass
class FieldExtractor:
    """字段提取器配置

    定义如何从文件名中提取特定字段。
    """
    type: str = "int"  # int, string
    position: int = 0
    pattern: str = ""
    default: Any = None

    def extract(self, match: re.Match[str], group_name: str | None = None) -> Any:
        """从正则匹配结果中提取值"""
        if group_name and match.groupdict():
            value = match.group(group_name)
        else:
            # 按位置提取
            groups = match.groups()
            if self.position < len(groups):
                value = groups[self.position]
            else:
                return self.default

        if value is None:
            return self.default

        if self.type == "int":
            try:
                return int(value)
            except (ValueError, TypeError):
                return self.default if self.default is not None else 0
        return value


@dataclass
class NamingTemplate:
    """命名模板

    定义一种文件命名格式及其解析规则。
    """
    id: str
    name: str
    description: str
    directory_pattern: str = ""
    bag_pattern: str = ""
    extract_fields: dict[str, dict[str, Any]] = field(default_factory=dict)
    example: str = ""

    def __post_init__(self) -> None:
        """初始化后处理"""
        if not self.bag_pattern:
            self.bag_pattern = self._default_bag_pattern()

    def _default_bag_pattern(self) -> str:
        """根据 ID 生成默认 bag 模式"""
        if self.id == "camera_sequence":
            return r"camera_(?P<camera_number>\d+)_rgb_depth_(?P<segment_index>\d+)\.bag"
        return ""

    def compile_pattern(self) -> re.Pattern[str]:
        """编译 bag_pattern 为正则表达式"""
        try:
            return re.compile(self.bag_pattern)
        except re.error as e:
            raise ValueError(f"无效的正则表达式 '{self.bag_pattern}': {e}")

    def parse_bag_name(self, bag_path: Path) -> ParsedBagName:
        """解析 Bag 文件名

        Args:
            bag_path: Bag 文件路径

        Returns:
            ParsedBagName 实例
        """
        pattern = self.compile_pattern()
        name = bag_path.stem  # 不含扩展名的文件名

        match = pattern.search(name)
        if not match:
            return ParsedBagName(
                raw_name=name,
                matched=False,
                error_message=f"文件名 '{name}' 不匹配模板 '{self.id}'"
            )

        result = ParsedBagName(raw_name=name, matched=True)

        # 从提取规则中提取字段
        for field_name, extractor_config in self.extract_fields.items():
            extractor = FieldExtractor(**extractor_config)

            # 优先使用命名组
            group_name = None
            if match.groupdict() and field_name in match.groupdict():
                group_name = field_name

            value = extractor.extract(match, group_name)
            if hasattr(result, field_name):
                setattr(result, field_name, value)

        # 尝试从正则组中自动提取
        if match.groupdict():
            for group_name, group_value in match.groupdict().items():
                if group_value and hasattr(result, group_name):
                    # 尝试转换为整数
                    try:
                        setattr(result, group_name, int(group_value))
                    except (ValueError, TypeError):
                        setattr(result, group_name, group_value)

        return result

    def generate_output_name(
        self,
        parsed: ParsedBagName,
        metadata: BatchMetadata | None = None,
        suffix_format: str = ""
    ) -> str:
        """生成输出目录名

        Args:
            parsed: 解析后的文件名信息
            metadata: 批次元数据
            suffix_format: 后缀格式模板

        Returns:
            输出目录名
        """
        if metadata and metadata.store_name:
            prefix = metadata.store_name
        else:
            prefix = "batch"

        if suffix_format:
            # 使用格式化字符串
            try:
                suffix = suffix_format.format(
                    camera_number=parsed.camera_number or 0,
                    segment_index=parsed.segment_index or 0,
                    task_id=parsed.task_id or "",
                    episode_index=parsed.episode_index or 0,
                )
            except (KeyError, ValueError):
                suffix = f"{parsed.raw_name}"
        else:
            suffix = parsed.raw_name

        return f"{prefix}_{suffix}"

    def to_dict(self) -> dict[str, Any]:
        """转换为字典"""
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "directory_pattern": self.directory_pattern,
            "bag_pattern": self.bag_pattern,
            "extract_fields": self.extract_fields,
            "example": self.example,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> NamingTemplate:
        """从字典创建实例"""
        return cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__})


@dataclass
class NamingEngine:
    """命名规则引擎

    管理命名模板并提供文件名解析/生成功能。
    """
    templates: dict[str, NamingTemplate] = field(default_factory=dict)

    def __post_init__(self) -> None:
        """初始化后处理"""
        if not self.templates:
            self._load_builtin_templates()

    def _load_builtin_templates(self) -> None:
        """加载内置模板"""
        builtin_templates = [
            NamingTemplate(
                id="camera_sequence",
                name="相机连续采集",
                description="camera_N_rgb_depth_XXX 序列格式",
                directory_pattern="camera_glove_recording_{date}_{time}",
                bag_pattern=r"camera_(?P<camera_number>\d+)_rgb_depth_(?P<segment_index>\d+)",
                extract_fields={
                    "camera_number": {"type": "int", "position": 0},
                    "segment_index": {"type": "int", "position": 1},
                },
                example="camera_1_rgb_depth_001.bag"
            ),
            NamingTemplate(
                id="robot_episode",
                name="机器人任务片段",
                description="robot_task_N_ep_YYYYMMDD 格式",
                directory_pattern="robot_{task_name}_{date}",
                bag_pattern=r"robot_(?P<task_id>[^_]+)_ep_(?P<episode_index>\d+)",
                extract_fields={
                    "task_id": {"type": "string", "position": 0},
                    "episode_index": {"type": "int", "position": 1},
                },
                example="robot_pickup_ep_0001.bag"
            ),
        ]
        for template in builtin_templates:
            self.register_template(template)

    def register_template(self, template: NamingTemplate) -> None:
        """注册命名模板"""
        self.templates[template.id] = template

    def get_template(self, template_id: str) -> NamingTemplate | None:
        """获取命名模板"""
        return self.templates.get(template_id)

    def list_templates(self) -> list[NamingTemplate]:
        """列出所有模板"""
        return list(self.templates.values())

    def load_templates_from_file(self, path: Path) -> None:
        """从 JSON 文件加载模板

        Args:
            path: 模板文件路径
        """
        data = json.loads(path.read_text(encoding="utf-8"))
        for template_data in data.get("templates", []):
            template = NamingTemplate.from_dict(template_data)
            self.register_template(template)

    def save_templates_to_file(self, path: Path) -> None:
        """保存模板到 JSON 文件

        Args:
            path: 保存路径
        """
        data = {
            "schema": "robot_data.naming_templates.v1",
            "templates": [template.to_dict() for template in self.templates.values()],
        }
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    def parse_bag_name(
        self,
        bag_path: Path,
        rule: NamingRule,
    ) -> ParsedBagName:
        """根据命名规则解析 Bag 文件名

        Args:
            bag_path: Bag 文件路径
            rule: 命名规则

        Returns:
            ParsedBagName 实例
        """
        if rule.type == "template":
            template_id = rule.template_id or "camera_sequence"
            template = self.get_template(template_id)
            if not template:
                return ParsedBagName(
                    raw_name=bag_path.stem,
                    matched=False,
                    error_message=f"未找到模板 '{template_id}'"
                )
            return template.parse_bag_name(bag_path)

        elif rule.type == "custom_regex":
            if not rule.custom_pattern:
                return ParsedBagName(
                    raw_name=bag_path.stem,
                    matched=False,
                    error_message="自定义正则模式为空"
                )
            try:
                pattern = re.compile(rule.custom_pattern)
                name = bag_path.stem
                match = pattern.search(name)
                if not match:
                    return ParsedBagName(
                        raw_name=name,
                        matched=False,
                        error_message=f"文件名 '{name}' 不匹配自定义正则"
                    )

                result = ParsedBagName(raw_name=name, matched=True)

                # 从命名组中提取
                if match.groupdict():
                    for group_name, group_value in match.groupdict().items():
                        if group_value:
                            try:
                                setattr(result, group_name, int(group_value))
                            except (ValueError, TypeError):
                                setattr(result, group_name, group_value)

                return result

            except re.error as e:
                return ParsedBagName(
                    raw_name=bag_path.stem,
                    matched=False,
                    error_message=f"无效的正则表达式: {e}"
                )

        return ParsedBagName(
            raw_name=bag_path.stem,
            matched=False,
            error_message=f"未知的命名规则类型: {rule.type}"
        )

    def generate_output_name(
        self,
        bag_path: Path,
        rule: NamingRule,
        metadata: BatchMetadata | None = None,
        suffix_format: str = "",
    ) -> str:
        """生成输出目录名

        Args:
            bag_path: Bag 文件路径
            rule: 命名规则
            metadata: 批次元数据
            suffix_format: 后缀格式模板

        Returns:
            输出目录名
        """
        parsed = self.parse_bag_name(bag_path, rule)

        if rule.type == "template":
            template_id = rule.template_id or "camera_sequence"
            template = self.get_template(template_id)
            if template:
                return template.generate_output_name(parsed, metadata, suffix_format)

        # 默认生成方式
        if metadata and metadata.store_name:
            prefix = metadata.store_name
        else:
            prefix = "batch"

        if parsed.matched:
            if parsed.camera_number is not None and parsed.segment_index is not None:
                suffix = f"{parsed.camera_number:02d}_{parsed.segment_index:03d}"
            else:
                suffix = parsed.raw_name
        else:
            suffix = bag_path.stem

        return f"{prefix}_{suffix}"


def create_naming_engine() -> NamingEngine:
    """创建命名引擎实例

    Returns:
        NamingEngine 实例
    """
    return NamingEngine()


def parse_bag_name(bag_path: Path, rule: NamingRule) -> ParsedBagName:
    """解析 Bag 文件名

    Args:
        bag_path: Bag 文件路径
        rule: 命名规则

    Returns:
        ParsedBagName 实例
    """
    engine = create_naming_engine()
    return engine.parse_bag_name(bag_path, rule)


def generate_output_name(
    bag_path: Path,
    rule: NamingRule,
    metadata: BatchMetadata | None = None,
    suffix_format: str = "",
) -> str:
    """生成输出目录名

    Args:
        bag_path: Bag 文件路径
        rule: 命名规则
        metadata: 批次元数据
        suffix_format: 后缀格式模板

    Returns:
        输出目录名
    """
    engine = create_naming_engine()
    return engine.generate_output_name(bag_path, rule, metadata, suffix_format)
