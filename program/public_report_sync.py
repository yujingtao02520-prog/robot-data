"""将本地服务器文件树的脱敏统计同步到公网报告网站。"""
from __future__ import annotations

import argparse
from datetime import datetime
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import tempfile
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

try:
    from .html_report import collect_report_data
except ImportError:  # 允许直接运行脚本
    from html_report import collect_report_data

DEFAULT_SOURCE = Path("/home/descfly/nfs/59/litchi_data")
DEFAULT_PROCESSED_ROOT = DEFAULT_SOURCE.parent / "litchi_processed_data"
# 完整扫描会访问 NFS 文件树；默认每三小时推送一次，避免频繁全量扫描。
DEFAULT_INTERVAL_SECONDS = 3 * 60 * 60
# 本地回流解析流水线（tools/local_parse_pipeline.py）的暂存目录，内含台账与实时状态
DEFAULT_PARSE_STAGING = Path(__file__).resolve().parent.parent / "local_pipeline_staging"
# 状态文件时间戳在此窗口内视为流水线仍在运行
PARSE_RUNNING_WINDOW_SECONDS = 15 * 60
_TREE_DATE_RE = re.compile(r"^\d{4}\.\d{1,2}\.\d{1,2}$")
_PUBLIC_STORE_ALIASES = {
    "北京合生汇拧季柠檬茶店": "柠季（北京合生汇店）",
}


def _public_store_name(value: Any) -> str:
    name = str(value or "未分类")
    return _PUBLIC_STORE_ALIASES.get(name, name)


def _route_summary(route: dict[str, Any]) -> dict[str, Any]:
    counts = route.get("counts") or {}
    discovered = int(counts.get("discovered") or 0)
    accepted = int(counts.get("accepted") or 0)
    rejected = int(counts.get("rejected") or 0)
    deferred = int(counts.get("deferred") or 0)
    return {
        "store": _public_store_name(route.get("store")),
        "station": str(route.get("station") or "未分类"),
        "date": str(route.get("date") or "未知日期"),
        "bagCount": discovered,
        "accepted": accepted,
        "rejected": rejected,
        "pending": max(0, discovered - accepted - rejected - deferred),
        "processed": int(counts.get("processed") or 0),
        "sizeBytes": int(route.get("size_bytes") or 0),
        "durationMs": int(route.get("duration_ms") or 0),
    }


def _parse_state_key(key: str) -> tuple[str, str, str] | None:
    """从台账键（服务器 Bag 绝对路径）提取（店铺, 岗位, 日期），用于聚合展示。"""
    parts = PurePosixPath(key).parts
    for index, part in enumerate(parts):
        if _TREE_DATE_RE.match(part) and index >= 3:
            return parts[index - 3], parts[index - 1], part
    return None


def _safe_load_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _public_timestamp(value: Any) -> str | None:
    """标准化本地时间戳；无效值不进入公网台账。"""
    try:
        stamp = datetime.fromisoformat(str(value or ""))
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.astimezone()
    return stamp.astimezone().isoformat(timespec="seconds")


def _processed_raw_data_dir(entry: dict[str, Any], processed_root: Path | None) -> Path | None:
    """将本地台账中的私有处理路径映射到已挂载的 processed 树。"""
    if processed_root is None:
        return None
    target = entry.get("target")
    if not isinstance(target, str):
        return None
    parts = PurePosixPath(target).parts
    try:
        marker = parts.index("litchi_processed_data")
    except ValueError:
        return None
    relative = parts[marker + 1:]
    return processed_root.joinpath(*relative) if relative else None


def _processed_video_duration_ms(entry: dict[str, Any], processed_root: Path | None) -> int:
    """从已解析结果的 manifest 中读取原始视频长度（毫秒）。"""
    raw_data = _processed_raw_data_dir(entry, processed_root)
    if raw_data is None:
        return 0
    manifest = _safe_load_json(raw_data / "manifest.json")
    if not isinstance(manifest, dict):
        return 0
    try:
        duration_ms = int(manifest.get("duration_ms") or 0)
    except (TypeError, ValueError):
        return 0
    return max(0, duration_ms)

