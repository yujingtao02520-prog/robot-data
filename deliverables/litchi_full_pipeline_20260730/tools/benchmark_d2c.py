#!/usr/bin/env python3
"""Benchmark the minimal D2C export on one Orbbec Bag.

The script runs full 1x/2x/4x single-Bag exports, validates every output, then
optionally runs 1-4 independent Bag processes using hard links to the same
source Bag. Large outputs are removed with --cleanup; JSON/CSV evidence remains.
"""
from __future__ import annotations

import argparse
import csv
from dataclasses import asdict
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from typing import Any

import numpy as np

_REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
if str(_REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPOSITORY_ROOT))

from program.extractor import ExtractOptions, extract_bag, extract_many


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bag", type=Path)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--results-json", type=Path, required=True)
    parser.add_argument("--results-csv", type=Path, required=True)
    parser.add_argument("--rates", nargs="+", type=float, default=[1.0, 2.0, 4.0])
    parser.add_argument("--skip-single", action="store_true")
    parser.add_argument("--skip-parallel", action="store_true")
    parser.add_argument("--parallel-rate", type=float, default=2.0)
    parser.add_argument(
        "--parallel-count",
        type=int,
        choices=range(1, 5),
        default=2,
    )
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--cleanup", action="store_true")
    return parser.parse_args()


def directory_size(path: Path) -> int:
    return sum(
        item.stat().st_size
        for item in path.rglob("*")
        if item.is_file()
    )


def probe_video(path: Path) -> dict[str, Any]:
    command = [
        "ffprobe",
        "-v",
        "error",
        "-select_streams",
        "v:0",
        "-count_frames",
        "-show_entries",
        "stream=codec_name,width,height,r_frame_rate,nb_read_frames",
        "-of",
        "json",
        str(path),
    ]
    result = subprocess.run(
        command,
        check=True,
        capture_output=True,
        text=True,
    )
    streams = json.loads(result.stdout).get("streams") or []
    if not streams:
        raise RuntimeError(f"FFprobe did not find a video stream: {path}")
    return streams[0]


def validate_output(manifest: dict[str, Any]) -> dict[str, Any]:
    root = Path(manifest["output_dir"])
    rgb_files = sorted((root / "rgb").glob("frame_*.jpg"))
    chunk_paths = sorted((root / "depth").glob("aligned_depth_*.npz"))
    expected_frames = int(manifest["matched_frames"])
    if len(rgb_files) != expected_frames:
        raise AssertionError(
            f"RGB count mismatch: {len(rgb_files)} != {expected_frames}"
        )

    soi = bytes.fromhex("ffd8")
    eoi = bytes.fromhex("ffd9")
    for path in (rgb_files[0], rgb_files[-1]):
        payload = path.read_bytes()
        if not payload.startswith(soi) or not payload.endswith(eoi):
            raise AssertionError(f"Invalid JPEG markers: {path}")

    depth_frame_count = 0
    expected_index = 0
    depth_shape: tuple[int, int] | None = None
    for chunk_path in chunk_paths:
        with np.load(chunk_path) as chunk:
            required = {
                "depth_raw",
                "frame_index",
                "rgb_timestamp_us",
                "depth_timestamp_us",
                "depth_scale_mm",
            }
            if set(chunk.files) != required:
                raise AssertionError(
                    f"Unexpected NPZ members in {chunk_path}: {chunk.files}"
                )
            depth_raw = chunk["depth_raw"]
            if depth_raw.dtype != np.uint16:
                raise AssertionError(f"Depth dtype is not uint16: {chunk_path}")
            if depth_shape is None:
                depth_shape = tuple(int(v) for v in depth_raw.shape[1:])
            if tuple(depth_raw.shape[1:]) != depth_shape:
                raise AssertionError(f"Depth shape changed: {chunk_path}")
            indices = chunk["frame_index"]
            expected = np.arange(
                expected_index,
                expected_index + depth_raw.shape[0],
                dtype=np.int64,
            )
            if not np.array_equal(indices, expected):
                raise AssertionError(f"Frame indices are not contiguous: {chunk_path}")
            expected_index += depth_raw.shape[0]
            depth_frame_count += depth_raw.shape[0]
    if depth_frame_count != expected_frames:
        raise AssertionError(
            f"Depth count mismatch: {depth_frame_count} != {expected_frames}"
        )
    if depth_shape != (1080, 1920):
        raise AssertionError(f"Unexpected aligned depth shape: {depth_shape}")

    video_path = root / "rgb.mp4"
    probe = probe_video(video_path)
    video_frames = int(probe.get("nb_read_frames") or 0)
    if video_frames != expected_frames:
        raise AssertionError(
            f"RGB video count mismatch: {video_frames} != {expected_frames}"
        )
    if (int(probe["width"]), int(probe["height"])) != (1920, 1080):
        raise AssertionError(f"Unexpected RGB video size: {probe}")
    if probe.get("codec_name") != "h264":
        raise AssertionError(f"Unexpected RGB video codec: {probe}")

    integrity = manifest.get("frame_integrity") or {}
    integrity_ok = integrity.get("status") == "no_detected_gaps"

    return {
        "validated": integrity_ok,
        "validation_error": (
            "" if integrity_ok else "frame gaps or regressions detected"
        ),
        "jpeg_count": len(rgb_files),
        "npz_chunk_count": len(chunk_paths),
        "depth_frame_count": depth_frame_count,
        "depth_height": depth_shape[0],
        "depth_width": depth_shape[1],
        "rgb_video_frame_count": video_frames,
        "rgb_video_codec": probe.get("codec_name"),
        "rgb_video_width": int(probe["width"]),
        "rgb_video_height": int(probe["height"]),
        "output_size_bytes": directory_size(root),
    }


