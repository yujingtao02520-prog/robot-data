from __future__ import annotations

import csv
import json
import shutil
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable, TYPE_CHECKING, Iterable


ProgressCallback = Callable[[str, float | None], None]

# 类型注解：批次配置（延迟导入以避免循环依赖）
if TYPE_CHECKING:
    from program.batch_config import BatchConfig


@dataclass(frozen=True)
class ExtractOptions:
    write_rgb_video: bool = True
    write_depth_preview: bool = True
    depth_chunk_frames: int = 120
    min_depth_mm: float = 20.0
    max_depth_mm: float = 5000.0
    default_fps: float = 30.0
    max_match_delta_ms: float = 50.0
    max_frames: int | None = None


def output_directory_for_bag(bag_path: Path, output_root: Path) -> Path:
    return output_root / bag_path.stem

def find_intrinsics_file(bag_path: Path) -> Path | None:
    candidate = bag_path.with_name(f"{bag_path.stem}_intrinsics.json")
    return candidate if candidate.is_file() else None


def inspect_intrinsics(path: Path | None) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    if path is None:
        return None, {"status": "missing", "warnings": ["未找到同名 _intrinsics.json"]}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        return None, {"status": "invalid", "source": str(path), "warnings": [str(exc)]}
    camera = data.get("camera_param") or {}
    rgb = camera.get("rgb_intrinsic") or {}
    depth = camera.get("depth_intrinsic") or {}
    extrinsic = camera.get("depth_to_color_extrinsic") or {}
    rotation = extrinsic.get("rotation_row_major") or extrinsic.get("rotation_matrix") or []
    translation = extrinsic.get("translation_mm") or []
    warnings: list[str] = []
    if not rgb.get("camera_matrix"):
        warnings.append("RGB 内参矩阵缺失")
    if not depth.get("camera_matrix"):
        warnings.append("Depth 内参矩阵缺失")
    if len(rotation) not in (9, 3):
        warnings.append("Depth-to-Color 旋转矩阵缺失或不完整")
    if len(translation) != 3:
        warnings.append("Depth-to-Color 平移向量缺失或不完整")
    status = "complete" if not warnings else "incomplete"
    return data, {
        "status": status,
        "source": str(path),
        "schema": data.get("schema"),
        "device_serial": (data.get("device") or {}).get("serial_number"),
        "rgb_size": [rgb.get("width"), rgb.get("height")],
        "depth_size": [depth.get("width"), depth.get("height")],
        "warnings": warnings,
    }


def _load_runtime() -> tuple[Any, Any, dict[str, Any]]:
    from tools.orbbec_loader.runtime import add_local_sdk_to_path

    add_local_sdk_to_path()
    import cv2
    import numpy as np
    from pyorbbecsdk import (
        Config,
        OBFormat,
        OBFrameAggregateOutputMode,
        OBPlaybackStatus,
        OBSensorType,
        Pipeline,
        PlaybackDevice,
    )

    return cv2, np, {
        "Config": Config,
        "OBFormat": OBFormat,
        "OBFrameAggregateOutputMode": OBFrameAggregateOutputMode,
        "OBPlaybackStatus": OBPlaybackStatus,
        "OBSensorType": OBSensorType,
        "Pipeline": Pipeline,
        "PlaybackDevice": PlaybackDevice,
    }


