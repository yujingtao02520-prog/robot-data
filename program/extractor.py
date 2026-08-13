from __future__ import annotations

import csv
from collections import deque
from concurrent.futures import (
    FIRST_COMPLETED,
    Future,
    ProcessPoolExecutor,
    ThreadPoolExecutor,
    wait,
)
from copy import deepcopy
import json
import multiprocessing
import re
import subprocess
import threading
import time
import zipfile
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from typing import Any, Callable, TYPE_CHECKING, Iterable

from program.batch_config import UNSPECIFIED_WORKSTATION_NAME
from program.depth_visualization import depth_colormap as _depth_colormap


ProgressCallback = Callable[[str, float | None], None]
BagCompletedCallback = Callable[[Path, dict[str, Any]], None]

# 类型注解：批次配置（延迟导入以避免循环依赖）
if TYPE_CHECKING:
    from program.batch_config import BatchConfig


@dataclass(frozen=True)
class ExtractOptions:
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
    force: bool = False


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
    station = (
        _safe_path_component(metadata.location_code)
        or UNSPECIFIED_WORKSTATION_NAME
    )
    date = _safe_path_component(metadata.collection_date)
    if not store or not date:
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


def raw_data_directory_for_bag(bag_path: Path) -> Path:
    """Return the in-place ``raw_data`` directory for one Bag.

    The production recording layout keeps one Bag and its aligned export in
    ``camera_* / raw_data``. When a Bag has already been placed there, its
    parent is the output directory. For a Bag still in the camera directory,
    create the ``raw_data`` child for the export without moving the source Bag.
    """
    bag = bag_path.expanduser().resolve()
    return bag.parent if bag.parent.name.lower() == "raw_data" else bag.parent / "raw_data"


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


def _coerce_options(options: Any | None) -> ExtractOptions:
    if options is None:
        return ExtractOptions()
    if isinstance(options, ExtractOptions):
        return options
    values = {
        field.name: getattr(options, field.name)
        for field in fields(ExtractOptions)
        if hasattr(options, field.name)
    }
    return ExtractOptions(**values)


def _export_main_task_imu(
    bag_path: Path,
    output_dir: Path,
    options: ExtractOptions,
    *,
    progress: ProgressCallback | None = None,
    progress_start: float = 0.0,
    progress_end: float = 1.0,
    cancel_event: Any | None = None,
    pause_event: Any | None = None,
) -> dict[str, Any]:
    """独立回放 IMU 流，避免高频样本被 RGB-D 的 30 Hz 聚合节流。"""
    from tools.imu_exporter.exporter import export_bag_imu

    def report_imu(message: str, fraction: float | None) -> None:
        if progress is None:
            return
        mapped = (
            None
            if fraction is None
            else progress_start + (progress_end - progress_start) * fraction
        )
        progress(f"IMU：{message}", mapped)

    started = time.perf_counter()
    result = export_bag_imu(
        bag_path,
        output_dir=output_dir,
        output_name="imu.csv",
        export_accel=True,
        export_gyro=True,
        playback_rate=options.playback_rate,
        progress_detail=report_imu,
        cancel_event=cancel_event,
        pause_event=pause_event,
    )
    return {
        "path": Path(result["output_path"]).name,
        "format": "CSV",
        "layout": "combined_accel_gyro_rows",
        "elapsed_seconds": round(time.perf_counter() - started, 3),
        "csv_fields": result["csv_fields"],
        "units": result["units"],
        "accel": {
            "count": result["accel_count"],
            "nominal_rate": result["accel_nominal_rate"],
            "empirical_rate_hz": result["accel_rate_hz"],
        },
        "gyro": {
            "count": result["gyro_count"],
            "nominal_rate": result["gyro_nominal_rate"],
            "empirical_rate_hz": result["gyro_rate_hz"],
        },
    }


@dataclass(frozen=True)
class _DepthChunkResult:
    name: str
    frame_count: int
    file_size_bytes: int
    elapsed_seconds: float


def _write_npz_member(archive: zipfile.ZipFile, name: str, array: Any) -> None:
    from numpy.lib.format import write_array

    with archive.open(name, "w", force_zip64=True) as stream:
        write_array(stream, array, allow_pickle=False)


def _write_depth_chunk_level(
    output_dir: Path,
    chunk_index: int,
    frames: tuple[Any, ...],
    frame_indices: tuple[int, ...],
    rgb_timestamps_us: tuple[int, ...],
    depth_timestamps_us: tuple[int, ...],
    depth_scales_mm: tuple[float, ...],
    compression_level: int,
    np: Any,
) -> _DepthChunkResult:
    name = f"aligned_depth_{chunk_index:05d}.npz"
    final_path = output_dir / name
    temp_path = output_dir / f".{name}.tmp.npz"
    started = time.perf_counter()
    try:
        depth_raw = np.stack(frames, axis=0)
        arrays = (
            ("depth_raw.npy", depth_raw),
            ("frame_index.npy", np.asarray(frame_indices, dtype=np.int64)),
            (
                "rgb_timestamp_us.npy",
                np.asarray(rgb_timestamps_us, dtype=np.int64),
            ),
            (
                "depth_timestamp_us.npy",
                np.asarray(depth_timestamps_us, dtype=np.int64),
            ),
            (
                "depth_scale_mm.npy",
                np.asarray(depth_scales_mm, dtype=np.float32),
            ),
        )
        with zipfile.ZipFile(
            temp_path,
            "w",
            compression=zipfile.ZIP_DEFLATED,
            compresslevel=compression_level,
            allowZip64=True,
        ) as archive:
            for member_name, array in arrays:
                _write_npz_member(archive, member_name, array)
        temp_path.replace(final_path)
    except Exception:
        temp_path.unlink(missing_ok=True)
        raise
    return _DepthChunkResult(
        name=name,
        frame_count=len(frames),
        file_size_bytes=final_path.stat().st_size,
        elapsed_seconds=time.perf_counter() - started,
    )


