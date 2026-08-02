#!/usr/bin/env python3
"""独立的 Orbbec .bag IMU 导出。

把 bag 中的 ACCEL / GYRO 流导成单个合并 ``imu.csv``，每行带各自的设备时间戳。
完全独立于 RGB-D 提取流程，只 enable IMU 流并用 ``ANY_SITUATION`` 聚合，
保证按 Bag 的原始采样率拿到完整 IMU 样本（不会被 30Hz 视频流拖慢）。
"""
from __future__ import annotations

import csv
import threading
import time
from pathlib import Path
from typing import Any, Callable

from tools.orbbec_loader.runtime import add_local_sdk_to_path


WAIT_TIMEOUT_MS = 100
EMPTY_POLL_LIMIT = 100
PROGRESS_INTERVAL_ROWS = 200

CSV_FIELDNAMES = [
    "timestamp_us",
    "system_timestamp_us",
    "type",
    "x",
    "y",
    "z",
    "temperature",
    "frame_index",
]


def _load_runtime() -> tuple[Any, dict[str, Any]]:
    """加载本地 SDK，返回 (numpy, {SDK 类})。IMU 导出不需要 cv2。"""
    add_local_sdk_to_path()
    import numpy as np
    from pyorbbecsdk import (
        Config,
        OBFrameAggregateOutputMode,
        OBPlaybackStatus,
        OBSensorType,
        Pipeline,
        PlaybackDevice,
    )

    return np, {
        "Config": Config,
        "OBFrameAggregateOutputMode": OBFrameAggregateOutputMode,
        "OBPlaybackStatus": OBPlaybackStatus,
        "OBSensorType": OBSensorType,
        "Pipeline": Pipeline,
        "PlaybackDevice": PlaybackDevice,
    }


def _xyz(frame: Any) -> tuple[float, float, float]:
    try:
        value = frame.get_value()
        return float(value.x), float(value.y), float(value.z)
    except Exception:
        return float(frame.get_x()), float(frame.get_y()), float(frame.get_z())


def _safe_int(getter: Callable[[], Any]) -> int:
    try:
        return int(getter())
    except Exception:
        return 0


def _nominal_rate_name(pipeline: Any, sensor_type: Any, sdk: dict[str, Any]) -> str:
    """从 profile 取名义采样率枚举名（仅用于日志展示，可能为 unknown）。"""
    try:
        profiles = pipeline.get_stream_profile_list(sensor_type)
        if profiles is None or profiles.get_count() == 0:
            return "unknown"
        if sensor_type == sdk["OBSensorType"].ACCEL_SENSOR:
            profile = profiles.get_accel_stream_profile(0)
        else:
            profile = profiles.get_gyro_stream_profile(0)
        rate = profile.get_sample_rate()
        return getattr(rate, "name", str(rate))
    except Exception:
        return "unknown"


def _empirical_rate_hz(timestamps_us: list[int], np: Any) -> float | None:
    """从设备时间戳反算实际采样率 Hz。"""
    if len(timestamps_us) < 2:
        return None
    arr = np.asarray(timestamps_us, dtype=np.int64)
    span = int(arr[-1] - arr[0])
    if span <= 0:
        return None
    return (len(arr) - 1) * 1e6 / span


def _fmt_rate(hz: float | None) -> str:
    return f"{hz:.1f} Hz" if hz is not None else "N/A"


