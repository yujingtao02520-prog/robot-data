from __future__ import annotations

import csv
from copy import deepcopy
import json
import re
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable, TYPE_CHECKING, Iterable


ProgressCallback = Callable[[str, float | None], None]
BagCompletedCallback = Callable[[Path, dict[str, Any]], None]

# 类型注解：批次配置（延迟导入以避免循环依赖）
if TYPE_CHECKING:
    from program.batch_config import BatchConfig


@dataclass(frozen=True)
class ExtractOptions:
    write_rgb_video: bool = True
    write_depth_preview: bool = True
    write_rgb_depth_overlay: bool = True
    write_color_to_depth: bool = False
    depth_chunk_frames: int = 120
    min_depth_mm: float = 20.0
    max_depth_mm: float = 5000.0
    default_fps: float = 30.0
    max_match_delta_ms: float = 50.0
    max_frames: int | None = None


_INVALID_PATH_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def _safe_path_component(value: str) -> str:
    cleaned = _INVALID_PATH_CHARS.sub("_", value.strip())
    return re.sub(r"\s+", "_", cleaned).strip(" ._")


def batch_directory_parts(
    batch_config: BatchConfig | None,
) -> tuple[str, str]:
    """生成“商铺_工位”和“日期”两级批次目录名。"""
    if batch_config is None:
        return "", ""
    metadata = batch_config.metadata
    store = _safe_path_component(metadata.store_name)
    station = _safe_path_component(metadata.location_code)
    date = _safe_path_component(metadata.collection_date)
    if not store or not station or not date:
        return "", ""
    return f"{store}_{station}", date


def output_directory_for_bag(
    bag_path: Path,
    output_root: Path,
    batch_config: BatchConfig | None = None,
) -> Path:
    """输出为“商铺_工位/日期/原始 Bag 名”三层结构。"""
    store_station, date = batch_directory_parts(batch_config)
    if store_station and date:
        return output_root / store_station / date / bag_path.stem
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
    return data, _inspect_calibration_data(data, str(path))


def _inspect_calibration_data(data: dict[str, Any], source: str) -> dict[str, Any]:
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
    return {
        "status": status,
        "source": source,
        "schema": data.get("schema"),
        "device_serial": (data.get("device") or {}).get("serial_number"),
        "rgb_size": [rgb.get("width"), rgb.get("height")],
        "depth_size": [depth.get("width"), depth.get("height")],
        "warnings": warnings,
    }


def _sdk_intrinsic_dict(intrinsic: Any) -> dict[str, Any]:
    fx, fy = float(intrinsic.fx), float(intrinsic.fy)
    cx, cy = float(intrinsic.cx), float(intrinsic.cy)
    return {
        "width": int(intrinsic.width),
        "height": int(intrinsic.height),
        "fx": fx,
        "fy": fy,
        "cx": cx,
        "cy": cy,
        "camera_matrix": [[fx, 0.0, cx], [0.0, fy, cy], [0.0, 0.0, 1.0]],
    }


def _sdk_distortion_dict(distortion: Any) -> dict[str, float]:
    return {
        name: float(getattr(distortion, name))
        for name in ("k1", "k2", "k3", "k4", "k5", "k6", "p1", "p2")
    }


def _flatten_numeric(values: Any) -> list[float]:
    if hasattr(values, "reshape") and hasattr(values, "tolist"):
        values = values.reshape(-1).tolist()
    elif hasattr(values, "tolist"):
        values = values.tolist()
    flattened: list[float] = []
    for value in values:
        if isinstance(value, (list, tuple)):
            flattened.extend(float(item) for item in value)
        else:
            flattened.append(float(value))
    return flattened


def _sdk_extrinsic_dict(extrinsic: Any) -> dict[str, Any]:
    rotation = _flatten_numeric(extrinsic.rot)
    translation = _flatten_numeric(extrinsic.transform)
    if len(rotation) != 9 or len(translation) != 3:
        raise ValueError("SDK 返回的 Depth-to-Color 外参维度不正确")
    return {
        "rotation_row_major": rotation,
        "rotation_matrix": [rotation[0:3], rotation[3:6], rotation[6:9]],
        "translation_mm": translation,
    }