class _AsyncDepthChunkWriter:
    def __init__(
        self,
        output_dir: Path,
        *,
        compression_level: int,
        workers: int,
        max_pending_chunks: int,
        np: Any,
    ) -> None:
        self.output_dir = output_dir
        self.compression_level = compression_level
        self.max_pending_chunks = max(max_pending_chunks, workers)
        self.np = np
        self.executor = ThreadPoolExecutor(
            max_workers=workers,
            thread_name_prefix="aligned-depth-npz",
        )
        self.pending: deque[tuple[int, Future[_DepthChunkResult]]] = deque()
        self.completed: dict[int, _DepthChunkResult] = {}
        self.backpressure_count = 0

    def _collect_one(self) -> None:
        chunk_index, future = self.pending.popleft()
        self.completed[chunk_index] = future.result()

    def submit(
        self,
        chunk_index: int,
        frames: list[Any],
        frame_indices: list[int],
        rgb_timestamps_us: list[int],
        depth_timestamps_us: list[int],
        depth_scales_mm: list[float],
        *,
        pause_playback: Callable[[], None] | None = None,
        resume_playback: Callable[[], None] | None = None,
    ) -> None:
        if not frames:
            return
        while self.pending and self.pending[0][1].done():
            self._collect_one()
        if len(self.pending) >= self.max_pending_chunks:
            self.backpressure_count += 1
            if pause_playback is not None:
                pause_playback()
            try:
                self._collect_one()
            finally:
                if resume_playback is not None:
                    resume_playback()
        future = self.executor.submit(
            _write_depth_chunk_level,
            self.output_dir,
            chunk_index,
            tuple(frames),
            tuple(frame_indices),
            tuple(rgb_timestamps_us),
            tuple(depth_timestamps_us),
            tuple(depth_scales_mm),
            self.compression_level,
            self.np,
        )
        self.pending.append((chunk_index, future))

    def finish(self) -> list[_DepthChunkResult]:
        try:
            while self.pending:
                self._collect_one()
        finally:
            self.executor.shutdown(wait=True, cancel_futures=False)
        return [self.completed[index] for index in sorted(self.completed)]

    def abort(self) -> None:
        self.executor.shutdown(wait=True, cancel_futures=True)


def _write_color_jpeg(
    frame: Any,
    path: Path,
    *,
    cv2: Any,
    np: Any,
    ob_format: Any,
) -> str:
    frame_format = frame.get_format()
    bgr = None
    if frame_format == ob_format.MJPG:
        raw_payload = bytes(frame.get_data())
        soi_marker = b"\xff\xd8"
        eoi_marker = b"\xff\xd9"
        soi = raw_payload.find(soi_marker)
        eoi = raw_payload.rfind(eoi_marker)

        if soi >= 0 and eoi >= soi + len(soi_marker):
            # Some playback devices expose the whole fixed-size MJPG buffer,
            # including zero padding after EOI (Gemini 335 is one example).
            # Keep the encoded JPEG bytes losslessly and discard only bytes
            # outside the JPEG marker range.
            payload = raw_payload[soi : eoi + len(eoi_marker)]
            mode = (
                "mjpg_passthrough"
                if soi == 0 and eoi + len(eoi_marker) == len(raw_payload)
                else "mjpg_passthrough_trimmed"
            )
        else:
            # A truncated recording can lose SOI/EOI while its JPEG body is
            # still decodable. Try the original buffer first, then conservative
            # marker repairs. Successful recovery is re-encoded as a canonical
            # JPEG so downstream readers never receive malformed framing.
            candidates = [raw_payload]
            body = raw_payload[soi:] if soi >= 0 else raw_payload.lstrip(b"\x00")
            repaired = body
            if not repaired.startswith(soi_marker):
                repaired = soi_marker + repaired
            if not repaired.endswith(eoi_marker):
                repaired += eoi_marker
            candidates.append(repaired)

            without_padding = body.rstrip(b"\x00")
            repaired_without_padding = without_padding
            if not repaired_without_padding.startswith(soi_marker):
                repaired_without_padding = soi_marker + repaired_without_padding
            if not repaired_without_padding.endswith(eoi_marker):
                repaired_without_padding += eoi_marker
            candidates.append(repaired_without_padding)

            seen: set[bytes] = set()
            for candidate in candidates:
                if not candidate or candidate in seen:
                    continue
                seen.add(candidate)
                decoded = cv2.imdecode(
                    np.frombuffer(candidate, dtype=np.uint8),
                    cv2.IMREAD_COLOR,
                )
                if decoded is not None and decoded.size:
                    bgr = decoded
                    break
            if bgr is None:
                raise RuntimeError(
                    "MJPG 彩色帧缺少 JPEG 标记且无法容错解码"
                )
            mode = "mjpg_marker_recovery_q95"
    else:
        bgr = _color_to_bgr(frame, cv2, np, ob_format)
        if bgr is None:
            raise RuntimeError(f"无法解码对齐后的 RGB 帧：{frame_format}")

    if bgr is not None:
        ok, encoded = cv2.imencode(
            ".jpg",
            _even(bgr),
            [cv2.IMWRITE_JPEG_QUALITY, 95],
        )
        if not ok:
            raise RuntimeError("无法编码对齐后的 RGB JPEG")
        payload = encoded.tobytes()
        if frame_format != ob_format.MJPG:
            mode = "jpeg_q95_fallback"
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_bytes(payload)
    temporary.replace(path)
    return mode