def export_bag_imu(
    bag_path: Path,
    *,
    output_dir: Path | None = None,
    output_name: str | None = None,
    export_accel: bool = True,
    export_gyro: bool = True,
    playback_rate: float = 1.0,
    progress: Callable[[str], None] | None = None,
    progress_detail: Callable[[str, float | None], None] | None = None,
    cancel_event: Any | None = None,
    pause_event: Any | None = None,
) -> dict[str, Any]:
    """把单个 Orbbec .bag 的 IMU 流导出为合并 ``imu.csv``。

    返回统计 dict（各流帧数、经验采样率、输出路径等）。
    """
    if not export_accel and not export_gyro:
        raise ValueError("请至少选择 ACCEL 或 GYRO 之一。")
    if playback_rate <= 0:
        raise ValueError("playback_rate 必须大于 0。")
    bag_path = bag_path.expanduser().resolve()
    if not bag_path.is_file() or bag_path.suffix.lower() != ".bag":
        raise FileNotFoundError(f"Bag 文件不存在或格式不正确：{bag_path}")
    output_dir = (output_dir or bag_path.parent).expanduser().resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    if output_name is None:
        output_name = f"{bag_path.stem}_imu.csv"
    if Path(output_name).name != output_name or Path(output_name).suffix.lower() != ".csv":
        raise ValueError("output_name 必须是单个 .csv 文件名。")
    output_path = output_dir / output_name
    temp_path = output_path.with_name(f".{output_path.name}.tmp")

    def report(message: str, fraction: float | None = None) -> None:
        if progress is not None:
            progress(message)
        if progress_detail is not None:
            progress_detail(message, fraction)

    np, sdk = _load_runtime()
    sensor_type = sdk["OBSensorType"]
    aggregate_mode = sdk["OBFrameAggregateOutputMode"]
    playback_status_enum = sdk["OBPlaybackStatus"]

    status_lock = threading.Lock()
    current_status: Any | None = None

    def on_status(status: Any) -> None:
        nonlocal current_status
        with status_lock:
            current_status = status

    playback = sdk["PlaybackDevice"](str(bag_path))
    playback.set_playback_rate(float(playback_rate))
    duration_ms = max(0, int(playback.get_duration()))
    playback.set_playback_status_change_callback(on_status)
    pipeline = sdk["Pipeline"](playback)

    accel_profiles = pipeline.get_stream_profile_list(sensor_type.ACCEL_SENSOR)
    gyro_profiles = pipeline.get_stream_profile_list(sensor_type.GYRO_SENSOR)
    accel_available = accel_profiles is not None and accel_profiles.get_count() > 0
    gyro_available = gyro_profiles is not None and gyro_profiles.get_count() > 0
    if export_accel and not accel_available:
        raise RuntimeError(f"该 bag 不含 ACCEL 流，无法导出加速度：{bag_path.name}")
    if export_gyro and not gyro_available:
        raise RuntimeError(f"该 bag 不含 GYRO 流，无法导出陀螺仪：{bag_path.name}")
    accel_rate_name = (
        _nominal_rate_name(pipeline, sensor_type.ACCEL_SENSOR, sdk) if accel_available else "n/a"
    )
    gyro_rate_name = (
        _nominal_rate_name(pipeline, sensor_type.GYRO_SENSOR, sdk) if gyro_available else "n/a"
    )

    config = sdk["Config"]()
    if export_accel:
        config.enable_accel_stream()
    if export_gyro:
        config.enable_gyro_stream()
    # ANY_SITUATION：只要任一流有帧就输出，避免被未启用的视频流节流到 30Hz。
    config.set_frame_aggregate_output_mode(aggregate_mode.ANY_SITUATION)
    pipeline.start(config)

    accel_count = 0
    gyro_count = 0
    empty_polls = 0
    rows_since_progress = 0
    accel_timestamps: list[int] = []
    gyro_timestamps: list[int] = []
    paused = False

    report(
        f"开始导出 IMU：{bag_path.name}"
        f"（名义率 accel={accel_rate_name}, gyro={gyro_rate_name}）",
        0.0,
    )
    success = False
    try:
        with temp_path.open("w", encoding="utf-8", newline="") as csv_file:
            writer = csv.writer(csv_file)
            writer.writerow(CSV_FIELDNAMES)
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    raise InterruptedError("用户停止任务")
                if pause_event is not None and pause_event.is_set():
                    if not paused:
                        playback.pause()
                        paused = True
                        report(f"已暂停 IMU 导出：{bag_path.name}")
                    while pause_event.is_set():
                        if cancel_event is not None and cancel_event.is_set():
                            raise InterruptedError("用户停止任务")
                        time.sleep(0.05)
                    playback.resume()
                    paused = False
                    report(f"继续 IMU 导出：{bag_path.name}")

                frames = pipeline.wait_for_frames(WAIT_TIMEOUT_MS)
                if frames is None:
                    with status_lock:
                        stopped = current_status == playback_status_enum.STOPPED
                    if stopped:
                        break
                    empty_polls += 1
                    if (
                        empty_polls >= EMPTY_POLL_LIMIT
                        and accel_count == 0
                        and gyro_count == 0
                    ):
                        raise RuntimeError("等待 IMU 帧超时，bag 可能不含启用的 IMU 流。")
                    continue
                empty_polls = 0

                if export_accel:
                    accel = frames.get_accel_frame()
                    if accel is not None:
                        x, y, z = _xyz(accel)
                        ts = _safe_int(accel.get_timestamp_us)
                        writer.writerow(
                            [
                                ts,
                                _safe_int(accel.get_system_timestamp_us),
                                "accel",
                                f"{x:.9f}",
                                f"{y:.9f}",
                                f"{z:.9f}",
                                f"{float(accel.get_temperature()):.6f}",
                                _safe_int(accel.get_index),
                            ]
                        )
                        accel_timestamps.append(ts)
                        accel_count += 1
                        rows_since_progress += 1

                if export_gyro:
                    gyro = frames.get_gyro_frame()
                    if gyro is not None:
                        x, y, z = _xyz(gyro)
                        ts = _safe_int(gyro.get_timestamp_us)
                        writer.writerow(
                            [
                                ts,
                                _safe_int(gyro.get_system_timestamp_us),
                                "gyro",
                                f"{x:.9f}",
                                f"{y:.9f}",
                                f"{z:.9f}",
                                f"{float(gyro.get_temperature()):.6f}",
                                _safe_int(gyro.get_index),
                            ]
                        )
                        gyro_timestamps.append(ts)
                        gyro_count += 1
                        rows_since_progress += 1

                if rows_since_progress >= PROGRESS_INTERVAL_ROWS:
                    rows_since_progress = 0
                    try:
                        position_ms = max(0, int(playback.get_position()))
                    except Exception:
                        position_ms = 0
                    total = accel_count + gyro_count
                    if duration_ms > 0 and position_ms > 0:
                        pct = min(100.0, position_ms * 100.0 / duration_ms)
                        report(
                            f"已导出 {total} 条（accel {accel_count} / gyro {gyro_count}），{pct:.1f}%",
                            pct / 100.0,
                        )
                    else:
                        report(
                            f"已导出 {total} 条（accel {accel_count} / gyro {gyro_count}）"
                        )

        if accel_count == 0 and gyro_count == 0:
            raise RuntimeError("没有提取到任何 IMU 帧。")
        success = True
    finally:
        try:
            pipeline.stop()
        except Exception:
            pass
        if not success:
            temp_path.unlink(missing_ok=True)

    temp_path.replace(output_path)

    accel_rate_hz = _empirical_rate_hz(accel_timestamps, np)
    gyro_rate_hz = _empirical_rate_hz(gyro_timestamps, np)
    report(
        f"完成：{output_path.name}（accel {accel_count} @ {_fmt_rate(accel_rate_hz)}，"
        f"gyro {gyro_count} @ {_fmt_rate(gyro_rate_hz)}）",
        1.0,
    )

    return {
        "bag_path": str(bag_path),
        "output_path": str(output_path),
        "duration_ms": duration_ms,
        "accel_count": accel_count,
        "gyro_count": gyro_count,
        "accel_rate_hz": accel_rate_hz,
        "gyro_rate_hz": gyro_rate_hz,
        "accel_nominal_rate": accel_rate_name,
        "gyro_nominal_rate": gyro_rate_name,
        "csv_fields": list(CSV_FIELDNAMES),
        "units": {
            "timestamp_us": "microsecond",
            "system_timestamp_us": "microsecond",
            "accel_xyz": "m/s^2",
            "gyro_xyz": "rad/s",
            "temperature": "degree_celsius",
        },
    }
