from __future__ import annotations

import argparse
import json
import multiprocessing
from pathlib import Path

from program.extractor import ExtractOptions, extract_many


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="机器人 D2C RGB-D 数据解析工具")
    subparsers = parser.add_subparsers(dest="command")
    extract = subparsers.add_parser(
        "extract",
        help="将 Orbbec Bag 的 Depth 对齐到 RGB 并输出 JPEG、NPZ 和 RGB 视频",
    )
    extract.add_argument("bags", nargs="+", type=Path)
    extract.add_argument("--output", required=True, type=Path)
    extract.add_argument("--depth-chunk-frames", type=int, default=30)
    extract.add_argument("--npz-compression-level", type=int, default=1)
    extract.add_argument("--npz-workers", type=int, default=2)
    extract.add_argument("--npz-max-pending-chunks", type=int, default=4)
    extract.add_argument("--playback-rate", type=float, choices=(1.0, 2.0, 4.0), default=2.0)
    extract.add_argument(
        "--workers",
        type=int,
        choices=range(1, 5),
        default=2,
        help="并行处理的 Bag 进程数（1–4，默认 2）",
    )
    extract.add_argument("--video-width", type=int, default=1920)
    extract.add_argument("--video-height", type=int, default=1080)
    extract.add_argument("--video-encoder", default="h264_nvenc")
    extract.add_argument("--video-preset", default="p1")
    extract.add_argument("--max-match-delta-ms", type=float, default=50.0)
    extract.add_argument("--max-frames", type=int, default=None, help="仅处理前 N 对帧，用于测试")
    extract.add_argument("--no-rgb-images", action="store_true")
    extract.add_argument("--no-rgb-video", action="store_true")
    extract.add_argument("--no-imu", action="store_true", help="不导出 ACCEL/GYRO 到 imu.csv")
    subparsers.add_parser("gui", help="启动 PyQt6 可视化界面")
    return parser


def main() -> int:
    args = _parser().parse_args()
    if args.command in (None, "gui"):
        from program.gui.main_window import run_gui

        return run_gui()

    options = ExtractOptions(
        write_rgb_images=not args.no_rgb_images,
        write_rgb_video=not args.no_rgb_video,
        write_imu=not args.no_imu,
        depth_chunk_frames=args.depth_chunk_frames,
        npz_compression_level=args.npz_compression_level,
        npz_workers=args.npz_workers,
        npz_max_pending_chunks=args.npz_max_pending_chunks,
        playback_rate=args.playback_rate,
        bag_workers=args.workers,
        video_width=args.video_width,
        video_height=args.video_height,
        video_encoder=args.video_encoder,
        video_preset=args.video_preset,
        max_match_delta_ms=args.max_match_delta_ms,
        max_frames=args.max_frames,
    )
    try:
        results = extract_many(
            args.bags,
            args.output,
            options,
            progress=lambda message, fraction: print(
                f"[{fraction * 100:5.1f}%] {message}"
                if fraction is not None
                else message
            ),
        )
    except Exception as exc:
        print(f"解析失败：{exc}")
        return 1
    print(json.dumps(results, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    multiprocessing.freeze_support()
    raise SystemExit(main())