def _merge_sdk_calibration(
    existing: dict[str, Any] | None,
    camera_param: Any,
    bag_path: Path,
) -> dict[str, Any]:
    """将 Bag 回放时 SDK 返回的完整标定写入侧车标定数据。"""
    data = deepcopy(existing) if existing else {}
    data.setdefault("schema", "multi_camera_datacollect.orbbec_camera_intrinsics.v1")
    camera = dict(data.get("camera_param") or {})
    camera["rgb_intrinsic"] = _sdk_intrinsic_dict(camera_param.rgb_intrinsic)
    camera["depth_intrinsic"] = _sdk_intrinsic_dict(camera_param.depth_intrinsic)
    rgb_distortion = dict(camera.get("rgb_distortion") or {})
    rgb_distortion.update(_sdk_distortion_dict(camera_param.rgb_distortion))
    camera["rgb_distortion"] = rgb_distortion
    depth_distortion = dict(camera.get("depth_distortion") or {})
    depth_distortion.update(_sdk_distortion_dict(camera_param.depth_distortion))
    camera["depth_distortion"] = depth_distortion
    camera["depth_to_color_extrinsic"] = _sdk_extrinsic_dict(camera_param.transform)
    data["camera_param"] = camera
    data["calibration_extraction"] = {
        "source": "bag_playback_sdk",
        "bag_path": str(bag_path),
        "method": "Pipeline.get_camera_param",
    }
    return data