def options_for(rate: float, bag_workers: int) -> ExtractOptions:
    return ExtractOptions(
        playback_rate=rate,
        bag_workers=bag_workers,
        depth_chunk_frames=30,
        npz_compression_level=1,
        npz_workers=2,
        npz_max_pending_chunks=4,
        video_width=1920,
        video_height=1080,
        video_encoder="h264_nvenc",
        video_preset="p1",
    )


def result_row(
    kind: str,
    label: str,
    manifest: dict[str, Any],
    validation: dict[str, Any],
    wall_seconds: float,
) -> dict[str, Any]:
    performance = manifest["performance"]
    integrity = manifest["frame_integrity"]
    return {
        "kind": kind,
        "label": label,
        "playback_rate": performance["playback_rate"],
        "bag_workers": performance["bag_workers"],
        "matched_frames": manifest["matched_frames"],
        "wall_seconds": round(wall_seconds, 3),
        "manifest_total_seconds": performance["total_seconds"],
        "extraction_seconds": performance["extraction_seconds"],
        "rgb_video_seconds": performance["rgb_video_seconds"],
        "effective_fps": performance["effective_frames_per_second"],
        "npz_compression_cpu_seconds": performance[
            "npz_compression_cpu_seconds"
        ],
        "npz_backpressure_count": performance["npz_backpressure_count"],
        "frame_integrity_status": integrity["status"],
        "rgb_missing_frames": integrity["rgb_frame_numbers"][
            "estimated_missing_frames"
        ],
        "depth_missing_frames": integrity["depth_frame_numbers"][
            "estimated_missing_frames"
        ],
        **validation,
    }


def _load_resumable_manifest(output_root: Path) -> dict[str, Any] | None:
    manifests = sorted(output_root.glob("*/manifest.json"))
    if len(manifests) != 1:
        return None
    manifest = json.loads(manifests[0].read_text(encoding="utf-8"))
    if manifest.get("status") != "succeeded":
        return None
    return manifest


def _validate_without_aborting(manifest: dict[str, Any]) -> dict[str, Any]:
    try:
        return validate_output(manifest)
    except BaseException as exc:
        return {
            "validated": False,
            "validation_error": f"{type(exc).__name__}: {exc}",
        }