def _color_to_bgr(frame: Any, cv2: Any, np: Any, ob_format: Any) -> Any | None:
    width, height = frame.get_width(), frame.get_height()
    data = np.asanyarray(frame.get_data())
    frame_format = frame.get_format()
    if frame_format == ob_format.RGB:
        return cv2.cvtColor(np.resize(data, (height, width, 3)), cv2.COLOR_RGB2BGR)
    if frame_format == ob_format.BGR:
        return np.resize(data, (height, width, 3)).copy()
    if frame_format == ob_format.MJPG:
        return cv2.imdecode(data, cv2.IMREAD_COLOR)
    if frame_format == ob_format.YUYV:
        return cv2.cvtColor(np.resize(data, (height, width, 2)), cv2.COLOR_YUV2BGR_YUYV)
    if frame_format == ob_format.UYVY:
        return cv2.cvtColor(np.resize(data, (height, width, 2)), cv2.COLOR_YUV2BGR_UYVY)
    if frame_format == ob_format.NV12:
        return cv2.cvtColor(data.reshape((height * 3 // 2, width)), cv2.COLOR_YUV2BGR_NV12)
    if frame_format == ob_format.NV21:
        return cv2.cvtColor(data.reshape((height * 3 // 2, width)), cv2.COLOR_YUV2BGR_NV21)
    return None


def _timestamp_us(frame: Any) -> int:
    try:
        return int(frame.get_timestamp_us())
    except Exception:
        return int(frame.get_timestamp()) * 1000


def _system_timestamp_us(frame: Any) -> int | None:
    try:
        return int(frame.get_system_timestamp_us())
    except Exception:
        try:
            return int(frame.get_system_timestamp()) * 1000
        except Exception:
            return None


def _frame_number(frame: Any) -> int | None:
    for method in ("get_index", "get_frame_number"):
        try:
            return int(getattr(frame, method)())
        except Exception:
            continue
    return None


def _frame_fps(frame: Any, fallback: float) -> float:
    try:
        profile = frame.get_stream_profile().as_video_stream_profile()
        fps = float(profile.get_fps())
        return fps if fps > 0 else fallback
    except Exception:
        return fallback


def _even(image: Any) -> Any:
    height, width = image.shape[:2]
    return image[: height - height % 2, : width - width % 2]


def _write_depth_chunk(
    output_dir: Path,
    chunk_index: int,
    frames: list[Any],
    frame_indices: list[int],
    timestamps_us: list[int],
    np: Any,
) -> str | None:
    if not frames:
        return None
    name = f"depth_{chunk_index:05d}.npz"
    final_path = output_dir / name
    temp_path = output_dir / f".{name}.tmp.npz"
    np.savez_compressed(
        temp_path,
        depth_raw=np.stack(frames, axis=0),
        frame_index=np.asarray(frame_indices, dtype=np.int64),
        timestamp_us=np.asarray(timestamps_us, dtype=np.int64),
    )
    temp_path.replace(final_path)
    frames.clear()
    frame_indices.clear()
    timestamps_us.clear()
    return name


def extract_bag(
    bag_path: Path,
    output_root: Path,
    options: ExtractOptions | None = None,
    batch_config: BatchConfig | None = None,
    *,
    progress: ProgressCallback | None = None,
    cancel_event: threading.Event | None = None,
) -> dict[str, Any]:
    options = options or ExtractOptions()
    bag_path = bag_path.expanduser().resolve()
    output_root = output_root.expanduser().resolve()
    if not bag_path.is_file() or bag_path.suffix.lower() != ".bag":
        raise FileNotFoundError(f"Bag 文件不存在或格式不正确：{bag_path}")
    if options.depth_chunk_frames <= 0:
        raise ValueError("depth_chunk_frames 必须大于 0")
    if options.max_frames is not None and options.max_frames <= 0:
        raise ValueError("max_frames 必须大于 0")

    cv2, np, sdk = _load_runtime()
    output_dir = output_directory_for_bag(bag_path, output_root)
    depth_dir = output_dir / "depth"
    output_dir.mkdir(parents=True, exist_ok=True)
    depth_dir.mkdir(parents=True, exist_ok=True)
    intrinsics_path = find_intrinsics_file(bag_path)
    _, calibration = inspect_intrinsics(intrinsics_path)
    if intrinsics_path is not None:
        shutil.copy2(intrinsics_path, output_dir / "camera_intrinsics.json")

    status_lock = threading.Lock()
    playback_status: Any | None = None
    pipeline = None
    rgb_writer = None
    depth_writer = None
    match_file = None
    started_at = time.time()
    frame_count = 0
    rejected_count = 0
    empty_polls = 0
    depth_chunk_index = 0
    depth_chunk: list[Any] = []
    depth_chunk_frame_indices: list[int] = []
    depth_chunk_timestamps: list[int] = []
    depth_chunks: list[str] = []
    deltas_us: list[int] = []
    depth_scale_values: list[float] = []
    rgb_size: tuple[int, int] | None = None
    depth_size: tuple[int, int] | None = None
    duration_ms = 0

    def report(message: str, fraction: float | None = None) -> None:
        if progress is not None:
            progress(message, fraction)

    def on_status(status: Any) -> None:
        nonlocal playback_status
        with status_lock:
            playback_status = status

    manifest_path = output_dir / "manifest.json"
    matches_path = output_dir / "rgb_depth_matches.csv"
    try:
        playback = sdk["PlaybackDevice"](str(bag_path))
        duration_ms = max(0, int(playback.get_duration()))
        playback.set_playback_status_change_callback(on_status)
        pipeline = sdk["Pipeline"](playback)
        config = sdk["Config"]()
        config.enable_stream(sdk["OBSensorType"].COLOR_SENSOR)
        config.enable_stream(sdk["OBSensorType"].DEPTH_SENSOR)
        try:
            mode = sdk["OBFrameAggregateOutputMode"].OB_FRAME_AGGREGATE_OUTPUT_ALL_TYPE_FRAME_REQUIRE
            config.set_frame_aggregate_output_mode(mode)
        except Exception:
            pass
        pipeline.start(config)

        match_file = matches_path.open("w", encoding="utf-8", newline="")
        match_writer = csv.DictWriter(
            match_file,
            fieldnames=[
                "frame_index",
                "rgb_frame_number",
                "depth_frame_number",
                "rgb_timestamp_us",
                "depth_timestamp_us",
                "delta_us",
                "rgb_system_timestamp_us",
                "depth_system_timestamp_us",
                "depth_scale_mm",
                "match_status",
                "depth_chunk",
                "depth_chunk_offset",
            ],
        )
        match_writer.writeheader()
        report(f"开始解析 {bag_path.name}", 0.0)
        if calibration["status"] != "complete":
            report("标定警告：" + "；".join(calibration["warnings"]), None)

        while True:
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("用户取消任务")
            frames = pipeline.wait_for_frames(100)
            if frames is None:
                with status_lock:
                    stopped = playback_status == sdk["OBPlaybackStatus"].STOPPED
                if stopped:
                    break
                empty_polls += 1
                if empty_polls >= 100:
                    if frame_count:
                        break
                    raise RuntimeError("等待 RGB-D frameset 超时")
                continue

            color = frames.get_color_frame()
            depth = frames.get_depth_frame()
            if color is None or depth is None:
                rejected_count += 1
                continue
            empty_polls = 0

            bgr = _color_to_bgr(color, cv2, np, sdk["OBFormat"])
            if bgr is None:
                rejected_count += 1
                continue
            bgr = _even(bgr)
            rgb_height, rgb_width = bgr.shape[:2]

            depth_raw = np.frombuffer(depth.get_data(), dtype=np.uint16).reshape(
                (depth.get_height(), depth.get_width())
            ).copy()
            depth_scale = float(depth.get_depth_scale())
            rgb_ts = _timestamp_us(color)
            depth_ts = _timestamp_us(depth)
            delta_us = depth_ts - rgb_ts
            match_status = (
                "matched"
                if abs(delta_us) <= options.max_match_delta_ms * 1000.0
                else "delta_exceeded"
            )

            if rgb_writer is None and options.write_rgb_video:
                rgb_size = (rgb_width, rgb_height)
                rgb_writer = cv2.VideoWriter(
                    str(output_dir / "rgb.mp4"),
                    cv2.VideoWriter_fourcc(*"mp4v"),
                    _frame_fps(color, options.default_fps),
                    rgb_size,
                )
                if not rgb_writer.isOpened():
                    raise RuntimeError("无法创建 RGB MP4")
            if rgb_writer is not None:
                if rgb_size != (rgb_width, rgb_height):
                    bgr = cv2.resize(bgr, rgb_size)
                rgb_writer.write(bgr)

            if depth_writer is None and options.write_depth_preview:
                depth_size = (depth.get_width(), depth.get_height())
                depth_writer = cv2.VideoWriter(
                    str(output_dir / "depth_preview.mp4"),
                    cv2.VideoWriter_fourcc(*"mp4v"),
                    _frame_fps(depth, options.default_fps),
                    depth_size,
                )
                if not depth_writer.isOpened():
                    raise RuntimeError("无法创建 Depth 预览 MP4")
            if depth_writer is not None:
                depth_mm = depth_raw.astype(np.float32) * depth_scale
                valid = (depth_mm >= options.min_depth_mm) & (depth_mm <= options.max_depth_mm)
                normalized = np.clip(
                    (depth_mm - options.min_depth_mm)
                    / (options.max_depth_mm - options.min_depth_mm),
                    0.0,
                    1.0,
                )
                depth_8 = (normalized * 255.0).astype(np.uint8)
                preview = cv2.applyColorMap(depth_8, cv2.COLORMAP_JET)
                preview[~valid] = 0
                depth_writer.write(preview)

            chunk_name = f"depth_{depth_chunk_index:05d}.npz"
            chunk_offset = len(depth_chunk)
            depth_chunk.append(depth_raw)
            depth_chunk_frame_indices.append(frame_count)
            depth_chunk_timestamps.append(depth_ts)
            match_writer.writerow(
                {
                    "frame_index": frame_count,
                    "rgb_frame_number": _frame_number(color),
                    "depth_frame_number": _frame_number(depth),
                    "rgb_timestamp_us": rgb_ts,
                    "depth_timestamp_us": depth_ts,
                    "delta_us": delta_us,
                    "rgb_system_timestamp_us": _system_timestamp_us(color),
                    "depth_system_timestamp_us": _system_timestamp_us(depth),
                    "depth_scale_mm": depth_scale,
                    "match_status": match_status,
                    "depth_chunk": chunk_name,
                    "depth_chunk_offset": chunk_offset,
                }
            )
            deltas_us.append(delta_us)
            depth_scale_values.append(depth_scale)
            frame_count += 1

            if len(depth_chunk) >= options.depth_chunk_frames:
                written = _write_depth_chunk(
                    depth_dir,
                    depth_chunk_index,
                    depth_chunk,
                    depth_chunk_frame_indices,
                    depth_chunk_timestamps,
                    np,
                )
                if written:
                    depth_chunks.append(written)
                depth_chunk_index += 1

            if options.max_frames is not None and frame_count >= options.max_frames:
                report(f"已达到调试帧数上限：{options.max_frames}", None)
                break

            if frame_count % 30 == 0:
                try:
                    position_ms = max(0, int(playback.get_position()))
                except Exception:
                    position_ms = 0
                fraction = min(1.0, position_ms / duration_ms) if duration_ms else None
                report(f"{bag_path.name}: {frame_count} 对 RGB-D 帧", fraction)

        written = _write_depth_chunk(
            depth_dir,
            depth_chunk_index,
            depth_chunk,
            depth_chunk_frame_indices,
            depth_chunk_timestamps,
            np,
        )
        if written:
            depth_chunks.append(written)
    except Exception as exc:
        failure = {
            "schema": "robot_data.rgbd_extract.v1",
            "status": "cancelled" if isinstance(exc, InterruptedError) else "failed",
            "input_bag": str(bag_path),
            "output_dir": str(output_dir),
            "error": str(exc),
            "frames_written": frame_count,
            "options": asdict(options),
            "calibration": calibration,
        }
        manifest_path.write_text(json.dumps(failure, ensure_ascii=False, indent=2), encoding="utf-8")
        raise
    finally:
        if match_file is not None:
            match_file.close()
        if rgb_writer is not None:
            rgb_writer.release()
        if depth_writer is not None:
            depth_writer.release()
        if pipeline is not None:
            try:
                pipeline.stop()
            except Exception:
                pass

    if frame_count == 0:
        raise RuntimeError("没有提取到匹配的 RGB-D 帧")

    delta_array = np.asarray(deltas_us, dtype=np.int64)
    abs_delta = np.abs(delta_array)

    # 构建批次信息
    batch_info: dict[str, Any] = {}
    if batch_config is not None:
        batch_info = {
            "batch_id": batch_config.batch_id,
            "metadata_tags": {
                "store_name": batch_config.metadata.store_name,
                "location_code": batch_config.metadata.location_code,
                "operator": batch_config.metadata.operator,
                "collection_date": batch_config.metadata.collection_date,
                "device_group_id": batch_config.metadata.device_group_id,
            }
        }
        # 移除空值
        batch_info["metadata_tags"] = {
            k: v for k, v in batch_info["metadata_tags"].items() if v
        }

    manifest = {
        "schema": "robot_data.rgbd_extract.v1",
        "status": "succeeded",
        "input_bag": str(bag_path),
        "output_dir": str(output_dir),
        "duration_ms": duration_ms,
        "elapsed_seconds": round(time.time() - started_at, 3),
        "matched_frames": frame_count,
        "rejected_framesets": rejected_count,
        "rgb_size": list(rgb_size) if rgb_size else None,
        "depth_size": list(depth_size) if depth_size else None,
        "depth_chunks": depth_chunks,
        "depth_scale_mm_min": min(depth_scale_values) if depth_scale_values else None,
        "depth_scale_mm_max": max(depth_scale_values) if depth_scale_values else None,
        "match_delta_us": {
            "median": float(np.median(abs_delta)),
            "p95": float(np.percentile(abs_delta, 95)),
            "p99": float(np.percentile(abs_delta, 99)),
            "max": int(abs_delta.max()),
            "exceeded_count": int(
                np.count_nonzero(abs_delta > options.max_match_delta_ms * 1000.0)
            ),
        },
        "outputs": {
            "matches_csv": matches_path.name,
            "rgb_video": "rgb.mp4" if options.write_rgb_video else None,
            "depth_preview": "depth_preview.mp4" if options.write_depth_preview else None,
            "depth_directory": "depth",
        },
        "options": asdict(options),
        "calibration": calibration,
    }

    # 添加批次信息（如果有）
    if batch_info:
        manifest["batch_info"] = batch_info
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    report(f"完成：{bag_path.name}，共 {frame_count} 对 RGB-D 帧", 1.0)
    return manifest


def extract_many(
    bag_paths: Iterable[Path],
    output_root: Path,
    options: ExtractOptions | None = None,
    batch_config: BatchConfig | None = None,
    *,
    progress: ProgressCallback | None = None,
    cancel_event: threading.Event | None = None,
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for bag_path in bag_paths:
        if cancel_event is not None and cancel_event.is_set():
            break
        results.append(
            extract_bag(
                Path(bag_path),
                output_root,
                options,
                batch_config=batch_config,
                progress=progress,
                cancel_event=cancel_event,
            )
        )
    return results
