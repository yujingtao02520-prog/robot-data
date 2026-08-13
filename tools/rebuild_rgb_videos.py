#!/usr/bin/env python3
"""从已解析 Bag 的 RGB JPEG 序列重建 MP4。"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
from pathlib import Path
import subprocess
import time


def _frame_count(rgb_dir: Path) -> int:
    frames = sorted(rgb_dir.glob("frame_*.jpg"))
    if not frames:
        raise ValueError("没有 RGB JPEG")
    numbers = [int(frame.stem.removeprefix("frame_")) for frame in frames]
    if numbers != list(range(len(numbers))):
        raise ValueError("RGB JPEG 序列不连续")
    return len(numbers)


def _load_video(rgb_dir: Path) -> dict:
    manifest_path = rgb_dir.parent / "manifest.json"
    try:
        return json.loads(manifest_path.read_text(encoding="utf-8")).get("rgb_video") or {}
    except (OSError, json.JSONDecodeError):
        return {}


def _already_matches(
    rgb_dir: Path, *, encoder: str, crf: int, preset: str, pixel_format: str
) -> bool:
    video = _load_video(rgb_dir)
    if not (rgb_dir.parent / "rgb.mp4").is_file() or video.get("encoder") != encoder:
        return False
    if encoder == "mjpeg_copy":
        return video.get("codec") == "mjpeg" and video.get("lossless_from_rgb_jpeg") is True
    return (
        video.get("preset") == preset
        and video.get("pixel_format") == pixel_format
        and video.get("crf") == crf
    )


def rebuild(
    rgb_dir: Path, *, encoder: str, crf: int, preset: str, pixel_format: str
) -> tuple[Path, float]:
    root = rgb_dir.parent
    output = root / "rgb.mp4"
    temporary = root / f".rgb.rebuild-{os.getpid()}.mp4"
    count = _frame_count(rgb_dir)
    manifest_path = root / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    fps = float((manifest.get("rgb_video") or {}).get("fps") or 30.0)
    command = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-framerate", f"{fps:.6f}",
        "-start_number", "0", "-i", str(rgb_dir / "frame_%06d.jpg"),
        "-frames:v", str(count), "-an",
    ]
    if encoder == "mjpeg_copy":
        command.extend(["-c:v", "copy"])
    else:
        command.extend(["-c:v", "libx264", "-preset", preset, "-crf", str(crf)])
        command.extend(["-vf", f"format={pixel_format}", "-pix_fmt", pixel_format])
    command.extend(["-movflags", "+faststart", "-y", str(temporary)])

    started = time.perf_counter()
    try:
        subprocess.run(command, check=True)
        os.replace(temporary, output)
        video = dict(manifest.get("rgb_video") or {})
        video.update({
            "path": "rgb.mp4",
            "content": "rgb",
            "source": "rgb_jpeg_sequence",
            "encoder": encoder,
            "preset": None if encoder == "mjpeg_copy" else preset,
            "pixel_format": "source_jpeg" if encoder == "mjpeg_copy" else pixel_format,
            "crf": crf if encoder == "libx264" else None,
            "codec": "mjpeg" if encoder == "mjpeg_copy" else None,
            "lossless_from_rgb_jpeg": encoder == "mjpeg_copy",
            "fps": fps,
            "frame_count": count,
            "file_size_bytes": output.stat().st_size,
            "elapsed_seconds": round(time.perf_counter() - started, 3),
        })
        manifest["rgb_video"] = video
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        return root, time.perf_counter() - started
    finally:
        temporary.unlink(missing_ok=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, help="已解析数据根目录")
    parser.add_argument("--jobs", type=int, default=1)
    parser.add_argument("--encoder", choices=("mjpeg_copy", "libx264"), default="mjpeg_copy")
    parser.add_argument("--crf", type=int, default=17)
    parser.add_argument("--preset", default="ultrafast")
    parser.add_argument("--pixel-format", choices=("yuv420p", "yuv444p"), default="yuv420p")
    parser.add_argument(
        "--only-current-pixel-format",
        choices=("yuv420p", "yuv444p", "source_jpeg"),
        help="只重建清单当前为指定像素格式的视频",
    )
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--force", action="store_true", help="连已符合目标参数的视频也重新生成")
    args = parser.parse_args()

    rgb_dirs = sorted(
        path for path in args.root.rglob("rgb") if (path.parent / "manifest.json").is_file()
    )
    discovered = len(rgb_dirs)
    if args.only_current_pixel_format:
        rgb_dirs = [
            path for path in rgb_dirs
            if _load_video(path).get("pixel_format") == args.only_current_pixel_format
        ]
    if not args.force:
        rgb_dirs = [
            path for path in rgb_dirs
            if not _already_matches(
                path,
                encoder=args.encoder,
                crf=args.crf,
                preset=args.preset,
                pixel_format=args.pixel_format,
            )
        ]
    if args.limit:
        rgb_dirs = rgb_dirs[:args.limit]

    print(f"扫描 {discovered} 个，待重建 {len(rgb_dirs)} 个视频", flush=True)
    failures = 0
    with ThreadPoolExecutor(max_workers=max(1, args.jobs)) as pool:
        futures = {
            pool.submit(
                rebuild,
                path,
                encoder=args.encoder,
                crf=args.crf,
                preset=args.preset,
                pixel_format=args.pixel_format,
            ): path
            for path in rgb_dirs
        }
        for index, future in enumerate(as_completed(futures), 1):
            try:
                root, seconds = future.result()
                print(f"[{index}/{len(rgb_dirs)}] 完成 {root} ({seconds:.1f}s)", flush=True)
            except Exception as exc:
                failures += 1
                print(f"[{index}/{len(rgb_dirs)}] 失败 {futures[future]}: {exc}", flush=True)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
