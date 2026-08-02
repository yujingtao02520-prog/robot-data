#!/usr/bin/env python3
"""Independently validate one RGB-D + IMU export and write a JSON result."""
from __future__ import annotations

import argparse
import csv
import json
import math
from pathlib import Path
import subprocess
from typing import Any

import cv2
import numpy as np


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output_dir", type=Path)
    parser.add_argument("--result-json", type=Path, required=True)
    return parser.parse_args()


def sequence_profile(values: list[int]) -> dict[str, Any]:
    array = np.asarray(values, dtype=np.int64)
    if array.size == 0:
        return {
            "count": 0,
            "first": None,
            "last": None,
            "gap_event_count": 0,
            "estimated_missing": 0,
            "duplicate_or_regression_count": 0,
        }
    deltas = np.diff(array)
    return {
        "count": int(array.size),
        "first": int(array[0]),
        "last": int(array[-1]),
        "gap_event_count": int(np.count_nonzero(deltas > 1)),
        "estimated_missing": int(np.maximum(deltas - 1, 0).sum()),
        "duplicate_or_regression_count": int(np.count_nonzero(deltas <= 0)),
    }


def timestamp_profile(values: list[int]) -> dict[str, Any]:
    array = np.asarray(values, dtype=np.int64)
    if array.size == 0:
        return {
            "count": 0,
            "first_us": None,
            "last_us": None,
            "span_us": 0,
            "non_monotonic_count": 0,
            "median_interval_us": None,
            "p99_interval_us": None,
            "large_gap_count": 0,
        }
    deltas = np.diff(array)
    positive = deltas[deltas > 0]
    median = float(np.median(positive)) if positive.size else None
    return {
        "count": int(array.size),
        "first_us": int(array[0]),
        "last_us": int(array[-1]),
        "span_us": int(array[-1] - array[0]),
        "non_monotonic_count": int(np.count_nonzero(deltas <= 0)),
        "median_interval_us": median,
        "p99_interval_us": (
            float(np.percentile(positive, 99)) if positive.size else None
        ),
        "large_gap_count": (
            int(np.count_nonzero(positive > median * 1.5))
            if median is not None
            else 0
        ),
    }


def probe_video(path: Path) -> dict[str, Any]:
    result = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-count_frames",
            "-show_entries",
            "stream=codec_name,width,height,r_frame_rate,avg_frame_rate,nb_read_frames",
            "-of",
            "json",
            str(path),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    streams = json.loads(result.stdout).get("streams") or []
    if not streams:
        raise RuntimeError(f"ffprobe did not find a video stream: {path}")
    return streams[0]


