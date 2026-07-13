"""数据分析模块

提供数据加载、解析和统计功能，用于检索和分析已解析的 RGB-D 数据。
"""
from __future__ import annotations

from program.data_analysis.data_loader import DataLoader
from program.data_analysis.manifest_parser import BagManifest, MatchDeltaStats
from program.data_analysis.statistics import BatchSummary, StatisticsCalculator

__all__ = [
    "DataLoader",
    "BagManifest",
    "MatchDeltaStats",
    "BatchSummary",
    "StatisticsCalculator",
]