def build_parse_ledger(staging: Path, processed_root: Path | None = None) -> dict[str, Any] | None:
    """汇总本地回流解析台账，只保留店铺/岗位/日期级聚合，不含 Bag 名与服务器路径。"""
    state = _safe_load_json(staging / "parse_state.json")
    if not isinstance(state, dict) or not state:
        return None
    done = 0
    failed = 0
    total_duration_ms = 0
    duration_bags = 0
    stations: dict[tuple[str, str, str], dict[str, Any]] = {}
    for key, entry in state.items():
        if not isinstance(entry, dict):
            continue
        status = str(entry.get("status") or "")
        if status not in ("done", "failed"):
            continue
        identity = _parse_state_key(str(key))
        if identity is None:
            continue
        identity = (_public_store_name(identity[0]), identity[1], identity[2])
        row = stations.setdefault(
            identity,
            {
                "store": identity[0], "station": identity[1], "date": identity[2],
                "done": 0, "failed": 0, "durationMs": 0, "durationBags": 0,
            },
        )
        if status == "done":
            done += 1
            row["done"] += 1
            duration_ms = _processed_video_duration_ms(entry, processed_root)
            if duration_ms:
                row["durationMs"] += duration_ms
                row["durationBags"] += 1
                total_duration_ms += duration_ms
                duration_bags += 1
        else:
            failed += 1
            row["failed"] += 1

    status_payload = _safe_load_json(staging / "pipeline_status.json")
    current = None
    phase = ""
    network_phase = ""
    extract_percent = 0.0
    running = False
    status_at = None
    if isinstance(status_payload, dict):
        context = status_payload.get("context") or {}
        if isinstance(context, dict) and context.get("store"):
            current = {
                "store": _public_store_name(context.get("store")),
                "station": str(context.get("role") or context.get("occupation") or ""),
                "date": str(context.get("date") or ""),
            }
        phase = str(status_payload.get("phase") or "")
        network = status_payload.get("network") or {}
        if isinstance(network, dict):
            network_phase = str(network.get("phase") or "")
        extract = status_payload.get("extract") or {}
        if isinstance(extract, dict):
            try:
                extract_percent = float(extract.get("percent") or 0.0)
            except (TypeError, ValueError):
                extract_percent = 0.0
        status_at = _public_timestamp(status_payload.get("ts"))
        try:
            stamp = datetime.fromisoformat(status_at) if status_at else None
            age = (datetime.now(stamp.tzinfo) - stamp).total_seconds() if stamp else -1
            running = 0 <= age <= PARSE_RUNNING_WINDOW_SECONDS
        except (TypeError, ValueError):
            running = False

    return {
        "updatedAt": datetime.now().astimezone().isoformat(timespec="seconds"),
        "statusAt": status_at,
        "running": running,
        "phase": phase,
        "networkPhase": network_phase,
        "extractPercent": round(extract_percent, 1),
        "current": current,
        "done": done,
        "failed": failed,
        "totalDurationMs": total_duration_ms,
        "durationBags": duration_bags,
        "stations": sorted(stations.values(), key=lambda row: (row["store"], row["station"], row["date"])),
    }


def build_public_snapshot(
    source: Path, parse_staging: Path | None = None, processed_root: Path | None = None,
) -> dict[str, Any]:
    """只保留聚合指标，不发送服务器路径、Bag 名称或人员信息。"""
    report = collect_report_data(source)
    totals = report.get("totals") or {}
    layers = report.get("layers") or {}
    snapshot: dict[str, Any] = {
        "generatedAt": report.get("generated_at"),
        "sourceKind": (
            "litchi_data 文件树"
            if source.name == "litchi_data"
            else str(report.get("source_kind") or "workflow")
        ),
        "counts": {
            "discovered": int(totals.get("discovered") or 0),
            "accepted": int(totals.get("accepted") or 0),
            "rejected": int(totals.get("rejected") or 0),
            "deferred": int(totals.get("deferred") or 0),
            "archived": int(totals.get("archived") or 0),
            "processed": int(totals.get("processed") or 0),
            "processingFailed": int(totals.get("processing_failed") or 0),
        },
        "totalBytes": int(report.get("total_bytes") or 0),
        "totalDurationMs": int(report.get("total_duration_ms") or 0),
        "layers": [
            {
                "name": name,
                "fileCount": int((layers.get(name) or {}).get("file_count") or 0),
                "totalBytes": int((layers.get(name) or {}).get("total_bytes") or 0),
            }
            for name in ("raw", "processed", "reports")
        ],
        "routes": [_route_summary(route) for route in report.get("routes") or []],
    }
    if parse_staging is not None:
        snapshot["parse"] = build_parse_ledger(parse_staging, processed_root=processed_root)
    return snapshot