def _sequence_integrity(values: list[int | None], np: Any) -> dict[str, Any]:
    missing_number_count = sum(value is None for value in values)
    numeric = [int(value) for value in values if value is not None]
    if len(numeric) < 2:
        return {
            "observed_count": len(numeric),
            "missing_number_count": missing_number_count,
            "gap_event_count": 0,
            "estimated_missing_frames": 0,
            "duplicate_or_regression_count": 0,
        }
    deltas = np.diff(np.asarray(numeric, dtype=np.int64))
    positive_gaps = deltas[deltas > 1]
    return {
        "observed_count": len(numeric),
        "missing_number_count": missing_number_count,
        "first": numeric[0],
        "last": numeric[-1],
        "gap_event_count": int(np.count_nonzero(deltas > 1)),
        "estimated_missing_frames": int(np.sum(positive_gaps - 1)),
        "duplicate_or_regression_count": int(np.count_nonzero(deltas <= 0)),
    }


def _timestamp_integrity(values: list[int], np: Any) -> dict[str, Any]:
    if len(values) < 2:
        return {
            "count": len(values),
            "non_monotonic_count": 0,
            "span_us": 0,
            "median_interval_us": None,
            "p99_interval_us": None,
            "large_gap_count": 0,
        }
    array = np.asarray(values, dtype=np.int64)
    deltas = np.diff(array)
    positive = deltas[deltas > 0]
    median = float(np.median(positive)) if positive.size else None
    large_gap_count = (
        int(np.count_nonzero(positive > median * 1.5))
        if median is not None
        else 0
    )
    return {
        "count": len(values),
        "first_us": int(array[0]),
        "last_us": int(array[-1]),
        "span_us": int(array[-1] - array[0]),
        "non_monotonic_count": int(np.count_nonzero(deltas <= 0)),
        "median_interval_us": median,
        "p99_interval_us": (
            float(np.percentile(positive, 99)) if positive.size else None
        ),
        "large_gap_count": large_gap_count,
    }


def _write_rgb_video(
    rgb_dir: Path,
    output_path: Path,
    *,
    frame_count: int,
    width: int,
    height: int,
    fps: float,
    encoder: str,
    preset: str,
    pixel_format: str,
    crf: int,
    progress: Callable[[float], None] | None = None,
) -> dict[str, Any]:
    if frame_count <= 0:
        raise ValueError("RGB 视频至少需要一帧")
    first_frame = rgb_dir / "frame_000000.jpg"
    last_frame = rgb_dir / f"frame_{frame_count - 1:06d}.jpg"
    if not first_frame.is_file() or not last_frame.is_file():
        raise RuntimeError("RGB JPEG 序列不完整，无法生成视频")

    target_width = max(2, int(width) - int(width) % 2)
    target_height = max(2, int(height) - int(height) % 2)
    temp_path = output_path.with_name(f".{output_path.stem}.tmp.mp4")
    input_pattern = rgb_dir / "frame_%06d.jpg"
    command = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-framerate",
        f"{fps:.6f}",
        "-start_number",
        "0",
        "-i",
        str(input_pattern),
        "-frames:v",
        str(frame_count),
        "-an",
        "-c:v",
        encoder,
    ]
    if encoder == "mjpeg_copy":
        # RGB JPEG 已经是可直接复用的 MJPEG 帧。避免再次转成 YUV420，
        # 这样生成的视频解码后逐帧等同于 RGB JPEG，不会出现色度彩边。
        command[-1] = "copy"
        command.extend(["-movflags", "+faststart", "-y", str(temp_path)])
    else:
        if encoder.endswith("_nvenc"):
            command.extend(["-preset", preset, "-rc", "vbr", "-cq", "23", "-b:v", "0"])
        elif encoder == "libx264":
            command.extend(["-preset", preset, "-crf", str(crf)])
        command.extend(
            [
                "-vf",
                (
                    f"scale={target_width}:{target_height}:"
                    f"flags=lanczos,format={pixel_format}"
                ),
                "-pix_fmt",
                pixel_format,
                "-movflags",
                "+faststart",
                "-y",
                str(temp_path),
            ]
        )

    command[1:1] = [
        "-progress",
        "pipe:1",
        "-stats_period",
        "0.20",
        "-nostats",
    ]
    started = time.perf_counter()
    process = subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
    )
    assert process.stdout is not None
    for line in process.stdout:
        key, separator, value = line.strip().partition("=")
        if separator and key == "frame" and progress is not None:
            try:
                progress(min(1.0, max(0.0, int(value) / frame_count)))
            except ValueError:
                pass
    stderr = process.stderr.read() if process.stderr is not None else ""
    returncode = process.wait()
    if returncode != 0:
        temp_path.unlink(missing_ok=True)
        raise RuntimeError(
            f"FFmpeg {encoder} 编码失败（exit={returncode}）："
            f"{stderr.strip()}"
        )
    if progress is not None:
        progress(1.0)
    temp_path.replace(output_path)
    return {
        "path": output_path.name,
        "content": "rgb",
        "source": "rgb_jpeg_sequence",
        "encoder": encoder,
        "preset": None if encoder == "mjpeg_copy" else preset,
        "pixel_format": "source_jpeg" if encoder == "mjpeg_copy" else pixel_format,
        "crf": crf if encoder == "libx264" else None,
        "codec": "mjpeg" if encoder == "mjpeg_copy" else None,
        "lossless_from_rgb_jpeg": encoder == "mjpeg_copy",
        "width": target_width,
        "height": target_height,
        "fps": fps,
        "frame_count": frame_count,
        "elapsed_seconds": round(time.perf_counter() - started, 3),
        "file_size_bytes": output_path.stat().st_size,
    }

