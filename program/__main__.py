from __future__ import annotations

import argparse
import json
import multiprocessing
from pathlib import Path

from program.extractor import ExtractOptions, extract_many
from program.html_report import generate_html_report
from program.workflow import WorkflowConfig
from program.workflow_stages import STAGE_ORDER, run_selected_workflow


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="机器人 D2C RGB-D 数据解析工具")
    subparsers = parser.add_subparsers(dest="command")
    extract = subparsers.add_parser(
        "extract",
        help="将 Orbbec Bag 的 Depth 对齐到 RGB 并输出 JPEG、NPZ 和 RGB 视频",
    )
    extract.add_argument("bags", nargs="+", type=Path)
    extract.add_argument(
        "--output",
        type=Path,
        help="常规模式的输出根目录；使用 --raw-data-output 时无需填写",
    )
    extract.add_argument(
        "--raw-data-output",
        action="store_true",
        help=(
            "将每个 Bag 的结果直接写入同级 raw_data 目录；"
            "Bag 已位于 raw_data 时直接更新该目录"
        ),
    )
    extract.add_argument("--depth-chunk-frames", type=int, default=30)
    extract.add_argument("--npz-compression-level", type=int, default=1)
    extract.add_argument("--npz-workers", type=int, default=2)
    extract.add_argument("--npz-max-pending-chunks", type=int, default=4)
    extract.add_argument(
        "--playback-rate",
        type=float,
        choices=(1.0, 2.0, 4.0),
        default=1.0,
        help="SDK Bag 回放倍率（默认 1×；2×/4×需验证完整性）",
    )
    extract.add_argument(
        "--workers",
        type=int,
        choices=range(1, 5),
        default=1,
        help="并行处理的 Bag 进程数（1–4，默认 1；完整性优先）",
    )
    extract.add_argument("--video-width", type=int, default=1920)
    extract.add_argument("--video-height", type=int, default=1080)
    extract.add_argument("--video-encoder", default="h264_nvenc")
    extract.add_argument("--video-preset", default="p1")
    extract.add_argument("--video-pixel-format", choices=("yuv420p", "yuv444p"), default="yuv420p")
    extract.add_argument("--video-crf", type=int, default=17)
    extract.add_argument("--max-match-delta-ms", type=float, default=50.0)
    extract.add_argument("--max-frames", type=int, default=None, help="仅处理前 N 对帧，用于测试")
    extract.add_argument("--no-rgb-images", action="store_true")
    extract.add_argument("--no-rgb-video", action="store_true")
    extract.add_argument("--no-imu", action="store_true", help="不导出 ACCEL/GYRO 到 imu.csv")
    extract.add_argument(
        "--force",
        action="store_true",
        help="强制重新提取，忽略已成功的 manifest",
    )

    workflow = subparsers.add_parser(
        "workflow",
        help="执行入库、Bag 质检、D2C 提取、验收和全局统计",
    )
    workflow.add_argument("config", type=Path, help="全流程 JSON 配置文件")
    workflow.add_argument("--incoming-root", type=Path, help="覆盖配置中的现场数据根目录")
    workflow.add_argument("--server-root", type=Path, help="覆盖配置中的服务器数据根目录")
    workflow.add_argument(
        "--stages",
        nargs="+",
        choices=STAGE_ORDER,
        help="只执行指定阶段；默认依次执行全部阶段",
    )
    workflow.add_argument(
        "--skip-sdk-probe",
        action="store_true",
        help="仅执行文件级质检；不建议用于正式入库",
    )
    report = subparsers.add_parser(
        "report",
        help="扫描服务器文件树并生成单文件综合 HTML 报告",
    )
    report.add_argument("server_root", type=Path, help="服务器数据根目录")
    report.add_argument("--output", type=Path, help="覆盖默认的 reports/report.html")
    subparsers.add_parser("gui", help="启动 PyQt6 可视化界面")
    subparsers.add_parser(
        "launcher",
        help="启动统一启动器守护进程（通常由 GUI 自动拉起，无需手动运行）",
    )
    upload_daemon = subparsers.add_parser(
        "upload-daemon",
        help="上传守护进程（由 launcher 托管，无需手动运行）",
    )
    upload_daemon.add_argument("--socket", type=Path, help="launcher UDS 路径")
    upload_daemon.add_argument("--generation", default="", help="重启轮次标识")
    upload_daemon.add_argument("--log", type=Path, help="日志文件路径")
    return parser


def main() -> int:
    parser = _parser()
    args = parser.parse_args()
    if args.command == "launcher":
        from program.runtime.launcher import run_launcher

        return run_launcher()
    if args.command == "upload-daemon":
        from program.runtime.upload_daemon import run_upload_daemon

        return run_upload_daemon(
            socket_path_arg=str(args.socket) if args.socket else None,
            generation=args.generation,
            log_path=str(args.log) if args.log else None,
        )
    if args.command in (None, "gui"):
        from program.gui.main_window import run_gui

        return run_gui()

    if args.command == "workflow":
        try:
            config = WorkflowConfig.from_file(
                args.config,
                incoming_root=args.incoming_root,
                server_root=args.server_root,
            )
            result = run_selected_workflow(
                config,
                stages=args.stages,
                skip_sdk_probe=args.skip_sdk_probe,
                progress=lambda message: print(message),
            )
        except Exception as exc:
            print(f"全流程失败：{exc}")
            return 1
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result["status"] == "completed" else 1

    if args.command == "report":
        try:
            report_path = generate_html_report(args.server_root, args.output)
        except Exception as exc:
            print(f"报告生成失败：{exc}")
            return 1
        print(report_path)
        return 0

    if args.raw_data_output and args.output is not None:
        parser.error("--raw-data-output 不能与 --output 同时使用")
    if not args.raw_data_output and args.output is None:
        parser.error("extract 模式必须提供 --output，或改用 --raw-data-output")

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
        video_pixel_format=args.video_pixel_format,
        video_crf=args.video_crf,
        max_match_delta_ms=args.max_match_delta_ms,
        max_frames=args.max_frames,
        force=args.force,
    )
    try:
        results = extract_many(
            args.bags,
            args.output or Path.cwd(),
            options,
            raw_data_output=args.raw_data_output,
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
