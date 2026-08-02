"""将本地服务器文件树的脱敏统计同步到公网报告网站。"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

try:
    from .html_report import collect_report_data
except ImportError:  # 允许直接运行脚本
    from html_report import collect_report_data

DEFAULT_SOURCE = Path(os.environ.get("LITCHI_DATA_ROOT", "/mnt/litchi_data"))
DEFAULT_INTERVAL_SECONDS = 60


def _route_summary(route: dict[str, Any]) -> dict[str, Any]:
    counts = route.get("counts") or {}
    discovered = int(counts.get("discovered") or 0)
    accepted = int(counts.get("accepted") or 0)
    rejected = int(counts.get("rejected") or 0)
    deferred = int(counts.get("deferred") or 0)
    return {
        "store": str(route.get("store") or "未分类"),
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


def build_public_snapshot(source: Path) -> dict[str, Any]:
    """只保留聚合指标，不发送服务器路径、Bag 名称或人员信息。"""
    report = collect_report_data(source)
    totals = report.get("totals") or {}
    layers = report.get("layers") or {}
    return {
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
    with urlopen(request, timeout=30) as response:
        return json.loads(response.read().decode("utf-8"))


def sync_once(source: Path, endpoint: str, token: str) -> None:
    started = time.monotonic()
    payload = build_public_snapshot(source)
    result = push_snapshot(endpoint, token, payload)
    elapsed = time.monotonic() - started
    print(
        f"[public-report] 已同步 {payload['counts']['discovered']} 个 Bag，"
        f"云端接收时间 {result.get('receivedAt', '-')}，耗时 {elapsed:.1f}s",
        flush=True,
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("--endpoint", default=os.environ.get("LITCHI_REPORT_ENDPOINT", ""))
    parser.add_argument("--token", default=os.environ.get("LITCHI_REPORT_TOKEN", ""))
    parser.add_argument("--interval", type=int, default=DEFAULT_INTERVAL_SECONDS)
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
    while True:
        try:
            sync_once(source, args.endpoint, args.token)
        except (HTTPError, URLError, TimeoutError, OSError, ValueError) as error:
            print(f"[public-report] 同步失败：{error}", flush=True)
            if args.once:
                return 1
        if args.once:
            return 0
        time.sleep(interval)


if __name__ == "__main__":
    raise SystemExit(main())