def extract_bag(
    bag_path: Path,
    output_root: Path,
    options: ExtractOptions | None = None,
    batch_config: BatchConfig | None = None,
    *,
    output_dir_override: Path | None = None,
    progress: ProgressCallback | None = None,
    cancel_event: Any | None = None,
    pause_event: Any | None = None,
) -> dict[str, Any]:
    options = _coerce_options(options)
    bag_path = bag_path.expanduser().resolve()
    output_root = output_root.expanduser().resolve()
    if not bag_path.is_file() or bag_path.suffix.lower() != ".bag":
        raise FileNotFoundError(f"Bag 文件不存在或格式不正确：{bag_path}")
    if options.depth_chunk_frames <= 0:
        raise ValueError("depth_chunk_frames 必须大于 0")
    if not 1 <= options.npz_compression_level <= 9:
        raise ValueError("npz_compression_level 必须在 1..9")
    if options.npz_workers <= 0:
        raise ValueError("npz_workers 必须大于 0")
    if options.npz_max_pending_chunks < options.npz_workers:
        raise ValueError("npz_max_pending_chunks 不能小于 npz_workers")
    if options.playback_rate <= 0:
        raise ValueError("playback_rate 必须大于 0")
    if options.bag_workers <= 0:
        raise ValueError("bag_workers 必须大于 0")
    if options.video_width <= 0 or options.video_height <= 0:
        raise ValueError("RGB 视频尺寸必须大于 0")
    if options.write_rgb_video and not options.write_rgb_images:
        raise ValueError("生成 RGB 视频时必须同时输出 RGB JPEG")
    if options.max_frames is not None and options.max_frames <= 0:
        raise ValueError("max_frames 必须大于 0")

    cv2, np, sdk = _load_runtime()
    # 批处理工作流需要保留现场采集会话的相对目录，避免多个会话中同名
    # camera_*.bag 的导出结果相互覆盖。常规 CLI/GUI 路径仍使用原有规则。
    output_dir = (
        output_dir_override.expanduser().resolve()
        if output_dir_override is not None
        else output_directory_for_bag(bag_path, output_root, batch_config)
    )
    manifest_path = output_dir / "manifest.json"
    if not options.force and manifest_path.exists():
        try:
            with manifest_path.open(encoding="utf-8") as _manifest_fh:
                _prev_manifest = json.load(_manifest_fh)
        except (OSError, ValueError):
            _prev_manifest = None
        if (
            _prev_manifest is not None
            and _prev_manifest.get("status") == "succeeded"
            and int(_prev_manifest.get("matched_frames") or 0) > 0
            and _prev_manifest.get("input_bag") == str(bag_path)
            and (
                _prev_manifest.get("source_bag_size_bytes") is None
                or int(_prev_manifest["source_bag_size_bytes"])
                == bag_path.stat().st_size
            )
        ):
            if progress is not None:
                progress(
                    f"跳过已成功：{bag_path.name}"
                    f"（{_prev_manifest.get('matched_frames')} 帧，未重算）",
                    None,
                )
            return {**_prev_manifest, "skipped": True}
    rgb_dir = output_dir / "rgb"
    depth_dir = output_dir / "depth"
    output_dir.mkdir(parents=True, exist_ok=True)
    for directory in (rgb_dir, depth_dir):
        if directory.exists():
            for child in directory.iterdir():
                if child.is_file() or child.is_symlink():
                    child.unlink()
        directory.mkdir(parents=True, exist_ok=True)
    (output_dir / "imu.csv").unlink(missing_ok=True)
    for legacy_name in (
        "depth_preview.mp4",
        "rgb.mp4",
        "rgb_depth_overlay.mp4",
        "color_to_depth_rgb.mp4",
        "color_to_depth_depth_preview.mp4",
        "color_to_depth_overlay.mp4",
    ):
        (output_dir / legacy_name).unlink(missing_ok=True)

    intrinsics_path = find_intrinsics_file(bag_path)
    calibration_data, calibration = inspect_intrinsics(intrinsics_path)
    calibration_output_path = output_dir / "camera_intrinsics.json"
    if calibration_data is not None:
        _write_json_atomic(calibration_output_path, calibration_data)

    status_lock = threading.Lock()
    playback_status: Any | None = None
    pipeline = None
    playback = None
    match_file = None
    chunk_writer: _AsyncDepthChunkWriter | None = None
    chunk_writer_finished = False
    started_at = time.time()
    extraction_started = time.perf_counter()
    extraction_seconds = 0.0
    video_metadata: dict[str, Any] | None = None
    imu_metadata: dict[str, Any] | None = None
    duration_ms = 0
    frame_count = 0
    rejected_count = 0
    empty_polls = 0
    chunk_index = 0
    depth_frames: list[Any] = []
    depth_frame_indices: list[int] = []
    chunk_rgb_timestamps: list[int] = []
    chunk_depth_timestamps: list[int] = []
    chunk_depth_scales: list[float] = []
    chunk_results: list[_DepthChunkResult] = []
    deltas_us: list[int] = []
    depth_scale_values: list[float] = []
    color_frame_numbers: list[int | None] = []
    depth_frame_numbers: list[int | None] = []
    rgb_timestamps_us: list[int] = []
    depth_timestamps_us: list[int] = []
    rgb_write_modes: set[str] = set()
    rgb_size: tuple[int, int] | None = None
    source_depth_size: tuple[int, int] | None = None
    aligned_depth_size: tuple[int, int] | None = None
    source_fps = float(options.default_fps)
    calibration_extracted = False

    def report(message: str, fraction: float | None = None) -> None:
        if progress is not None:
            progress(message, fraction)

    raw_weights = {
        "rgbd": 0.48,
        "imu": 0.47 if options.write_imu else 0.0,
        "video": 0.05 if options.write_rgb_video else 0.0,
    }
    weight_total = sum(raw_weights.values())
    rgbd_end = raw_weights["rgbd"] / weight_total
    imu_start = rgbd_end
    imu_end = imu_start + raw_weights["imu"] / weight_total
    video_start = imu_end

    def on_status(status: Any) -> None:
        nonlocal playback_status
        with status_lock:
            playback_status = status

    def submit_depth_chunk() -> None:
        nonlocal chunk_index
        nonlocal depth_frames
        nonlocal depth_frame_indices
        nonlocal chunk_rgb_timestamps
        nonlocal chunk_depth_timestamps
        nonlocal chunk_depth_scales
        if not depth_frames:
            return
        assert chunk_writer is not None
        chunk_writer.submit(
            chunk_index,
            depth_frames,
            depth_frame_indices,
            chunk_rgb_timestamps,
            chunk_depth_timestamps,
            chunk_depth_scales,
            pause_playback=playback.pause if playback is not None else None,
            resume_playback=playback.resume if playback is not None else None,
        )
        chunk_index += 1
        depth_frames = []
        depth_frame_indices = []
        chunk_rgb_timestamps = []
        chunk_depth_timestamps = []
        chunk_depth_scales = []

    manifest_path = output_dir / "manifest.json"
    matches_path = output_dir / "rgb_depth_matches.csv"
    try:
        playback = sdk["PlaybackDevice"](str(bag_path))
        playback.set_playback_rate(float(options.playback_rate))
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
        align_filter = sdk["AlignFilter"](sdk["OBStreamType"].COLOR_STREAM)
        chunk_writer = _AsyncDepthChunkWriter(
            depth_dir,
            compression_level=options.npz_compression_level,
            workers=options.npz_workers,
            max_pending_chunks=options.npz_max_pending_chunks,
            np=np,
        )

        match_file = matches_path.open("w", encoding="utf-8", newline="")
        match_writer = csv.DictWriter(
            match_file,
            fieldnames=[
                "frame_index",
                "rgb_file",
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
        report(
            f"开始 D2C 解析 {bag_path.name}（{options.playback_rate:g}×）",
            0.0,
        )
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
                    raise RuntimeError(
                        "等待 RGB-D frameset 超时：SDK 未能从该 bag 解码出任何 RGB-D 帧"
                        "（playback 处于 PLAYING 但连续约 10s 无帧输出）。"
                        "通常意味着 bag 索引区损坏或 COLOR/DEPTH 流不完整，"
                        "请核查录制文件本身（必要时重新录制/导出）。"
                    )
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
                    _write_json_atomic(
                        calibration_output_path,
                        calibration_data,
                    )
                    calibration = _inspect_calibration_data(
                        calibration_data,
                        str(calibration_output_path),
                    )
                    calibration["method"] = "Pipeline.get_camera_param"
                    calibration_extracted = True
                    report(
                        "已从 Bag/SDK 提取完整相机内参与 Depth-to-Color 外参",
                        None,
                    )
                except Exception as exc:
                    raise RuntimeError(
                        f"D2C 需要完整相机标定，但 SDK 提取失败：{exc}"
                    ) from exc

            aligned_result = align_filter.process(frames)
            if aligned_result is None:
                raise RuntimeError("AlignFilter 未返回对齐 FrameSet")
            aligned_frames = aligned_result.as_frame_set()
            aligned_color = aligned_frames.get_color_frame()
            aligned_depth = aligned_frames.get_depth_frame()
            if aligned_color is None or aligned_depth is None:
                raise RuntimeError("AlignFilter 输出缺少 Color 或 Depth 帧")

            current_rgb_size = (
                int(aligned_color.get_width()),
                int(aligned_color.get_height()),
            )
            current_depth_size = (
                int(aligned_depth.get_width()),
                int(aligned_depth.get_height()),
            )
            if current_rgb_size != current_depth_size:
                raise RuntimeError(
                    "D2C AlignFilter 输出尺寸不一致："
                    f"Color={current_rgb_size[0]}x{current_rgb_size[1]}，"
                    f"Depth={current_depth_size[0]}x{current_depth_size[1]}"
                )
            if rgb_size is None:
                rgb_size = current_rgb_size
                aligned_depth_size = current_depth_size
                source_depth_size = (
                    int(depth.get_width()),
                    int(depth.get_height()),
                )
                source_fps = _frame_fps(aligned_depth, options.default_fps)
            elif rgb_size != current_rgb_size:
                raise RuntimeError(
                    f"RGB 输出尺寸发生变化：{rgb_size} -> {current_rgb_size}"
                )

            aligned_depth_raw = np.frombuffer(
                aligned_depth.get_data(),
                dtype=np.uint16,
            ).reshape(
                (
                    aligned_depth.get_height(),
                    aligned_depth.get_width(),
                )
            ).copy()
            depth_scale = float(aligned_depth.get_depth_scale())
            rgb_ts = _timestamp_us(color)
            depth_ts = _timestamp_us(depth)
            delta_us = depth_ts - rgb_ts
            match_status = (
                "matched"
                if abs(delta_us) <= options.max_match_delta_ms * 1000.0
                else "delta_exceeded"
            )
            rgb_frame_number = _frame_number(color)
            depth_frame_number = _frame_number(depth)
            rgb_name = f"frame_{frame_count:06d}.jpg"
            if options.write_rgb_images:
                rgb_write_modes.add(
                    _write_color_jpeg(
                        aligned_color,
                        rgb_dir / rgb_name,
                        cv2=cv2,
                        np=np,
                        ob_format=sdk["OBFormat"],
                    )
                )

            current_chunk_name = f"aligned_depth_{chunk_index:05d}.npz"
            current_chunk_offset = len(depth_frames)
            depth_frames.append(aligned_depth_raw)
            depth_frame_indices.append(frame_count)
            chunk_rgb_timestamps.append(rgb_ts)
            chunk_depth_timestamps.append(depth_ts)
            chunk_depth_scales.append(depth_scale)

            match_writer.writerow(
                {
                    "frame_index": frame_count,
                    "rgb_file": f"rgb/{rgb_name}" if options.write_rgb_images else "",
                    "rgb_frame_number": rgb_frame_number,
                    "depth_frame_number": depth_frame_number,
                    "rgb_timestamp_us": rgb_ts,
                    "depth_timestamp_us": depth_ts,
                    "delta_us": delta_us,
                    "rgb_system_timestamp_us": _system_timestamp_us(color),
                    "depth_system_timestamp_us": _system_timestamp_us(depth),
                    "depth_scale_mm": depth_scale,
                    "match_status": match_status,
                    "depth_chunk": current_chunk_name,
                    "depth_chunk_offset": current_chunk_offset,
                }
            )

            deltas_us.append(delta_us)
            depth_scale_values.append(depth_scale)
            color_frame_numbers.append(rgb_frame_number)
            depth_frame_numbers.append(depth_frame_number)
            rgb_timestamps_us.append(rgb_ts)
            depth_timestamps_us.append(depth_ts)
            frame_count += 1

            if len(depth_frames) >= options.depth_chunk_frames:
                submit_depth_chunk()

            if options.max_frames is not None and frame_count >= options.max_frames:
                report(f"已达到调试帧数上限：{options.max_frames}", None)
                break

            if frame_count % 30 == 0:
                try:
                    position_ms = max(0, int(playback.get_position()))
                except Exception:
                    position_ms = 0
                fraction = (
                    min(1.0, position_ms / duration_ms)
                    if duration_ms
                    else None
                )
                report(
                    f"{bag_path.name}: {frame_count} 对 D2C RGB-D 帧",
                    (
                        rgbd_end * fraction
                        if fraction is not None
                        else None
                    ),
                )

        submit_depth_chunk()
        if pipeline is not None:
            pipeline.stop()
            pipeline = None
        extraction_seconds = time.perf_counter() - extraction_started
        chunk_results = chunk_writer.finish()
        chunk_writer_finished = True
        if match_file is not None:
            match_file.close()
            match_file = None

        if frame_count == 0:
            raise RuntimeError("没有提取到匹配的 D2C RGB-D 帧")

        report("RGB-D 提取阶段完成", rgbd_end)

        if options.write_imu:
            report("正在独立回放 Bag 导出完整 IMU", imu_start)
            imu_metadata = _export_main_task_imu(
                bag_path,
                output_dir,
                options,
                progress=progress,
                progress_end=imu_end,
                cancel_event=cancel_event,
                pause_event=pause_event,
            )

        if options.write_rgb_video:
            report("正在生成独立 RGB 视频", video_start)
            video_metadata = _write_rgb_video(
                rgb_dir,
                output_dir / "rgb.mp4",
                frame_count=frame_count,
                width=options.video_width,
                height=options.video_height,
                fps=source_fps,
                encoder=options.video_encoder,
                preset=options.video_preset,
                pixel_format=options.video_pixel_format,
                crf=options.video_crf,
                progress=(
                    lambda fraction: report(
                        f"正在生成 RGB 视频：{fraction * 100:.1f}%",
                        video_start + (1.0 - video_start) * fraction,
                    )
                ),
            )
    except Exception as exc:
        if pipeline is not None:
            try:
                pipeline.stop()
            except Exception:
                pass
            pipeline = None
        if match_file is not None:
            match_file.close()
            match_file = None
        if chunk_writer is not None and not chunk_writer_finished:
            try:
                chunk_writer.abort()
            except Exception:
                pass
        failure = {
            "schema": "robot_data.rgbd_extract.v2",
            "status": (
                "cancelled"
                if isinstance(exc, InterruptedError)
                else "failed"
            ),
            "input_bag": str(bag_path),
            "output_dir": str(output_dir),
            "elapsed_seconds": round(time.time() - started_at, 3),
            "matched_frames": frame_count,
            "error": str(exc),
            "options": asdict(options),
        }
        _write_json_atomic(manifest_path, failure)
        raise

    delta_array = np.asarray(deltas_us, dtype=np.int64)
    abs_delta = np.abs(delta_array)
    rgb_integrity = _sequence_integrity(color_frame_numbers, np)
    depth_integrity = _sequence_integrity(depth_frame_numbers, np)
    rgb_time_integrity = _timestamp_integrity(rgb_timestamps_us, np)
    depth_time_integrity = _timestamp_integrity(depth_timestamps_us, np)
    no_detected_gaps = (
        rgb_integrity["gap_event_count"] == 0
        and rgb_integrity["duplicate_or_regression_count"] == 0
        and depth_integrity["gap_event_count"] == 0
        and depth_integrity["duplicate_or_regression_count"] == 0
        and rgb_time_integrity["non_monotonic_count"] == 0
        and depth_time_integrity["non_monotonic_count"] == 0
    )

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
            },
        }
        batch_info["metadata_tags"] = {
            key: value
            for key, value in batch_info["metadata_tags"].items()
            if value
        }

    elapsed_seconds = time.time() - started_at
    chunk_names = [result.name for result in chunk_results]
    manifest = {
        "schema": "robot_data.rgbd_extract.v2",
        "status": "succeeded",
        "input_bag": str(bag_path),
        "output_dir": str(output_dir),
        "duration_ms": duration_ms,
        "elapsed_seconds": round(elapsed_seconds, 3),
        "matched_frames": frame_count,
        "source_bag_size_bytes": bag_path.stat().st_size,
        "rejected_framesets": rejected_count,
        "rgb_size": list(rgb_size) if rgb_size else None,
        "source_depth_size": (
            list(source_depth_size)
            if source_depth_size
            else None
        ),
        "aligned_depth_size": (
            list(aligned_depth_size)
            if aligned_depth_size
            else None
        ),
        "depth_chunks": chunk_names,
        "depth_scale_mm_min": (
            min(depth_scale_values)
            if depth_scale_values
            else None
        ),
        "depth_scale_mm_max": (
            max(depth_scale_values)
            if depth_scale_values
            else None
        ),
        "match_delta_us": {
            "median": float(np.median(abs_delta)),
            "p95": float(np.percentile(abs_delta, 95)),
            "p99": float(np.percentile(abs_delta, 99)),
            "max": int(abs_delta.max()),
            "exceeded_count": int(
                np.count_nonzero(
                    abs_delta
                    > options.max_match_delta_ms * 1000.0
                )
            ),
        },
        "frame_integrity": {
            "status": (
                "no_detected_gaps"
                if no_detected_gaps
                else "gaps_or_regressions_detected"
            ),
            "rgb_frame_numbers": rgb_integrity,
            "depth_frame_numbers": depth_integrity,
            "rgb_timestamps": rgb_time_integrity,
            "depth_timestamps": depth_time_integrity,
        },
        "outputs": {
            "matches_csv": matches_path.name,
            "rgb_directory": "rgb" if options.write_rgb_images else None,
            "aligned_depth_directory": "depth",
            "rgb_video": (
                "rgb.mp4"
                if video_metadata is not None
                else None
            ),
            "imu_csv": (
                imu_metadata["path"]
                if imu_metadata is not None
                else None
            ),
        },
        "rgb_storage": {
            "format": "JPEG",
            "write_modes": sorted(rgb_write_modes),
            "additional_loss_for_mjpg_passthrough": False,
        },
        "aligned_depth_storage": {
            "format": "NPZ",
            "array_key": "depth_raw",
            "dtype": "uint16",
            "coordinate_grid": "color",
            "compression": "zip_deflate",
            "compression_level": options.npz_compression_level,
            "chunk_frames": options.depth_chunk_frames,
            "worker_threads": options.npz_workers,
            "chunks": [
                {
                    "name": result.name,
                    "frame_count": result.frame_count,
                    "file_size_bytes": result.file_size_bytes,
                    "compression_seconds": round(
                        result.elapsed_seconds,
                        3,
                    ),
                }
                for result in chunk_results
            ],
        },
        "rgb_video": video_metadata,
        "imu": imu_metadata,
        "options": asdict(options),
        "calibration": calibration,
        "spatial_alignment": {
            "status": "succeeded",
            "method": "Orbbec AlignFilter",
            "target_stream": "color",
            "aligned_rgb_size": (
                list(rgb_size)
                if rgb_size
                else None
            ),
            "aligned_depth_size": (
                list(aligned_depth_size)
                if aligned_depth_size
                else None
            ),
        },
        "performance": {
            "playback_rate": options.playback_rate,
            "extraction_seconds": round(extraction_seconds, 3),
            "rgb_video_seconds": (
                video_metadata["elapsed_seconds"]
                if video_metadata is not None
                else 0.0
            ),
            "imu_seconds": (
                imu_metadata["elapsed_seconds"]
                if imu_metadata is not None
                else 0.0
            ),
            "total_seconds": round(elapsed_seconds, 3),
            "effective_frames_per_second": round(
                frame_count / elapsed_seconds,
                3,
            ),
            "npz_compression_cpu_seconds": round(
                sum(result.elapsed_seconds for result in chunk_results),
                3,
            ),
            "npz_backpressure_count": (
                chunk_writer.backpressure_count
                if chunk_writer is not None
                else 0
            ),
            "bag_workers": options.bag_workers,
        },
        "visualization": {
            "type": "rgb_video",
            "overlay": False,
        },
    }
    if batch_info:
        manifest["batch_info"] = batch_info
    _write_json_atomic(manifest_path, manifest)
    imu_summary = ""
    if imu_metadata is not None:
        imu_rows = imu_metadata["accel"]["count"] + imu_metadata["gyro"]["count"]
        imu_summary = f"，{imu_rows} 条 IMU"
    report(
        f"完成：{bag_path.name}，共 {frame_count} 对 D2C RGB-D 帧{imu_summary}",
        1.0,
    )
    return manifest