def run_single_rates(
    bag: Path,
    work_dir: Path,
    rates: list[float],
    resume: bool,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for rate in rates:
        output_root = work_dir / f"single_rate_{rate:g}x"
        manifest = _load_resumable_manifest(output_root) if resume else None
        if manifest is None:
            started = time.perf_counter()
            manifest = extract_bag(
                bag,
                output_root,
                options_for(rate, 1),
                progress=lambda message, fraction: print(
                    f"[single {rate:g}x] {message}",
                    flush=True,
                ),
            )
            wall_seconds = time.perf_counter() - started
        else:
            wall_seconds = float(manifest["performance"]["total_seconds"])
            print(f"[single {rate:g}x] resumed existing full output", flush=True)
        validation = _validate_without_aborting(manifest)
        rows.append(
            result_row(
                "single_rate",
                f"single_{rate:g}x",
                manifest,
                validation,
                wall_seconds,
            )
        )
    return rows


def run_parallel_same_bag(
    bag: Path,
    work_dir: Path,
    rate: float,
    process_count: int,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    parallel_root = (
        work_dir / f"parallel_{process_count}bags_rate_{rate:g}x"
    )
    link_root = work_dir / "parallel_inputs"
    link_root.mkdir(parents=True, exist_ok=True)
    links = [
        link_root / f"same_bag_{index + 1:02d}.bag"
        for index in range(process_count)
    ]
    for link in links:
        link.unlink(missing_ok=True)
        os.link(bag, link)

    started = time.perf_counter()
    manifests = extract_many(
        links,
        parallel_root,
        options_for(rate, process_count),
        progress=lambda message, fraction: print(
            f"[parallel] {message}",
            flush=True,
        ),
    )
    wall_seconds = time.perf_counter() - started
    rows = [
        result_row(
            "parallel_bag",
            f"parallel_worker_{index + 1}",
            manifest,
            _validate_without_aborting(manifest),
            wall_seconds,
        )
        for index, manifest in enumerate(manifests)
    ]
    aggregate = {
        "kind": "parallel_aggregate",
        "label": f"{process_count}_process_{rate:g}x",
        "playback_rate": rate,
        "bag_workers": process_count,
        "bag_count": len(manifests),
        "total_frames": sum(int(item["matched_frames"]) for item in manifests),
        "wall_seconds": round(wall_seconds, 3),
        "aggregate_effective_fps": round(
            sum(int(item["matched_frames"]) for item in manifests)
            / wall_seconds,
            3,
        ),
        "all_validated": all(row["validated"] for row in rows),
        "all_no_detected_gaps": all(
            row["frame_integrity_status"] == "no_detected_gaps"
            for row in rows
        ),
    }
    return aggregate, rows


def write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    keys = sorted({key for row in rows for key in row})
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=keys)
        writer.writeheader()
        writer.writerows(rows)


def main() -> int:
    args = parse_args()
    bag = args.bag.expanduser().resolve()
    work_dir = args.work_dir.expanduser().resolve()
    results_json = args.results_json.expanduser().resolve()
    results_csv = args.results_csv.expanduser().resolve()
    if not bag.is_file():
        raise FileNotFoundError(bag)
    work_dir.mkdir(parents=True, exist_ok=True)

    single_rows = (
        []
        if args.skip_single
        else run_single_rates(bag, work_dir, args.rates, args.resume)
    )
    frame_counts = {int(row["matched_frames"]) for row in single_rows}
    single_consistent = len(frame_counts) <= 1
    parallel_aggregate = None
    parallel_rows: list[dict[str, Any]] = []
    if not args.skip_parallel:
        parallel_aggregate, parallel_rows = run_parallel_same_bag(
            bag,
            work_dir,
            args.parallel_rate,
            args.parallel_count,
        )

    all_rows = [*single_rows, *parallel_rows]
    safe_single_rates = [
        float(row["playback_rate"])
        for row in single_rows
        if bool(row["validated"])
    ]
    payload = {
        "schema": "robot_data.d2c_benchmark.v1",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "source_bag": str(bag),
        "configuration": asdict(
            options_for(args.parallel_rate, args.parallel_count)
        ),
        "single_rate_results": single_rows,
        "single_rate_frame_counts_consistent": single_consistent,
        "parallel_aggregate": parallel_aggregate,
        "parallel_worker_results": parallel_rows,
        "all_validated": all(bool(row["validated"]) for row in all_rows),
        "decision": {
            "highest_validated_single_rate": (
                max(safe_single_rates) if safe_single_rates else None
            ),
            "parallel_process_count": args.parallel_count,
            "parallel_validated": bool(
                parallel_aggregate and parallel_aggregate["all_validated"]
            ),
            "three_to_four_bag_gate": (
                "passed"
                if (
                    args.parallel_count >= 3
                    and parallel_aggregate
                    and parallel_aggregate["all_validated"]
                )
                else (
                    "failed"
                    if args.parallel_count >= 3
                    else "not_tested"
                )
            ),
        },
    }
    results_json.parent.mkdir(parents=True, exist_ok=True)
    results_json.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    write_csv(results_csv, all_rows)

    print(json.dumps(payload, ensure_ascii=False, indent=2), flush=True)
    if args.cleanup:
        shutil.rmtree(work_dir)
        print(f"cleaned benchmark work directory: {work_dir}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