def _write_json_atomic(path: Path, data: dict[str, Any]) -> None:
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def _load_runtime() -> tuple[Any, Any, dict[str, Any]]:
    from tools.orbbec_loader.runtime import add_local_sdk_to_path

    add_local_sdk_to_path()
    import cv2
    import numpy as np
    from pyorbbecsdk import (
        AlignFilter,
        Config,
        FormatConvertFilter,
        OBConvertFormat,
        OBFormat,
        OBFrameAggregateOutputMode,
        OBPlaybackStatus,
        OBSensorType,
        OBStreamType,
        Pipeline,
        PlaybackDevice,
    )

    return cv2, np, {
        "AlignFilter": AlignFilter,
        "Config": Config,
        "FormatConvertFilter": FormatConvertFilter,
        "OBConvertFormat": OBConvertFormat,
        "OBFormat": OBFormat,
        "OBFrameAggregateOutputMode": OBFrameAggregateOutputMode,
        "OBPlaybackStatus": OBPlaybackStatus,
        "OBSensorType": OBSensorType,
        "OBStreamType": OBStreamType,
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


def _prepare_color_to_depth_frames(
    frames: Any,
    color: Any,
    sdk: dict[str, Any],
    format_converter: Any,
) -> tuple[Any, str | None]:
    """让 SDK C2D AlignFilter 能处理 Bag 中的压缩彩色帧。

    当前 SDK 不能直接对 MJPG 执行 C2D。FormatConvertFilter 会保留帧的
    profile/时间戳/标定关系，并将解压后的 RGB 帧替换进原 FrameSet，随后仍由
    AlignFilter(DEPTH_STREAM) 完成空间配准。
    """
    if color.get_format() != sdk["OBFormat"].MJPG:
        return frames, None
    format_converter.set_format_convert_format(
        sdk["OBConvertFormat"].MJPG_TO_RGB888
    )
    converted = format_converter.process(color)
    if converted is None:
        raise RuntimeError("无法将 MJPG 彩色帧转换为 RGB，C2D 对齐无法继续")
    frames.push_frame(converted)
    replaced = frames.get_color_frame()
    if replaced is None or replaced.get_format() != sdk["OBFormat"].RGB:
        raise RuntimeError("SDK FrameSet 未接受转换后的 RGB 帧，C2D 对齐无法继续")
    return frames, "MJPG_TO_RGB888"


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


def _depth_colormap(
    depth_raw: Any,
    depth_scale: float,
    min_depth_mm: float,
    max_depth_mm: float,
    cv2: Any,
    np: Any,
) -> tuple[Any, Any]:
    depth_mm = depth_raw.astype(np.float32) * depth_scale
    valid = (
        (depth_raw > 0)
        & (depth_mm >= min_depth_mm)
        & (depth_mm <= max_depth_mm)
    )
    visual_min = max(float(min_depth_mm), 1.0)
    visual_max = max(float(max_depth_mm), visual_min + 1.0)
    clipped = np.clip(depth_mm, visual_min, visual_max)
    normalized = (
        np.log(clipped) - np.log(visual_min)
    ) / (
        np.log(visual_max) - np.log(visual_min)
    )
    depth_8 = (np.clip(normalized, 0.0, 1.0) * 255.0).astype(np.uint8)
    preview = cv2.applyColorMap(depth_8, cv2.COLORMAP_TURBO)
    preview[~valid] = 0
    return preview, valid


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
    pause_event: threading.Event | None = None,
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
    output_dir = output_directory_for_bag(bag_path, output_root, batch_config)
    depth_dir = output_dir / "depth"
    output_dir.mkdir(parents=True, exist_ok=True)
    depth_dir.mkdir(parents=True, exist_ok=True)
    intrinsics_path = find_intrinsics_file(bag_path)
    calibration_data, calibration = inspect_intrinsics(intrinsics_path)
    calibration_output_path = output_dir / "camera_intrinsics.json"
    if calibration_data is not None:
        _write_json_atomic(calibration_output_path, calibration_data)

    status_lock = threading.Lock()
    playback_status: Any | None = None
    pipeline = None
    align_filter = None
    color_to_depth_filter = None
    color_to_depth_format_converter = None
    rgb_writer = None
    depth_writer = None
    overlay_writer = None
    color_to_depth_rgb_writer = None
    color_to_depth_depth_writer = None
    color_to_depth_overlay_writer = None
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
    aligned_depth_size: tuple[int, int] | None = None
    color_to_depth_size: tuple[int, int] | None = None
    calibration_extracted = False
    spatial_alignment: dict[str, Any] = {
        "status": "not_requested" if not options.write_rgb_depth_overlay else "pending",
        "method": "Orbbec AlignFilter",
        "target_stream": "color",
    }
    color_to_depth_alignment: dict[str, Any] = {
        "status": "pending" if options.write_color_to_depth else "not_requested",
        "method": "Orbbec AlignFilter",
        "target_stream": "depth",
    }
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
        if options.write_rgb_depth_overlay:
            align_filter = sdk["AlignFilter"](sdk["OBStreamType"].COLOR_STREAM)
        if options.write_color_to_depth:
            color_to_depth_filter = sdk["AlignFilter"](
                sdk["OBStreamType"].DEPTH_STREAM
            )
            color_to_depth_format_converter = sdk["FormatConvertFilter"]()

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
                raise InterruptedError("用户停止任务")
            if pause_event is not None and pause_event.is_set():
                playback.pause()
                report(f"已暂停：{bag_path.name}", None)
                while pause_event.is_set():
                    if cancel_event is not None and cancel_event.is_set():
                        raise InterruptedError("用户停止任务")
                    time.sleep(0.05)
                if cancel_event is not None and cancel_event.is_set():
                    raise InterruptedError("用户停止任务")
                playback.resume()
                report(f"继续解析：{bag_path.name}", None)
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

            if not calibration_extracted:
                try:
                    camera_param = pipeline.get_camera_param()
                    calibration_data = _merge_sdk_calibration(
                        calibration_data,
                        camera_param,
                        bag_path,
                    )
                    _write_json_atomic(calibration_output_path, calibration_data)
                    calibration = _inspect_calibration_data(
                        calibration_data,
                        str(calibration_output_path),
                    )
                    calibration["method"] = "Pipeline.get_camera_param"
                    calibration_extracted = True
                    report("已从 Bag/SDK 提取完整相机内参与 Depth-to-Color 外参", None)
                except Exception as exc:
                    calibration_extracted = True
                    if options.write_rgb_depth_overlay or options.write_color_to_depth:
                        raise RuntimeError(
                            f"无法从 Bag/SDK 提取完整相机标定：{exc}"
                        ) from exc
                    report(f"标定提取警告：{exc}", None)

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

            if rgb_size is None:
                rgb_size = (rgb_width, rgb_height)
            if depth_size is None:
                depth_size = (depth.get_width(), depth.get_height())

            overlay = None
            if align_filter is not None:
                aligned_result = align_filter.process(frames)
                if aligned_result is None:
                    raise RuntimeError("AlignFilter 未返回对齐 FrameSet")
                aligned_frames = aligned_result.as_frame_set()
                aligned_color = aligned_frames.get_color_frame()
                aligned_depth = aligned_frames.get_depth_frame()
                if aligned_color is None or aligned_depth is None:
                    raise RuntimeError("AlignFilter 输出缺少 Color 或 Depth 帧")
                aligned_bgr = _color_to_bgr(aligned_color, cv2, np, sdk["OBFormat"])
                if aligned_bgr is None:
                    raise RuntimeError("无法解码 AlignFilter 输出的 Color 帧")
                aligned_bgr = _even(aligned_bgr)
                aligned_depth_raw = np.frombuffer(
                    aligned_depth.get_data(),
                    dtype=np.uint16,
                ).reshape(
                    (aligned_depth.get_height(), aligned_depth.get_width())
                ).copy()
                aligned_preview, aligned_valid = _depth_colormap(
                    aligned_depth_raw,
                    float(aligned_depth.get_depth_scale()),
                    options.min_depth_mm,
                    options.max_depth_mm,
                    cv2,
                    np,
                )
                if aligned_preview.shape[:2] != aligned_bgr.shape[:2]:
                    raise RuntimeError(
                        "AlignFilter 输出尺寸不一致："
                        f"Color={aligned_bgr.shape[1]}x{aligned_bgr.shape[0]}，"
                        f"Depth={aligned_preview.shape[1]}x{aligned_preview.shape[0]}"
                    )
                overlay_alpha = 0.45
                blended = cv2.addWeighted(
                    aligned_bgr,
                    1.0 - overlay_alpha,
                    aligned_preview,
                    overlay_alpha,
                    0.0,
                )
                overlay = aligned_bgr.copy()
                overlay[aligned_valid] = blended[aligned_valid]
                aligned_depth_size = (
                    aligned_depth.get_width(),
                    aligned_depth.get_height(),
                )
                spatial_alignment = {
                    "status": "succeeded",
                    "method": "Orbbec AlignFilter",
                    "target_stream": "color",
                    "aligned_depth_size": list(aligned_depth_size),
                    "overlay_alpha": overlay_alpha,
                }

            color_to_depth_bgr = None
            color_to_depth_preview = None
            color_to_depth_overlay = None
            if color_to_depth_filter is not None:
                c2d_frames, format_conversion = _prepare_color_to_depth_frames(
                    frames,
                    color,
                    sdk,
                    color_to_depth_format_converter,
                )
                c2d_result = color_to_depth_filter.process(c2d_frames)
                if c2d_result is None:
                    raise RuntimeError("C2D AlignFilter 未返回对齐 FrameSet")
                c2d_frameset = c2d_result.as_frame_set()
                c2d_color = c2d_frameset.get_color_frame()
                c2d_depth = c2d_frameset.get_depth_frame()
                if c2d_color is None or c2d_depth is None:
                    raise RuntimeError("C2D AlignFilter 输出缺少 Color 或 Depth 帧")
                color_to_depth_bgr = _color_to_bgr(
                    c2d_color,
                    cv2,
                    np,
                    sdk["OBFormat"],
                )
                if color_to_depth_bgr is None:
                    raise RuntimeError(
                        f"无法解码 C2D 对齐后的 Color 帧：{c2d_color.get_format()}"
                    )
                color_to_depth_bgr = _even(color_to_depth_bgr)
                c2d_depth_raw = np.frombuffer(
                    c2d_depth.get_data(),
                    dtype=np.uint16,
                ).reshape(
                    (c2d_depth.get_height(), c2d_depth.get_width())
                ).copy()
                color_to_depth_preview, c2d_valid = _depth_colormap(
                    c2d_depth_raw,
                    float(c2d_depth.get_depth_scale()),
                    options.min_depth_mm,
                    options.max_depth_mm,
                    cv2,
                    np,
                )
                if color_to_depth_preview.shape[:2] != color_to_depth_bgr.shape[:2]:
                    raise RuntimeError(
                        "C2D AlignFilter 输出尺寸不一致："
                        f"Color={color_to_depth_bgr.shape[1]}x{color_to_depth_bgr.shape[0]}，"
                        f"Depth={color_to_depth_preview.shape[1]}x{color_to_depth_preview.shape[0]}"
                    )
                c2d_alpha = 0.45
                c2d_blended = cv2.addWeighted(
                    color_to_depth_bgr,
                    1.0 - c2d_alpha,
                    color_to_depth_preview,
                    c2d_alpha,
                    0.0,
                )
                color_to_depth_overlay = color_to_depth_bgr.copy()
                color_to_depth_overlay[c2d_valid] = c2d_blended[c2d_valid]
                color_to_depth_size = (
                    c2d_depth.get_width(),
                    c2d_depth.get_height(),
                )
                color_to_depth_alignment = {
                    "status": "succeeded",
                    "method": "Orbbec AlignFilter",
                    "target_stream": "depth",
                    "aligned_rgb_size": list(color_to_depth_size),
                    "aligned_depth_size": list(color_to_depth_size),
                    "color_format_conversion": format_conversion,
                    "overlay_alpha": c2d_alpha,
                }

            if rgb_writer is None and options.write_rgb_video:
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
                depth_writer = cv2.VideoWriter(
                    str(output_dir / "depth_preview.mp4"),
                    cv2.VideoWriter_fourcc(*"mp4v"),
                    _frame_fps(depth, options.default_fps),
                    depth_size,
                )
                if not depth_writer.isOpened():
                    raise RuntimeError("无法创建 Depth 预览 MP4")
            if depth_writer is not None:
                preview, _ = _depth_colormap(
                    depth_raw,
                    depth_scale,
                    options.min_depth_mm,
                    options.max_depth_mm,
                    cv2,
                    np,
                )
                depth_writer.write(preview)

            if overlay_writer is None and overlay is not None:
                overlay_writer = cv2.VideoWriter(
                    str(output_dir / "rgb_depth_overlay.mp4"),
                    cv2.VideoWriter_fourcc(*"mp4v"),
                    _frame_fps(color, options.default_fps),
                    (overlay.shape[1], overlay.shape[0]),
                )
                if not overlay_writer.isOpened():
                    raise RuntimeError("无法创建 RGB-Depth 叠加预览 MP4")
            if overlay_writer is not None and overlay is not None:
                overlay_writer.write(overlay)

            if color_to_depth_rgb_writer is None and color_to_depth_bgr is not None:
                color_to_depth_rgb_writer = cv2.VideoWriter(
                    str(output_dir / "color_to_depth_rgb.mp4"),
                    cv2.VideoWriter_fourcc(*"mp4v"),
                    _frame_fps(depth, options.default_fps),
                    (color_to_depth_bgr.shape[1], color_to_depth_bgr.shape[0]),
                )
                if not color_to_depth_rgb_writer.isOpened():
                    raise RuntimeError("无法创建 C2D 对齐 RGB MP4")
            if color_to_depth_rgb_writer is not None and color_to_depth_bgr is not None:
                color_to_depth_rgb_writer.write(color_to_depth_bgr)

            if color_to_depth_depth_writer is None and color_to_depth_preview is not None:
                color_to_depth_depth_writer = cv2.VideoWriter(
                    str(output_dir / "color_to_depth_depth_preview.mp4"),
                    cv2.VideoWriter_fourcc(*"mp4v"),
                    _frame_fps(depth, options.default_fps),
                    (color_to_depth_preview.shape[1], color_to_depth_preview.shape[0]),
                )
                if not color_to_depth_depth_writer.isOpened():
                    raise RuntimeError("无法创建 C2D Depth 预览 MP4")
            if color_to_depth_depth_writer is not None and color_to_depth_preview is not None:
                color_to_depth_depth_writer.write(color_to_depth_preview)

            if color_to_depth_overlay_writer is None and color_to_depth_overlay is not None:
                color_to_depth_overlay_writer = cv2.VideoWriter(
                    str(output_dir / "color_to_depth_overlay.mp4"),
                    cv2.VideoWriter_fourcc(*"mp4v"),
                    _frame_fps(depth, options.default_fps),
                    (color_to_depth_overlay.shape[1], color_to_depth_overlay.shape[0]),
                )
                if not color_to_depth_overlay_writer.isOpened():
                    raise RuntimeError("无法创建 C2D RGB-Depth 叠加 MP4")
            if color_to_depth_overlay_writer is not None and color_to_depth_overlay is not None:
                color_to_depth_overlay_writer.write(color_to_depth_overlay)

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
            "spatial_alignment": spatial_alignment,
            "color_to_depth_alignment": color_to_depth_alignment,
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
        if overlay_writer is not None:
            overlay_writer.release()
        if color_to_depth_rgb_writer is not None:
            color_to_depth_rgb_writer.release()
        if color_to_depth_depth_writer is not None:
            color_to_depth_depth_writer.release()
        if color_to_depth_overlay_writer is not None:
            color_to_depth_overlay_writer.release()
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
                "operator_id": batch_config.metadata.operator_id,
                "collection_date": batch_config.metadata.collection_date,
                "device_group_id": batch_config.metadata.device_group_id,
                "notes": batch_config.metadata.notes,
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
            "rgb_depth_overlay": (
                "rgb_depth_overlay.mp4" if overlay_writer is not None else None
            ),
            "color_to_depth_rgb": (
                "color_to_depth_rgb.mp4"
                if color_to_depth_rgb_writer is not None
                else None
            ),
            "color_to_depth_depth_preview": (
                "color_to_depth_depth_preview.mp4"
                if color_to_depth_depth_writer is not None
                else None
            ),
            "color_to_depth_overlay": (
                "color_to_depth_overlay.mp4"
                if color_to_depth_overlay_writer is not None
                else None
            ),
            "depth_directory": "depth",
        },
        "options": asdict(options),
        "calibration": calibration,
        "spatial_alignment": spatial_alignment,
        "color_to_depth_alignment": color_to_depth_alignment,
        "depth_visualization": {
            "colormap": "TURBO",
            "normalization": "logarithmic",
            "min_depth_mm": options.min_depth_mm,
            "max_depth_mm": options.max_depth_mm,
        },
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
    pause_event: threading.Event | None = None,
    bag_completed: BagCompletedCallback | None = None,
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for bag_path in bag_paths:
        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError("用户停止任务")
        resolved_bag = Path(bag_path)
        manifest = extract_bag(
            resolved_bag,
            output_root,
            options,
            batch_config=batch_config,
            progress=progress,
            cancel_event=cancel_event,
            pause_event=pause_event,
        )
        results.append(manifest)
        if bag_completed is not None:
            bag_completed(resolved_bag, manifest)
    return results