def _extract_bag_process(
    bag_path: str,
    output_root: str,
    options: ExtractOptions,
    batch_config: BatchConfig | None,
    cancel_event: Any,
    pause_event: Any,
    output_dir_override: str | None = None,
) -> dict[str, Any]:
    return extract_bag(
        Path(bag_path),
        Path(output_root),
        options,
        batch_config=batch_config,
        output_dir_override=(Path(output_dir_override) if output_dir_override else None),
        cancel_event=cancel_event,
        pause_event=pause_event,
    )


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
    raw_data_output: bool = False,
) -> list[dict[str, Any]]:
    options = _coerce_options(options)
    bags = [Path(path) for path in bag_paths]
    if not bags:
        return []

    output_overrides = (
        [raw_data_directory_for_bag(path) for path in bags]
        if raw_data_output
        else [None] * len(bags)
    )
    if raw_data_output:
        duplicate_targets = {
            str(path)
            for path in output_overrides
            if path is not None and sum(candidate == path for candidate in output_overrides) > 1
        }
        if duplicate_targets:
            formatted = "、".join(sorted(duplicate_targets))
            raise ValueError(
                "raw_data 输出模式要求每个 Bag 使用独立的 raw_data 目录："
                f"{formatted}"
            )

    worker_count = min(options.bag_workers, len(bags))

    if worker_count == 1:
        results: list[dict[str, Any]] = []
        for bag_path, output_dir_override in zip(bags, output_overrides, strict=True):
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("用户停止任务")
            manifest = extract_bag(
                bag_path,
                output_root,
                options,
                batch_config=batch_config,
                progress=progress,
                output_dir_override=output_dir_override,
                cancel_event=cancel_event,
                pause_event=pause_event,
            )
            results.append(manifest)
            if bag_completed is not None:
                bag_completed(bag_path, manifest)
        return results

    if cancel_event is not None and cancel_event.is_set():
        raise InterruptedError("用户停止任务")

    context = multiprocessing.get_context("spawn")
    ordered_results: list[dict[str, Any] | None] = [None] * len(bags)
    completed_count = 0
    with context.Manager() as manager:
        shared_cancel = manager.Event()
        shared_pause = manager.Event()
        with ProcessPoolExecutor(
            max_workers=worker_count,
            mp_context=context,
        ) as executor:
            future_map = {
                executor.submit(
                    _extract_bag_process,
                    str(bag_path),
                    str(output_root),
                    options,
                    batch_config,
                    shared_cancel,
                    shared_pause,
                    str(output_dir_override) if output_dir_override is not None else None,
                ): (index, bag_path)
                for index, (bag_path, output_dir_override) in enumerate(
                    zip(bags, output_overrides, strict=True)
                )
            }
            pending = set(future_map)
            if progress is not None:
                progress(
                    f"已启动 {worker_count} 个 Bag 处理进程",
                    0.0,
                )
            first_error: BaseException | None = None
            while pending:
                if cancel_event is not None and cancel_event.is_set():
                    shared_cancel.set()
                if pause_event is not None and pause_event.is_set():
                    shared_pause.set()
                else:
                    shared_pause.clear()

                done, pending = wait(
                    pending,
                    timeout=0.1,
                    return_when=FIRST_COMPLETED,
                )
                for future in done:
                    index, bag_path = future_map[future]
                    try:
                        manifest = future.result()
                    except BaseException as exc:
                        if first_error is None:
                            first_error = exc
                        shared_cancel.set()
                    else:
                        ordered_results[index] = manifest
                        completed_count += 1
                        if bag_completed is not None:
                            bag_completed(bag_path, manifest)
                        if progress is not None:
                            progress(
                                f"已完成 {completed_count}/{len(bags)}：{bag_path.name}",
                                completed_count / len(bags),
                            )
                if first_error is not None:
                    for future in pending:
                        future.cancel()
                    break

            if first_error is not None:
                shared_cancel.set()
                if isinstance(first_error, InterruptedError):
                    raise InterruptedError("用户停止任务") from first_error
                raise RuntimeError(str(first_error)) from first_error
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("用户停止任务")

    return [
        result
        for result in ordered_results
        if result is not None
    ]
