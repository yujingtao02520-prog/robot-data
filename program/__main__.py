from __future__ import annotations

import argparse
import json
from pathlib import Path

from program.extractor import ExtractOptions, extract_many


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="机器人 RGB-D 数据解析与匹配工具")
    subparsers = parser.add_subparsers(dest="command")
    extract = subparsers.add_parser("extract", help="解析并匹配 Orbbec Bag 中的 RGB-D")
    extract.add_argument("bags", nargs="+", type=Path)
    extract.add_argument("--output", required=True, type=Path)
    extract.add_argument("--depth-chunk-frames", type=int, default=120)
    extract.add_argument("--max-match-delta-ms", type=float, default=50.0)
    extract.add_argument("--max-frames", type=int, default=None, help="仅处理前 N 对帧，用于测试")
    extract.add_argument("--no-rgb-video", action="store_true")
    extract.add_argument("--no-depth-preview", action="store_true")
    extract.add_argument("--no-rgb-depth-overlay", action="store_true")
    extract.add_argument(
        "--color-to-depth",
        action="store_true",
        help="使用 AlignFilter(DEPTH_STREAM) 生成低分辨率 C2D RGB、Depth 和叠加视频",
    )
    subparsers.add_parser("gui", help="启动 PyQt6 可视化界面")
    return parser


def main() -> int:
    args = _parser().parse_args()
    if args.command in (None, "gui"):
        from program.gui.main_window import run_gui

        return run_gui()

    options = ExtractOptions(
        write_rgb_video=not args.no_rgb_video,
        write_depth_preview=not args.no_depth_preview,
        write_rgb_depth_overlay=not args.no_rgb_depth_overlay,
        write_color_to_depth=args.color_to_depth,
        depth_chunk_frames=args.depth_chunk_frames,
        max_match_delta_ms=args.max_match_delta_ms,
        max_frames=args.max_frames,
    )
    try:
        results = extract_many(
            args.bags,
            args.output,
            options,
            progress=lambda message, fraction: print(
                f"[{fraction * 100:5.1f}%] {message}" if fraction is not None else message
            ),
        )
    except Exception as exc:
        print(f"解析失败：{exc}")
        return 1
    print(json.dumps(results, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