def validate_rgb(root: Path, expected_frames: int) -> dict[str, Any]:
    paths = sorted((root / "rgb").glob("frame_*.jpg"))
    expected_names = [f"frame_{index:06d}.jpg" for index in range(expected_frames)]
    names_contiguous = [path.name for path in paths] == expected_names
    marker_errors = 0
    sizes: list[int] = []
    for path in paths:
        sizes.append(path.stat().st_size)
        with path.open("rb") as stream:
            if stream.read(2) != b"\xff\xd8":
                marker_errors += 1
                continue
            stream.seek(-2, 2)
            if stream.read(2) != b"\xff\xd9":
                marker_errors += 1
    decoded_shapes = []
    for index in sorted({0, len(paths) // 2, max(0, len(paths) - 1)}):
        if not paths:
            break
        image = cv2.imread(str(paths[index]), cv2.IMREAD_COLOR)
        decoded_shapes.append(
            None if image is None else [int(image.shape[1]), int(image.shape[0])]
        )
    return {
        "file_count": len(paths),
        "expected_count": expected_frames,
        "count_matches": len(paths) == expected_frames,
        "filenames_contiguous": names_contiguous,
        "jpeg_marker_error_count": marker_errors,
        "decoded_sample_shapes": decoded_shapes,
        "file_size_bytes": {
            "min": min(sizes) if sizes else None,
            "median": float(np.median(sizes)) if sizes else None,
            "max": max(sizes) if sizes else None,
        },
    }


def validate_matches(root: Path, expected_frames: int) -> dict[str, Any]:
    path = root / "rgb_depth_matches.csv"
    indices: list[int] = []
    rgb_numbers: list[int] = []
    depth_numbers: list[int] = []
    rgb_timestamps: list[int] = []
    depth_timestamps: list[int] = []
    deltas: list[int] = []
    statuses: dict[str, int] = {}
    with path.open("r", encoding="utf-8", newline="") as stream:
        for row in csv.DictReader(stream):
            indices.append(int(row["frame_index"]))
            rgb_numbers.append(int(row["rgb_frame_number"]))
            depth_numbers.append(int(row["depth_frame_number"]))
            rgb_timestamps.append(int(row["rgb_timestamp_us"]))
            depth_timestamps.append(int(row["depth_timestamp_us"]))
            deltas.append(abs(int(row["delta_us"])))
            status = row["match_status"]
            statuses[status] = statuses.get(status, 0) + 1
    return {
        "row_count": len(indices),
        "expected_count": expected_frames,
        "count_matches": len(indices) == expected_frames,
        "export_frame_index": sequence_profile(indices),
        "rgb_frame_number": sequence_profile(rgb_numbers),
        "depth_frame_number": sequence_profile(depth_numbers),
        "rgb_timestamp": timestamp_profile(rgb_timestamps),
        "depth_timestamp": timestamp_profile(depth_timestamps),
        "match_status_counts": statuses,
        "absolute_delta_us": {
            "median": float(np.median(deltas)) if deltas else None,
            "p95": float(np.percentile(deltas, 95)) if deltas else None,
            "p99": float(np.percentile(deltas, 99)) if deltas else None,
            "max": max(deltas) if deltas else None,
            "over_50ms_count": sum(value > 50_000 for value in deltas),
        },
    }


def validate_depth(root: Path, expected_frames: int) -> dict[str, Any]:
    paths = sorted((root / "depth").glob("aligned_depth_*.npz"))
    expected_index = 0
    frame_count = 0
    all_zero_frames = 0
    valid_fractions: list[float] = []
    center_medians_mm: list[float] = []
    histogram = np.zeros(65536, dtype=np.int64)
    scales: list[float] = []
    shapes: set[tuple[int, int]] = set()
    dtypes: set[str] = set()
    member_errors: list[str] = []
    index_errors: list[str] = []
    required = {
        "depth_raw",
        "frame_index",
        "rgb_timestamp_us",
        "depth_timestamp_us",
        "depth_scale_mm",
    }
    for path in paths:
        with np.load(path) as chunk:
            if set(chunk.files) != required:
                member_errors.append(path.name)
            depth = chunk["depth_raw"]
            indices = chunk["frame_index"]
            expected = np.arange(
                expected_index,
                expected_index + depth.shape[0],
                dtype=np.int64,
            )
            if not np.array_equal(indices, expected):
                index_errors.append(path.name)
            expected_index += depth.shape[0]
            frame_count += depth.shape[0]
            shapes.add(tuple(int(value) for value in depth.shape[1:]))
            dtypes.add(str(depth.dtype))
            chunk_scales = chunk["depth_scale_mm"].astype(np.float64)
            scales.extend(float(value) for value in chunk_scales)
            height, width = depth.shape[1:]
            y0, y1 = height * 2 // 5, height * 3 // 5
            x0, x1 = width * 2 // 5, width * 3 // 5
            for offset, frame in enumerate(depth):
                valid = frame > 0
                valid_count = int(np.count_nonzero(valid))
                valid_fractions.append(valid_count / frame.size)
                if valid_count == 0:
                    all_zero_frames += 1
                else:
                    histogram += np.bincount(frame[valid], minlength=65536)
                center = frame[y0:y1, x0:x1]
                center_valid = center[center > 0]
                center_medians_mm.append(
                    float(np.median(center_valid) * chunk_scales[offset])
                    if center_valid.size
                    else math.nan
                )
    nonzero_values = np.flatnonzero(histogram)
    total_valid = int(histogram.sum())

    def histogram_quantile(quantile: float) -> int | None:
        if total_valid == 0:
            return None
        target = total_valid * quantile
        return int(np.searchsorted(np.cumsum(histogram), target, side="left"))

    finite_center = np.asarray(
        [value for value in center_medians_mm if math.isfinite(value)],
        dtype=np.float64,
    )
    center_deltas = np.abs(np.diff(finite_center))
    scale_median = float(np.median(scales)) if scales else None
    return {
        "chunk_count": len(paths),
        "frame_count": frame_count,
        "expected_count": expected_frames,
        "count_matches": frame_count == expected_frames,
        "frame_indices_contiguous": not index_errors,
        "index_error_chunks": index_errors,
        "member_error_chunks": member_errors,
        "shapes": [list(shape) for shape in sorted(shapes)],
        "dtypes": sorted(dtypes),
        "all_zero_frame_count": all_zero_frames,
        "valid_pixel_fraction": {
            "mean": float(np.mean(valid_fractions)) if valid_fractions else None,
            "p05": float(np.percentile(valid_fractions, 5)) if valid_fractions else None,
            "median": float(np.median(valid_fractions)) if valid_fractions else None,
            "min": min(valid_fractions) if valid_fractions else None,
        },
        "depth_raw_nonzero": {
            "min": int(nonzero_values[0]) if nonzero_values.size else None,
            "p50": histogram_quantile(0.50),
            "p95": histogram_quantile(0.95),
            "p99": histogram_quantile(0.99),
            "max": int(nonzero_values[-1]) if nonzero_values.size else None,
        },
        "depth_scale_mm": {
            "min": min(scales) if scales else None,
            "median": scale_median,
            "max": max(scales) if scales else None,
        },
        "center_roi_median_depth_mm": {
            "sample_count": int(finite_center.size),
            "median": float(np.median(finite_center)) if finite_center.size else None,
            "p05": float(np.percentile(finite_center, 5)) if finite_center.size else None,
            "p95": float(np.percentile(finite_center, 95)) if finite_center.size else None,
            "adjacent_absolute_delta_median": (
                float(np.median(center_deltas)) if center_deltas.size else None
            ),
            "adjacent_absolute_delta_p99": (
                float(np.percentile(center_deltas, 99)) if center_deltas.size else None
            ),
        },
    }


def validate_imu(root: Path, manifest: dict[str, Any]) -> dict[str, Any]:
    path = root / "imu.csv"
    streams: dict[str, dict[str, list[Any]]] = {
        "accel": {"timestamp": [], "system_timestamp": [], "frame_index": []},
        "gyro": {"timestamp": [], "system_timestamp": [], "frame_index": []},
    }
    invalid_type_count = invalid_numeric_count = 0
    temperatures: list[float] = []
    with path.open("r", encoding="utf-8", newline="") as stream:
        for row in csv.DictReader(stream):
            kind = row["type"]
            if kind not in streams:
                invalid_type_count += 1
                continue
            try:
                timestamp = int(row["timestamp_us"])
                system_timestamp = int(row["system_timestamp_us"])
                frame_index = int(row["frame_index"])
                numeric = [
                    float(row["x"]),
                    float(row["y"]),
                    float(row["z"]),
                    float(row["temperature"]),
                ]
            except ValueError:
                invalid_numeric_count += 1
                continue
            if not all(math.isfinite(value) for value in numeric):
                invalid_numeric_count += 1
                continue
            streams[kind]["timestamp"].append(timestamp)
            streams[kind]["system_timestamp"].append(system_timestamp)
            streams[kind]["frame_index"].append(frame_index)
            temperatures.append(numeric[-1])
    output: dict[str, Any] = {
        "row_count": sum(len(item["timestamp"]) for item in streams.values()),
        "invalid_type_count": invalid_type_count,
        "invalid_numeric_count": invalid_numeric_count,
        "temperature_c": {
            "min": min(temperatures) if temperatures else None,
            "median": float(np.median(temperatures)) if temperatures else None,
            "max": max(temperatures) if temperatures else None,
        },
    }
    manifest_imu = manifest.get("imu") or {}
    for kind, values in streams.items():
        timestamps = values["timestamp"]
        profile = timestamp_profile(timestamps)
        span_seconds = profile["span_us"] / 1_000_000 if profile["span_us"] else 0
        empirical_rate = (
            (len(timestamps) - 1) / span_seconds
            if len(timestamps) > 1 and span_seconds > 0
            else None
        )
        expected_count = int((manifest_imu.get(kind) or {}).get("count") or 0)
        output[kind] = {
            "count": len(timestamps),
            "manifest_count": expected_count,
            "count_matches_manifest": len(timestamps) == expected_count,
            "frame_index": sequence_profile(values["frame_index"]),
            "timestamp": profile,
            "system_timestamp": timestamp_profile(values["system_timestamp"]),
            "empirical_rate_hz": empirical_rate,
        }
    return output


def main() -> int:
    args = parse_args()
    root = args.output_dir.expanduser().resolve()
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    expected_frames = int(manifest["matched_frames"])
    rgb = validate_rgb(root, expected_frames)
    matches = validate_matches(root, expected_frames)
    depth = validate_depth(root, expected_frames)
    video = probe_video(root / "rgb.mp4")
    video_frames = int(video.get("nb_read_frames") or 0)
    imu = validate_imu(root, manifest)

    checks = {
        "manifest_succeeded": manifest.get("status") == "succeeded",
        "rgb_count_matches": rgb["count_matches"],
        "rgb_filenames_contiguous": rgb["filenames_contiguous"],
        "rgb_jpeg_markers_valid": rgb["jpeg_marker_error_count"] == 0,
        "matches_count_matches": matches["count_matches"],
        "matches_export_index_contiguous": (
            matches["export_frame_index"]["estimated_missing"] == 0
            and matches["export_frame_index"]["duplicate_or_regression_count"] == 0
        ),
        "rgb_sdk_frame_numbers_contiguous": (
            matches["rgb_frame_number"]["estimated_missing"] == 0
            and matches["rgb_frame_number"]["duplicate_or_regression_count"] == 0
        ),
        "depth_sdk_frame_numbers_contiguous": (
            matches["depth_frame_number"]["estimated_missing"] == 0
            and matches["depth_frame_number"]["duplicate_or_regression_count"] == 0
        ),
        "rgb_timestamps_monotonic": (
            matches["rgb_timestamp"]["non_monotonic_count"] == 0
            and matches["rgb_timestamp"]["large_gap_count"] == 0
        ),
        "depth_timestamps_monotonic": (
            matches["depth_timestamp"]["non_monotonic_count"] == 0
            and matches["depth_timestamp"]["large_gap_count"] == 0
        ),
        "rgb_depth_delta_within_50ms": (
            matches["absolute_delta_us"]["over_50ms_count"] == 0
        ),
        "depth_count_matches": depth["count_matches"],
        "depth_indices_contiguous": depth["frame_indices_contiguous"],
        "depth_members_valid": not depth["member_error_chunks"],
        "depth_shape_1080p": depth["shapes"] == [[1080, 1920]],
        "depth_dtype_uint16": depth["dtypes"] == ["uint16"],
        "depth_has_no_all_zero_frames": depth["all_zero_frame_count"] == 0,
        "video_count_matches": video_frames == expected_frames,
        "video_h264_1080p": (
            video.get("codec_name") == "h264"
            and int(video["width"]) == 1920
            and int(video["height"]) == 1080
        ),
        "imu_types_and_numbers_valid": (
            imu["invalid_type_count"] == 0 and imu["invalid_numeric_count"] == 0
        ),
    }
    for kind in ("accel", "gyro"):
        checks[f"imu_{kind}_count_matches"] = imu[kind]["count_matches_manifest"]
        checks[f"imu_{kind}_frame_index_contiguous"] = (
            imu[kind]["frame_index"]["estimated_missing"] == 0
            and imu[kind]["frame_index"]["duplicate_or_regression_count"] == 0
        )
        checks[f"imu_{kind}_timestamps_monotonic"] = (
            imu[kind]["timestamp"]["non_monotonic_count"] == 0
            and imu[kind]["timestamp"]["large_gap_count"] == 0
        )
    failed_checks = [name for name, passed in checks.items() if not passed]
    result = {
        "status": "accepted" if not failed_checks else "rejected",
        "output_dir": str(root),
        "manifest_matched_frames": expected_frames,
        "checks": checks,
        "failed_checks": failed_checks,
        "rgb": rgb,
        "matches": matches,
        "depth": depth,
        "video": {
            **video,
            "frame_count": video_frames,
            "count_matches": video_frames == expected_frames,
        },
        "imu": imu,
        "limitations": [
            "This verifies export continuity relative to frames exposed by the SDK; it cannot prove that the camera recorder never omitted a frame before the Bag was written.",
            "Center-ROI depth deltas are descriptive because the scene may move; they are not a calibrated sensor-noise measurement.",
        ],
    }
    args.result_json.parent.mkdir(parents=True, exist_ok=True)
    args.result_json.write_text(
        json.dumps(result, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(json.dumps({"status": result["status"], "failed_checks": failed_checks}))
    return 0 if not failed_checks else 1


if __name__ == "__main__":
    raise SystemExit(main())