def _push_snapshot_with_curl(endpoint: str, token: str, body: bytes) -> dict[str, Any]:
    """urllib 在本机 TLS 握手被中断时的安全回退，不在进程参数中暴露 token。"""
    with tempfile.TemporaryDirectory(prefix="litchi-report-sync-") as directory:
        root = Path(directory)
        payload_path = root / "snapshot.json"
        config_path = root / "curl.conf"
        payload_path.write_bytes(body)
        escaped_endpoint = endpoint.replace("\\", "\\\\").replace('"', '\\"')
        escaped_token = token.replace("\\", "\\\\").replace('"', '\\"')
        config_path.write_text(
            "\n".join(
                (
                    f'url = "{escaped_endpoint}"',
                    'request = "POST"',
                    f'header = "Authorization: Bearer {escaped_token}"',
                    'header = "Content-Type: application/json; charset=utf-8"',
                )
            )
            + "\n",
            encoding="utf-8",
        )
        try:
            completed = subprocess.run(
                [
                    "curl", "--noproxy", "*", "--silent", "--show-error", "--fail-with-body",
                    "--connect-timeout", "15", "--max-time", "60", "--config", str(config_path),
                    "--data-binary", f"@{payload_path}",
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=True,
                timeout=65,
            )
        except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
            stderr = getattr(error, "stderr", b"") or b""
            detail = stderr.decode("utf-8", errors="replace").strip()
            raise URLError(f"curl fallback failed: {detail or error}") from error
        try:
            return json.loads(completed.stdout.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ValueError("curl fallback returned invalid JSON") from error

def push_snapshot(endpoint: str, token: str, payload: dict[str, Any]) -> dict[str, Any]:
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    request = Request(
        endpoint,
        data=body,
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json; charset=utf-8",
            "User-Agent": "litchi-public-report-sync/1.0",
        },
    )
    try:
        with urlopen(request, timeout=30) as response:
            return json.loads(response.read().decode("utf-8"))
    except URLError as error:
        if "UNEXPECTED_EOF_WHILE_READING" not in str(error):
            raise
        return _push_snapshot_with_curl(endpoint, token, body)


def sync_once(
    source: Path, endpoint: str, token: str, parse_staging: Path | None = None,
    processed_root: Path | None = None,
) -> None:
    started = time.monotonic()
    payload = build_public_snapshot(source, parse_staging=parse_staging, processed_root=processed_root)
    result = push_snapshot(endpoint, token, payload)
    elapsed = time.monotonic() - started
    parse_info = payload.get("parse") or {}
    parse_note = (
        f"，解析台账 {parse_info.get('done', 0)} 已完成 / {parse_info.get('failed', 0)} 失败"
        if parse_info
        else ""
    )
    print(
        f"[public-report] 已同步 {payload['counts']['discovered']} 个 Bag{parse_note}，"
        f"云端接收时间 {result.get('receivedAt', '-')}，耗时 {elapsed:.1f}s",
        flush=True,
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("--endpoint", default=os.environ.get("LITCHI_REPORT_ENDPOINT", ""))
    parser.add_argument("--token", default=os.environ.get("LITCHI_REPORT_TOKEN", ""))
    parser.add_argument("--interval", type=int, default=DEFAULT_INTERVAL_SECONDS)
    parser.add_argument(
        "--parse-staging",
        type=Path,
        default=DEFAULT_PARSE_STAGING,
        help="本地回流解析流水线的暂存目录（含 parse_state.json / pipeline_status.json）",
    )
    parser.add_argument(
        "--processed-root", type=Path, default=DEFAULT_PROCESSED_ROOT,
        help="已挂载的 litchi_processed_data 根目录；用于读取解析结果中的视频长度",
    )
    parser.add_argument("--no-parse", action="store_true", help="不同步本地解析台账")
    parser.add_argument("--once", action="store_true", help="只同步一次后退出")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    source = args.source.expanduser().resolve()
    if not source.is_dir():
        raise SystemExit(f"数据源不存在：{source}")
    if not args.endpoint.startswith("https://"):
        raise SystemExit("必须提供 HTTPS 的 LITCHI_REPORT_ENDPOINT")
    if not args.token:
        raise SystemExit("必须提供 LITCHI_REPORT_TOKEN")

    interval = max(15, args.interval)
    parse_staging = None if args.no_parse else args.parse_staging.expanduser().resolve()
    if parse_staging is not None and not parse_staging.is_dir():
        print(f"[public-report] 解析暂存目录不存在，跳过解析台账：{parse_staging}", flush=True)
        parse_staging = None
    processed_root = None
    if parse_staging is not None:
        candidate = args.processed_root.expanduser().resolve()
        if candidate.is_dir():
            processed_root = candidate
        else:
            print(f"[public-report] 处理结果目录不存在，台账仅同步解析状态：{candidate}", flush=True)
    while True:
        try:
            sync_once(
                source, args.endpoint, args.token, parse_staging=parse_staging,
                processed_root=processed_root,
            )
        except (HTTPError, URLError, TimeoutError, OSError, ValueError) as error:
            print(f"[public-report] 同步失败：{error}", flush=True)
            if args.once:
                return 1
        if args.once:
            return 0
        time.sleep(interval)


if __name__ == "__main__":
    raise SystemExit(main())
