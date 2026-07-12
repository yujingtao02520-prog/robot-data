#!/usr/bin/env python3
from __future__ import annotations

import argparse
import sys
import threading
from pathlib import Path
from typing import Any, Callable

try:
    from .runtime import add_local_sdk_to_path
except ImportError:  # Support ``python converter.py`` from this directory.
    from runtime import add_local_sdk_to_path


DEFAULT_FPS = 30.0
EMPTY_POLL_LIMIT = 50
WAIT_TIMEOUT_MS = 100
MIN_DEPTH_MM = 20.0
MAX_DEPTH_MM = 5000.0
PROGRESS_INTERVAL_FRAMES = 30


def frame_to_bgr_image(frame: Any, cv2: Any, np: Any, ob_format: Any) -> Any | None:
    width, height = frame.get_width(), frame.get_height()
    data = np.asanyarray(frame.get_data())
    color_format = frame.get_format()

    if color_format == ob_format.RGB:
        return cv2.cvtColor(np.resize(data, (height, width, 3)), cv2.COLOR_RGB2BGR)
    if color_format == ob_format.BGR:
        return np.resize(data, (height, width, 3)).copy()
    if color_format == ob_format.YUYV:
        return cv2.cvtColor(np.resize(data, (height, width, 2)), cv2.COLOR_YUV2BGR_YUYV)
    if color_format == ob_format.UYVY:
        return cv2.cvtColor(np.resize(data, (height, width, 2)), cv2.COLOR_YUV2BGR_UYVY)
    if color_format == ob_format.MJPG:
        return cv2.imdecode(data, cv2.IMREAD_COLOR)
    if color_format == ob_format.I420:
        return cv2.cvtColor(data.reshape((height * 3 // 2, width)), cv2.COLOR_YUV2BGR_I420)
    if color_format == ob_format.NV12:
        return cv2.cvtColor(data.reshape((height * 3 // 2, width)), cv2.COLOR_YUV2BGR_NV12)
    if color_format == ob_format.NV21:
        return cv2.cvtColor(data.reshape((height * 3 // 2, width)), cv2.COLOR_YUV2BGR_NV21)
    return None


def depth_frame_to_mm(frame: Any, np: Any) -> Any:
    depth = np.frombuffer(frame.get_data(), dtype=np.uint16).reshape(
        (frame.get_height(), frame.get_width())
    )
    return depth.astype(np.float32) * float(frame.get_depth_scale())


def depth_to_color_image(
    depth_mm: Any,
    cv2: Any,
    np: Any,
    *,
    min_depth_mm: float = MIN_DEPTH_MM,
    max_depth_mm: float = MAX_DEPTH_MM,
) -> Any:
    valid = (depth_mm >= min_depth_mm) & (depth_mm <= max_depth_mm)
    normalized = np.clip(
        (depth_mm - min_depth_mm) / (max_depth_mm - min_depth_mm), 0.0, 1.0
    )
    color_index = (normalized * 255.0).astype(np.uint8)
    colored = cv2.applyColorMap(color_index, cv2.COLORMAP_JET)
    colored[~valid] = 0
    return colored


def depth_to_3d_image(
    depth_mm: Any,
    cv2: Any,
    np: Any,
    *,
    min_depth_mm: float = MIN_DEPTH_MM,
    max_depth_mm: float = MAX_DEPTH_MM,
) -> Any:
    valid = (depth_mm >= min_depth_mm) & (depth_mm <= max_depth_mm)
    normalized = np.clip(
        (depth_mm - min_depth_mm) / (max_depth_mm - min_depth_mm), 0.0, 1.0
    )
    depth_8bit = (np.power(normalized, 0.8) * 255.0).astype(np.uint8)
    grad_x = cv2.Scharr(depth_8bit, cv2.CV_32F, 1, 0)
    grad_y = cv2.Scharr(depth_8bit, cv2.CV_32F, 0, 1)
    magnitude = cv2.magnitude(grad_x, grad_y) + 1.0
    lighting = -0.707 * (grad_x + grad_y) / magnitude
    lighting = lighting * 0.15 + 0.85
    np.clip(lighting, 0.7, 1.0, out=lighting)
    colored = cv2.applyColorMap(depth_8bit, cv2.COLORMAP_JET)
    rendered = (colored * lighting[..., np.newaxis]).astype(np.uint8)
    rendered[~valid] = 0
    return rendered


def mono_frame_to_bgr_image(frame: Any, cv2: Any, np: Any, ob_format: Any) -> Any | None:
    width, height = frame.get_width(), frame.get_height()
    data = np.frombuffer(frame.get_data(), dtype=np.uint8)
    frame_format = frame.get_format()

    if frame_format in (ob_format.Y8, ob_format.GRAY) and data.size == width * height:
        gray = data.reshape((height, width)).copy()
    elif data.size == width * height * 2:
        mono16 = np.frombuffer(frame.get_data(), dtype=np.uint16).reshape((height, width))
        min_value = float(mono16.min())
        max_value = float(mono16.max())
        if max_value <= min_value:
            gray = np.zeros((height, width), dtype=np.uint8)
        else:
            gray = ((mono16.astype(np.float32) - min_value) * (255.0 / (max_value - min_value))).astype(
                np.uint8
            )
    elif data.size == width * height:
        gray = data.reshape((height, width)).copy()
    else:
        bgr = frame_to_bgr_image(frame, cv2, np, ob_format)
        return bgr
    return cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)


def frame_fps(frame: Any) -> float | None:
    try:
        profile = frame.get_stream_profile()
        if not profile.is_video_stream_profile():
            return None
        fps = float(profile.as_video_stream_profile().get_fps())
        return fps if fps > 0 else None
    except Exception:
        return None


def even_size(image: Any) -> Any:
    height, width = image.shape[:2]
    return image[: height - height % 2, : width - width % 2]


def load_runtime():
    add_local_sdk_to_path()
    import cv2
    import numpy as np
    from pyorbbecsdk import Config, OBFormat, OBPlaybackStatus, OBSensorType, Pipeline
    from pyorbbecsdk import PlaybackDevice

    return cv2, np, {
        "Config": Config,
        "OBFormat": OBFormat,
        "OBPlaybackStatus": OBPlaybackStatus,
        "OBSensorType": OBSensorType,
        "Pipeline": Pipeline,
        "PlaybackDevice": PlaybackDevice,
    }


def export_stream(
    bag_path: Path,
    output_path: Path,
    sensor_type: Any,
    get_frame: Callable[[Any], Any],
    image_from_frame: Callable[[Any], Any | None],
    *,
    stream_name: str,
    default_fps: float,
    cv2: Any,
    sdk: dict[str, Any],
    progress: Callable[[str], None] | None = None,
) -> int:
    playback_status: Any | None = None
    playback_status_lock = threading.Lock()
    writer = None
    pipeline = None
    target_size: tuple[int, int] | None = None
    count = 0
    empty_polls = 0

    def on_playback_status_changed(status: Any) -> None:
        nonlocal playback_status
        with playback_status_lock:
            playback_status = status

    try:
        playback = sdk["PlaybackDevice"](str(bag_path))
        duration = max(0, int(playback.get_duration()))
        playback.set_playback_status_change_callback(on_playback_status_changed)
        pipeline = sdk["Pipeline"](playback)
        config = sdk["Config"]()
        config.enable_stream(sensor_type)
        pipeline.start(config)

        while True:
            frames = pipeline.wait_for_frames(WAIT_TIMEOUT_MS)
            if frames is None:
                with playback_status_lock:
                    stopped = playback_status == sdk["OBPlaybackStatus"].STOPPED
                if stopped:
                    break
                empty_polls += 1
                if empty_polls >= EMPTY_POLL_LIMIT:
                    if count:
                        break
                    raise RuntimeError(f"等待 {stream_name} 帧超时")
                continue

            frame = get_frame(frames)
            if frame is None:
                empty_polls += 1
                if empty_polls >= EMPTY_POLL_LIMIT:
                    if count:
                        break
                    raise RuntimeError(f"未找到 {stream_name} 帧")
                continue
            empty_polls = 0

            image = image_from_frame(frame)
            if image is None:
                raise RuntimeError(f"不支持的 {stream_name} 帧格式：{frame.get_format()}")
            image = even_size(image)
            height, width = image.shape[:2]
            if width <= 0 or height <= 0:
                raise RuntimeError(f"{stream_name} 帧尺寸无效")

            if writer is None:
                fps = frame_fps(frame) or default_fps
                output_path.parent.mkdir(parents=True, exist_ok=True)
                writer = cv2.VideoWriter(
                    str(output_path),
                    cv2.VideoWriter_fourcc(*"mp4v"),
                    fps,
                    (width, height),
                )
                if not writer.isOpened():
                    raise RuntimeError(f"无法打开 MP4 写入器：{output_path}")
                target_size = (width, height)
            elif target_size is not None and (width, height) != target_size:
                image = cv2.resize(image, target_size)

            writer.write(image)
            count += 1
            if progress is not None and count % PROGRESS_INTERVAL_FRAMES == 0:
                try:
                    position = max(0, int(playback.get_position()))
                except Exception:
                    position = 0
                if duration > 0 and position > 0:
                    percent = min(100.0, position * 100.0 / duration)
                    progress(f"正在转换 {stream_name}: {count} 帧，{percent:.1f}%")
                else:
                    progress(f"正在转换 {stream_name}: {count} 帧")
    finally:
        if writer is not None:
            writer.release()
        if pipeline is not None:
            try:
                pipeline.stop()
            except Exception:
                pass

    if count == 0:
        raise RuntimeError(f"未找到 {stream_name} 帧")
    if progress is not None:
        progress(f"{stream_name} 转换完成：{count} 帧")
    return count


def export_bag_to_mp4(
    bag_path: Path,
    output_dir: Path | None = None,
    *,
    export_rgb: bool = True,
    export_depth: bool = True,
    export_left_ir: bool = False,
    export_right_ir: bool = False,
    depth_render_mode: str = "2d",
    min_depth_mm: float = MIN_DEPTH_MM,
    max_depth_mm: float = MAX_DEPTH_MM,
    fps: float = DEFAULT_FPS,
    progress: Callable[[str], None] | None = None,
) -> dict[str, tuple[Path, int]]:
    bag_path = bag_path.expanduser().resolve()
    if not bag_path.is_file():
        raise FileNotFoundError(f"Bag 文件不存在：{bag_path}")
    if min_depth_mm < 0 or max_depth_mm <= min_depth_mm:
        raise ValueError("max_depth_mm 必须大于 min_depth_mm，且 min_depth_mm 不能小于 0。")
    if fps <= 0:
        raise ValueError("fps 必须大于 0。")
    if not any((export_rgb, export_depth, export_left_ir, export_right_ir)):
        raise ValueError("请至少选择一种 MP4 导出内容。")
    normalized_depth_mode = str(depth_render_mode).strip().lower()
    if normalized_depth_mode not in {"2d", "3d"}:
        raise ValueError("depth_render_mode 必须是 2d 或 3d。")

    cv2, np, sdk = load_runtime()
    output_dir = (output_dir or bag_path.parent).expanduser().resolve()
    output_stem = bag_path.stem
    sensor_type = sdk["OBSensorType"]
    ob_format = sdk["OBFormat"]
    depth_image_from_frame = (
        (
            lambda frame: depth_to_3d_image(
                depth_frame_to_mm(frame, np),
                cv2,
                np,
                min_depth_mm=min_depth_mm,
                max_depth_mm=max_depth_mm,
            )
        )
        if normalized_depth_mode == "3d"
        else (
            lambda frame: depth_to_color_image(
                depth_frame_to_mm(frame, np),
                cv2,
                np,
                min_depth_mm=min_depth_mm,
                max_depth_mm=max_depth_mm,
            )
        )
    )

    all_exports = (
        (
            "rgb",
            output_dir / f"{output_stem}_rgb.mp4",
            sensor_type.COLOR_SENSOR,
            lambda frames: frames.get_color_frame(),
            lambda frame: frame_to_bgr_image(frame, cv2, np, ob_format),
        ),
        (
            "depth",
            output_dir / f"{output_stem}_depth.mp4",
            sensor_type.DEPTH_SENSOR,
            lambda frames: frames.get_depth_frame(),
            depth_image_from_frame,
        ),
        (
            "left_ir",
            output_dir / f"{output_stem}_left_ir.mp4",
            sensor_type.LEFT_IR_SENSOR,
            lambda frames: frames.get_left_ir_frame(),
            lambda frame: mono_frame_to_bgr_image(frame, cv2, np, ob_format),
        ),
        (
            "right_ir",
            output_dir / f"{output_stem}_right_ir.mp4",
            sensor_type.RIGHT_IR_SENSOR,
            lambda frames: frames.get_right_ir_frame(),
            lambda frame: mono_frame_to_bgr_image(frame, cv2, np, ob_format),
        ),
    )
    exports = [
        item
        for item in all_exports
        if (item[0] == "rgb" and export_rgb)
        or (item[0] == "depth" and export_depth)
        or (item[0] == "left_ir" and export_left_ir)
        or (item[0] == "right_ir" and export_right_ir)
    ]

    results: dict[str, tuple[Path, int]] = {}
    errors: list[str] = []
    for stream_name, output_path, sensor, get_frame, image_from_frame in exports:
        try:
            if progress is not None:
                progress(f"正在转换 {stream_name}: {output_path.name}")
            frame_count = export_stream(
                bag_path,
                output_path,
                sensor,
                get_frame,
                image_from_frame,
                stream_name=stream_name,
                default_fps=fps,
                cv2=cv2,
                sdk=sdk,
                progress=progress,
            )
            results[stream_name] = (output_path, frame_count)
        except Exception as exc:
            errors.append(f"{stream_name}: {exc}")

    if not results:
        selected = " 和 ".join(stream_name for stream_name, *_ in exports)
        raise RuntimeError(f"{selected} 转换失败：" + "; ".join(errors))
    if progress is not None and errors:
        progress("部分转换失败：" + "; ".join(errors))
    return results


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="将 Orbbec .bag 导出为 RGB 和 Depth MP4。")
    parser.add_argument("bag_path", type=Path, help="输入 Orbbec .bag 文件")
    parser.add_argument("--output-dir", type=Path, default=None, help="输出目录，默认与 .bag 同目录")
    parser.add_argument("--min-depth-mm", type=float, default=MIN_DEPTH_MM, help="深度近端，默认 20")
    parser.add_argument("--max-depth-mm", type=float, default=MAX_DEPTH_MM, help="深度远端，默认 5000")
    parser.add_argument("--fps", type=float, default=DEFAULT_FPS, help="缺省 FPS，默认 30")
    parser.add_argument("--rgb", action="store_true", help="只导出 RGB MP4")
    parser.add_argument("--depth", action="store_true", help="只导出 Depth MP4")
    parser.add_argument("--left-ir", action="store_true", help="只导出 Left IR MP4")
    parser.add_argument("--right-ir", action="store_true", help="只导出 Right IR MP4")
    parser.add_argument(
        "--depth-render",
        choices=("2d", "3d"),
        default="2d",
        help="Depth MP4 渲染方式，默认 2d",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    try:
        selected = any((args.rgb, args.depth, args.left_ir, args.right_ir))
        results = export_bag_to_mp4(
            args.bag_path,
            args.output_dir,
            export_rgb=args.rgb or not selected,
            export_depth=args.depth or not selected,
            export_left_ir=args.left_ir,
            export_right_ir=args.right_ir,
            depth_render_mode=args.depth_render,
            min_depth_mm=args.min_depth_mm,
            max_depth_mm=args.max_depth_mm,
            fps=args.fps,
            progress=print,
        )
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        return 1

    for stream_name, (path, frame_count) in results.items():
        print(f"{stream_name}: {path} ({frame_count} frames)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
