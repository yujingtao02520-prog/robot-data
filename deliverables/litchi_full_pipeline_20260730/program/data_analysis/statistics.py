"""统计计算模块

提供批次统计和摘要计算功能。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass
class BatchSummary:
    """批次统计摘要"""
    batch_id: str
    total_bags: int
    total_frames: int
    total_duration_ms: int
    success_rate: float
    avg_delta_us: float
    p95_delta_us: float
    p99_delta_us: float
    fps_range: tuple[float, float]
    avg_fps: float
    succeeded: int = 0
    failed: int = 0


class StatisticsCalculator:
    """统计计算工具类"""

    @staticmethod
    def calculate_batch_summary(manifests: list[dict[str, Any]]) -> BatchSummary:
        """计算批次汇总统计

        Args:
            manifests: manifest 列表

        Returns:
            BatchSummary 实例
        """
        if not manifests:
            return BatchSummary(
                batch_id="",
                total_bags=0,
                total_frames=0,
                total_duration_ms=0,
                success_rate=0.0,
                avg_delta_us=0.0,
                p95_delta_us=0.0,
                p99_delta_us=0.0,
                fps_range=(0.0, 0.0),
                avg_fps=0.0,
            )

        # 获取批次 ID
        batch_id = ""
        for manifest in manifests:
            batch_info = manifest.get("batch_info", {})
            if batch_info:
                batch_id = batch_info.get("batch_id", "")
                if batch_id:
                    break

        # 统计基本数据
        total_bags = len(manifests)
        total_frames = sum(m.get("matched_frames", 0) for m in manifests)
        total_duration_ms = sum(m.get("duration_ms", 0) for m in manifests)
        succeeded = sum(1 for m in manifests if m.get("status") == "succeeded")
        failed = total_bags - succeeded

        # 计算平均帧率
        fps_list = []
        for m in manifests:
            duration = m.get("duration_ms", 0)
            frames = m.get("matched_frames", 0)
            if duration > 0:
                fps = frames / (duration / 1000.0)
                fps_list.append(fps)

        avg_fps = sum(fps_list) / len(fps_list) if fps_list else 0.0
        fps_range = (min(fps_list) if fps_list else 0.0, max(fps_list) if fps_list else 0.0)

        # 计算 delta 统计
        delta_stats_list = [m.get("match_delta_us", {}) for m in manifests]
        avg_median = sum(d.get("median", 0) for d in delta_stats_list) / len(delta_stats_list)
        avg_p95 = sum(d.get("p95", 0) for d in delta_stats_list) / len(delta_stats_list)
        avg_p99 = sum(d.get("p99", 0) for d in delta_stats_list) / len(delta_stats_list)

        success_rate = (succeeded / total_bags * 100) if total_bags > 0 else 0.0

        return BatchSummary(
            batch_id=batch_id,
            total_bags=total_bags,
            total_frames=total_frames,
            total_duration_ms=total_duration_ms,
            success_rate=success_rate,
            avg_delta_us=avg_median,
            p95_delta_us=avg_p95,
            p99_delta_us=avg_p99,
            fps_range=fps_range,
            avg_fps=avg_fps,
            succeeded=succeeded,
            failed=failed,
        )

    @staticmethod
    def format_duration(ms: int) -> str:
        """格式化时长为可读字符串"""
        seconds = ms / 1000.0
        if seconds < 60:
            return f"{seconds:.1f}秒"
        minutes = seconds / 60
        if minutes < 60:
            return f"{minutes:.1f}分钟"
        hours = minutes / 60
        return f"{hours:.1f}小时"

    @staticmethod
    def format_frames(count: int) -> str:
        """格式化帧数为可读字符串"""
        if count >= 10000:
            return f"{count / 10000:.1f}万"
        if count >= 1000:
            return f"{count / 1000:.1f}千"
        return str(count)
