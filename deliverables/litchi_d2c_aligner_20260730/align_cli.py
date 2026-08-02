from __future__ import annotations

import argparse
import json
import multiprocessing
from pathlib import Path

from program.extractor import ExtractOptions, extract_many


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Orbbec Bag Depth-to-Color (D2C) alignment extractor"
    )
    parser.add_argument("bags", nargs="+", type=Path, help="one or more .bag files")
    parser.add_argument("-o", "--output", required=True, type=Path)
    parser.add_argument("--playback-rate", type=float, choices=(1.0, 2.0, 4.0), default=1.0)
    parser.add_argument("--workers", type=int, choices=range(1, 5), default=1)
    parser.add_argument("--depth-chunk-frames", type=int, default=30)
    parser.add_argument("--npz-compression-level", type=int, choices=range(1, 10), default=1)
    parser.add_argument("--npz-workers", type=int, choices=range(1, 5), default=2)
    parser.add_argument("--max-match-delta-ms", type=float, default=50.0)
    parser.add_argument("--max-frames", type=int, default=None, help="test only")
    parser.add_argument("--video-encoder", default="h264_nvenc")
    parser.add_argument("--no-rgb-video", action="store_true")
    parser.add_argument("--no-rgb-images", action="store_true")
    parser.add_argument("--no-imu", action="store_true")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    options = ExtractOptions(
        write_rgb_images=not args.no_rgb_images,
        write_rgb_video=not args.no_rgb_video,
        write_imu=not args.no_imu,
        depth_chunk_frames=args.depth_chunk_frames,
        npz_compression_level=args.npz_compression_level,
        npz_workers=args.npz_workers,
        npz_max_pending_chunks=max(4, args.npz_workers * 2),
        playback_rate=args.playback_rate,
        bag_workers=args.workers,
        max_match_delta_ms=args.max_match_delta_ms,
        max_frames=args.max_frames,
        video_encoder=args.video_encoder,
    )
    try:
        results = extract_many(
            args.bags,
            args.output,
            options,
            progress=lambda message, fraction: print(
                f"[{fraction * 100:5.1f}%] {message}"
                if fraction is not None
                else message,
                flush=True,
            ),
        )
    except Exception as exc:
        print(f"D2C alignment failed: {exc}", flush=True)
        return 1
    print(json.dumps(results, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    multiprocessing.freeze_support()
    raise SystemExit(main())
