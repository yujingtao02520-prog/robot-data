"""生成可离线查看的机器人数据综合 HTML 报告。"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
from html import escape
import json
import os
from pathlib import Path
import re
from typing import Any, Callable, Iterable
import uuid


COUNT_FIELDS = (
    "discovered",
    "accepted",
    "rejected",
    "deferred",
    "archived",
    "processed",
    "processing_failed",
    "validation_accepted",
    "validation_rejected",
)

LEGACY_SESSION_RE = re.compile(r"^camera_glove_recording_(\d{8})_(\d{6})$")
LEGACY_DATE_RE = re.compile(r"^(\d{4})\.(\d{1,2})\.(\d{1,2})$")
LEGACY_BAG_INDEX_RE = re.compile(r"_(\d{3,})\.bag$")
LEGACY_CHECK_DIR_RE = re.compile(r"^(.+)_bag_hand_check$")
LEGACY_STORE_TAG = "（世纪金源店）"


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _safe_json(path: Path) -> dict[str, Any] | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    return value if isinstance(value, dict) else None


def _atomic_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    temporary.write_text(text, encoding="utf-8")
    temporary.replace(path)


def _human_bytes(value: int | float) -> str:
    size = float(value)
    units = ("B", "KB", "MB", "GB", "TB", "PB")
    for unit in units:
        if abs(size) < 1024.0 or unit == units[-1]:
            return f"{size:.1f} {unit}" if unit != "B" else f"{int(size):,} B"
        size /= 1024.0
    return f"{int(value):,} B"


def _human_duration(milliseconds: int | float) -> str:
    seconds = float(milliseconds) / 1000.0
    if seconds <= 0:
        return "-"
    if seconds < 60:
        return f"{seconds:.0f} 秒"
    minutes = seconds / 60
    if minutes < 60:
        return f"{minutes:.1f} 分钟"
    return f"{minutes / 60:.1f} 小时"


def _percent(numerator: int | float, denominator: int | float) -> float:
    return 0.0 if not denominator else float(numerator) / float(denominator) * 100.0


def _empty_counts() -> dict[str, int]:
    return {field: 0 for field in COUNT_FIELDS}


def _route_row(path: Path, payload: dict[str, Any]) -> dict[str, Any]:
    batch = payload.get("batch") or {}
    metadata = batch.get("metadata") or {}
    summary = payload.get("summary") or {}
    counts = _empty_counts()
    for field, value in (summary.get("bag_counts") or {}).items():
        if field in counts:
            counts[field] = int(value or 0)
    sizes = summary.get("bag_size_bytes") or {}
    time_data = summary.get("time") or {}
    return {
        "store": str(metadata.get("store_name") or "未分类"),
        "station": str(metadata.get("location_code") or "未分类"),
        "date": str(metadata.get("collection_date") or "未知日期"),
        "batch_id": str(batch.get("batch_id") or ""),
        "report_path": str(path),
        "generated_at": str(payload.get("generated_at") or ""),
        "counts": counts,
        "size_bytes": int(sizes.get("discovered") or 0),
        "duration_ms": int(time_data.get("bag_duration_ms_total") or 0),
        "file_tree": summary.get("file_tree") or {},
        "bags": list(payload.get("bags") or []),
    }



def _legacy_source_root(workflow_root: Path) -> Path:
    """从旧 analyze.py 中安全读取数据根目录；不加载其 pickle 缓存。"""
    script = workflow_root / "analyze.py"
    readme = workflow_root / "README.md"
    if not script.is_file() or not readme.is_file():
        return workflow_root
    try:
        if script.stat().st_size > 1_000_000:
            return workflow_root
        text = script.read_text(encoding="utf-8")
    except OSError:
        return workflow_root
    match = re.search(r'^ROOT\s*=\s*["\']([^"\']+)["\']\s*$', text, re.MULTILINE)
    if not match:
        return workflow_root
    candidate = Path(match.group(1)).expanduser()
    return candidate.resolve() if candidate.is_dir() else workflow_root


def _legacy_metadata(session: Path) -> tuple[str, str, str]:
    store = station = "未分类"
    date = "未知日期"
    for index, part in enumerate(session.parts):
        if LEGACY_STORE_TAG in part:
            store = part
        match = LEGACY_DATE_RE.fullmatch(part)
        if match:
            date = f"{match.group(1)}-{int(match.group(2)):02d}-{int(match.group(3)):02d}"
            if index:
                station = session.parts[index - 1]
            # 新增门店未必带“（世纪金源店）”后缀；旧数据树的稳定层级是
            # 门店 / 职业中类 / 具体岗位 / 日期 / 录制场次。
            if store == "未分类" and index >= 3:
                store = session.parts[index - 3]
    return store, station, date


def _legacy_routes(source_root: Path) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """兼容旧世纪金源目录：只读取目录、stat 和两类检测结果 JSON。"""
    sessions: dict[Path, dict[str, Any]] = {}
    bags: dict[tuple[Path, int], dict[str, Any]] = {}

    def ensure_session(path: Path) -> dict[str, Any]:
        match = LEGACY_SESSION_RE.fullmatch(path.name)
        return sessions.setdefault(
            path,
            {
                "metadata": _legacy_metadata(path),
                "start": (
                    datetime.strptime("".join(match.groups()), "%Y%m%d%H%M%S").replace(
                        tzinfo=timezone.utc
                    )
                    if match
                    else None
                ),
            },
        )

    def ensure_bag(session: Path, index: int) -> dict[str, Any]:
        ensure_session(session)
        return bags.setdefault(
            (session, index),
            {
                "session": session,
                "index": index,
                "name": f"camera_1_rgb_depth_{index:03d}.bag",
                "size_bytes": 0,
                "modified_at": "",
                "duration_ms": None,
                "decision": None,
            },
        )

    def load_check(directory: Path, check_match: re.Match[str] | None = None) -> None:
        check_match = check_match or LEGACY_CHECK_DIR_RE.fullmatch(directory.name)
        if check_match is None:
            return
        index_match = re.search(r"_(\d+)$", check_match.group(1))
        index = int(index_match.group(1)) if index_match else -1
        session = directory.parent.parent
        bag = ensure_bag(session, index)
        manifest = _safe_json(directory / "bag_frame_manifest.json")
        result = _safe_json(directory / "result_complete.json")
        if manifest and manifest.get("bag_duration_ms") is not None:
            try:
                bag["duration_ms"] = int(manifest["bag_duration_ms"])
            except (TypeError, ValueError):
                pass
        if result:
            decision = result.get("decision")
            if decision == "keep" and bag["decision"] != "discard":
                bag["decision"] = "keep"
            elif decision in ("discard", "reject_entire_video"):
                # 重复检测存在冲突时采用保守口径：任一拒绝即视为坏 Bag。
                bag["decision"] = "discard"

    for dirpath, directories, filenames in os.walk(source_root):
        directory = Path(dirpath)
        for child_name in tuple(directories):
            check_match = LEGACY_CHECK_DIR_RE.fullmatch(child_name)
            if check_match is None:
                continue
            load_check(directory / child_name, check_match)
            directories.remove(child_name)
        if LEGACY_SESSION_RE.fullmatch(directory.name):
            ensure_session(directory)
            for filename in filenames:
                if not filename.endswith(".bag"):
                    continue
                index_match = LEGACY_BAG_INDEX_RE.search(filename)
                index = int(index_match.group(1)) if index_match else -1
                bag = ensure_bag(directory, index)
                path = directory / filename
                try:
                    stat = path.stat()
                except OSError:
                    continue
                bag["name"] = filename
                bag["size_bytes"] = stat.st_size
                bag["modified_at"] = datetime.fromtimestamp(
                    stat.st_mtime, tz=timezone.utc
                ).isoformat()

        check_match = LEGACY_CHECK_DIR_RE.fullmatch(directory.name)
        if check_match is not None:
            directories.clear()
            load_check(directory, check_match)

    if not sessions or not bags:
        return [], {}

    precise = [
        (bag["size_bytes"], bag["duration_ms"])
        for bag in bags.values()
        if bag["size_bytes"] > 0 and bag["duration_ms"]
    ]
    if precise:
        ratio = sum(duration for _size, duration in precise) / sum(
            size for size, _duration in precise
        )
        errors = [
            abs(size * ratio - duration) / duration
            for size, duration in precise
            if duration > 0
        ]
        error_percent = sum(errors) / len(errors) * 100 if errors else None
    else:
        ratio = 121_000 / (1.9 * 1024**3)
        error_percent = None

    grouped: dict[tuple[str, str, str], dict[str, Any]] = {}
    for bag in bags.values():
        session = bag["session"]
        store, station, date = ensure_session(session)["metadata"]
        key = (store, station, date)
        route = grouped.setdefault(
            key,
            {
                "store": store,
                "station": station,
                "date": date,
                "batch_id": f"{store}_{station}_{date}",
                "report_path": "",
                "generated_at": "",
                "counts": _empty_counts(),
                "size_bytes": 0,
                "duration_ms": 0,
                "file_tree": {
                    "raw": {"file_count": 0, "total_bytes": 0},
                    "processed": {"file_count": 0, "total_bytes": 0},
                    "reports": {"file_count": 0, "total_bytes": 0},
                },
                "bags": [],
            },
        )
        duration_ms = int(bag["duration_ms"] or bag["size_bytes"] * ratio)
        decision = bag["decision"]
        detected = bag["duration_ms"] is not None or decision is not None
        quality = (
            "accepted" if decision == "keep"
            else "rejected" if decision == "discard"
            else "pending"
        )
        route["counts"]["discovered"] += 1
        route["counts"]["archived"] += 1
        route["counts"]["processed"] += int(detected)
        route["counts"]["accepted"] += int(decision == "keep")
        route["counts"]["rejected"] += int(decision == "discard")
        route["counts"]["validation_accepted"] += int(decision == "keep")
        route["counts"]["validation_rejected"] += int(decision == "discard")
        route["size_bytes"] += bag["size_bytes"]
        route["duration_ms"] += duration_ms
        route["file_tree"]["raw"]["file_count"] += 1
        route["file_tree"]["raw"]["total_bytes"] += bag["size_bytes"]
        route["file_tree"]["processed"]["file_count"] += int(detected)
        route["bags"].append(
            {
                "source_relative_path": f"{session.name}/{bag['name']}",
                "file_name": bag["name"],
                "file_size_bytes": bag["size_bytes"],
                "modified_at": bag["modified_at"],
                "bag_duration_ms": duration_ms,
                "quality_status": quality,
                "quality_reason": (
                    f"旧工作流手检结果：{decision}" if decision else "尚未生成手检结果"
                ),
                "archive_status": "already_present",
                "processing_status": "succeeded" if detected else "pending",
                "validation_status": (
                    "accepted" if decision == "keep"
                    else "rejected" if decision == "discard"
                    else "pending"
                ),
                "error": "",
            }
        )

    return (
        sorted(
            grouped.values(),
            key=lambda item: (item["store"], item["station"], item["date"]),
        ),
        {
            "precise_bag_count": len(precise),
            "estimated_bag_count": len(bags) - len(precise),
            "seconds_per_gb": ratio * 1024**3 / 1000,
            "estimation_error_percent": error_percent,
        },
    )


def _synthetic_routes(server_root: Path) -> list[dict[str, Any]]:
    grouped: dict[tuple[str, str], dict[str, Any]] = {}
    raw_root = server_root / "raw"
    if raw_root.is_dir():
        for bag in raw_root.rglob("*.bag"):
            if not bag.is_file():
                continue
            relative = bag.relative_to(raw_root)
            if len(relative.parts) < 2:
                continue
            route_key = (relative.parts[0], relative.parts[1])
            row = grouped.setdefault(
                route_key,
                {
                    "store": route_key[0],
                    "station": "未分类",
                    "date": route_key[1],
                    "batch_id": "",
                    "report_path": "",
                    "generated_at": "",
                    "counts": _empty_counts(),
                    "size_bytes": 0,
                    "duration_ms": 0,
                    "file_tree": {},
                    "bags": [],
                },
            )
            size = bag.stat().st_size
            row["size_bytes"] += size
            row["counts"]["discovered"] += 1
            row["counts"]["accepted"] += 1
            row["counts"]["archived"] += 1
            row["bags"].append(
                {
                    "source_relative_path": str(Path(*relative.parts[2:])),
                    "file_name": bag.name,
                    "file_size_bytes": size,
                    "modified_at": datetime.fromtimestamp(
                        bag.stat().st_mtime, tz=timezone.utc
                    ).isoformat(),
                    "bag_duration_ms": None,
                    "quality_status": "accepted",
                    "quality_reason": "从 raw 文件树恢复",
                    "archive_status": "already_present",
                    "processing_status": "pending",
                    "validation_status": "pending",
                    "error": "",
                }
            )

    processed_root = server_root / "processed"
    if processed_root.is_dir():
        for manifest_path in processed_root.rglob("manifest.json"):
            relative = manifest_path.parent.relative_to(processed_root)
            if len(relative.parts) < 2:
                continue
            route_key = (relative.parts[0], relative.parts[1])
            row = grouped.setdefault(
                route_key,
                {
                    "store": route_key[0],
                    "station": "未分类",
                    "date": route_key[1],
                    "batch_id": "",
                    "report_path": "",
                    "generated_at": "",
                    "counts": _empty_counts(),
                    "size_bytes": 0,
                    "duration_ms": 0,
                    "file_tree": {},
                    "bags": [],
                },
            )
            manifest = _safe_json(manifest_path) or {}
            if manifest.get("status") == "succeeded":
                row["counts"]["processed"] += 1
            else:
                row["counts"]["processing_failed"] += 1
    return sorted(grouped.values(), key=lambda item: (item["store"], item["date"]))


def collect_report_data(server_root: Path) -> dict[str, Any]:
    """读取新工作流状态，也兼容旧世纪金源目录结构。"""
    server_root = server_root.expanduser().resolve()
    source_root = server_root
    source_kind = "workflow"
    duration_estimation: dict[str, Any] = {}
    reports_root = server_root / "reports"
    routes: list[dict[str, Any]] = []
    if reports_root.is_dir():
        for path in sorted(reports_root.rglob("workflow_status.json")):
            payload = _safe_json(path)
            if payload is not None:
                routes.append(_route_row(path, payload))
    if not routes:
        routes = _synthetic_routes(server_root)
    if not routes:
        source_root = _legacy_source_root(server_root)
        routes, duration_estimation = _legacy_routes(source_root)
        if routes:
            source_kind = "legacy_shijijingyuan"

    totals = _empty_counts()
    total_bytes = total_duration_ms = 0
    for route in routes:
        total_bytes += route["size_bytes"]
        total_duration_ms += route["duration_ms"]
        for field in COUNT_FIELDS:
            totals[field] += route["counts"][field]

    layer_totals: dict[str, dict[str, int]] = {
        layer: {"file_count": 0, "total_bytes": 0}
        for layer in ("raw", "processed", "reports")
    }
    for route in routes:
        for layer in layer_totals:
            stats = route["file_tree"].get(layer) or {}
            layer_totals[layer]["file_count"] += int(stats.get("file_count") or 0)
            layer_totals[layer]["total_bytes"] += int(stats.get("total_bytes") or 0)

    return {
        "server_root": str(server_root),
        "source_root": str(source_root),
        "source_kind": source_kind,
        "generated_at": _now(),
        "routes": routes,
        "totals": totals,
        "total_bytes": total_bytes,
        "total_duration_ms": total_duration_ms,
        "layers": layer_totals,
        "duration_estimation": duration_estimation,
    }


def _aggregate(
    routes: list[dict[str, Any]],
    key: Callable[[dict[str, Any]], str],
) -> list[dict[str, Any]]:
    grouped: dict[str, dict[str, Any]] = {}
    for route in routes:
        name = key(route)
        item = grouped.setdefault(
            name,
            {
                "name": name,
                "routes": 0,
                "counts": _empty_counts(),
                "size_bytes": 0,
                "duration_ms": 0,
            },
        )
        item["routes"] += 1
        item["size_bytes"] += route["size_bytes"]
        item["duration_ms"] += route["duration_ms"]
        for field in COUNT_FIELDS:
            item["counts"][field] += route["counts"][field]
    return sorted(
        grouped.values(),
        key=lambda item: (-item["counts"]["discovered"], item["name"]),
    )


def _session_rows(routes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    for route in routes:
        for bag in route["bags"]:
            relative = Path(str(bag.get("source_relative_path") or bag.get("file_name") or ""))
            session = str(relative.parent)
            if session in ("", "."):
                session = "根目录"
            key = (route["store"], route["station"], route["date"], session)
            item = grouped.setdefault(
                key,
                {
                    "store": route["store"],
                    "station": route["station"],
                    "date": route["date"],
                    "session": session,
                    "bag_count": 0,
                    "size_bytes": 0,
                    "duration_ms": 0,
                    "accepted": 0,
                    "rejected": 0,
                    "deferred": 0,
                    "archived": 0,
                    "processed": 0,
                    "validated": 0,
                    "issues": 0,
                    "first_modified": "",
                    "last_modified": "",
                },
            )
            item["bag_count"] += 1
            item["size_bytes"] += int(bag.get("file_size_bytes") or 0)
            item["duration_ms"] += int(bag.get("bag_duration_ms") or 0)
            quality = str(bag.get("quality_status") or "")
            if quality in ("accepted", "rejected", "deferred"):
                item[quality] += 1
            if bag.get("archive_status") in ("copied", "already_present"):
                item["archived"] += 1
            if bag.get("processing_status") == "succeeded":
                item["processed"] += 1
            if bag.get("validation_status") == "accepted":
                item["validated"] += 1
            if (
                quality in ("rejected", "deferred")
                or bag.get("processing_status") == "failed"
                or bag.get("validation_status") in ("rejected", "failed")
                or bag.get("error")
            ):
                item["issues"] += 1
            modified = str(bag.get("modified_at") or "")
            if modified:
                if not item["first_modified"] or modified < item["first_modified"]:
                    item["first_modified"] = modified
                if not item["last_modified"] or modified > item["last_modified"]:
                    item["last_modified"] = modified
    return sorted(
        grouped.values(),
        key=lambda item: (item["date"], item["store"], item["station"], item["session"]),
        reverse=True,
    )


def _bad_bags(routes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for route in routes:
        for bag in route["bags"]:
            if (
                bag.get("quality_status") not in ("rejected", "deferred")
                and bag.get("processing_status") != "failed"
                and bag.get("validation_status") not in ("rejected", "failed")
                and not bag.get("error")
            ):
                continue
            rows.append(
                {
                    "store": route["store"],
                    "station": route["station"],
                    "date": route["date"],
                    "file": str(
                        bag.get("source_relative_path") or bag.get("file_name") or ""
                    ),
                    "size_bytes": int(bag.get("file_size_bytes") or 0),
                    "quality": str(bag.get("quality_status") or ""),
                    "processing": str(bag.get("processing_status") or ""),
                    "validation": str(bag.get("validation_status") or ""),
                    "reason": str(
                        bag.get("error") or bag.get("quality_reason") or "未说明"
                    ),
                }
            )
    return rows


def _horizontal_chart(items: list[dict[str, Any]], value_key: str, label: str) -> str:
    items = items[:12]
    if not items:
        return '<p class="note">暂无可绘制数据。</p>'
    width, label_width, plot_width, row_height = 760, 190, 520, 34
    height = 34 + len(items) * row_height
    maximum = max(float(item[value_key]) for item in items) or 1.0
    rows: list[str] = [
        f'<svg class="chart" viewBox="0 0 {width} {height}" role="img" '
        f'aria-label="{escape(label)}"><title>{escape(label)}</title>'
    ]
    for index, item in enumerate(items):
        y = 24 + index * row_height
        bar_width = float(item[value_key]) / maximum * plot_width
        if value_key == "size_bytes":
            value = _human_bytes(item[value_key])
        elif value_key == "duration_ms":
            value = _human_duration(item[value_key])
        else:
            value = f"{int(item[value_key]):,}"
        rows.extend(
            [
                f'<text x="{label_width - 10}" y="{y + 15}" text-anchor="end">'
                f'{escape(str(item["name"]))}</text>',
                f'<rect class="bar-track" x="{label_width}" y="{y}" width="{plot_width}" height="20"/>',
                f'<rect class="bar" x="{label_width}" y="{y}" width="{bar_width:.1f}" height="20">'
                f"<title>{escape(str(item['name']))}: {escape(value)}</title></rect>",
                f'<text x="{min(label_width + bar_width + 8, width - 4):.1f}" '
                f'y="{y + 15}">{escape(value)}</text>',
            ]
        )
    rows.append("</svg>")
    return "".join(rows)


def _vertical_chart(items: list[dict[str, Any]], label: str) -> str:
    if not items:
        return '<p class="note">暂无可绘制数据。</p>'
    items = sorted(items, key=lambda item: item["name"])
    width, height, left, top, bottom = 760, 300, 48, 22, 58
    plot_height = height - top - bottom
    slot = (width - left - 16) / max(1, len(items))
    bar_width = max(4.0, slot * 0.62)
    maximum = max(item["counts"]["discovered"] for item in items) or 1
    parts = [
        f'<svg class="chart" viewBox="0 0 {width} {height}" role="img" '
        f'aria-label="{escape(label)}"><title>{escape(label)}</title>',
        f'<line class="axis" x1="{left}" y1="{top + plot_height}" '
        f'x2="{width - 10}" y2="{top + plot_height}"/>',
    ]
    for index, item in enumerate(items):
        value = item["counts"]["discovered"]
        bar_height = value / maximum * plot_height
        x = left + index * slot + (slot - bar_width) / 2
        y = top + plot_height - bar_height
        short_label = item["name"][5:] if len(item["name"]) >= 10 else item["name"]
        parts.extend(
            [
                f'<rect class="bar" x="{x:.1f}" y="{y:.1f}" width="{bar_width:.1f}" '
                f'height="{bar_height:.1f}"><title>{escape(item["name"])}: {value:,} Bag</title></rect>',
                f'<text class="axis-label" x="{x + bar_width / 2:.1f}" y="{height - 16}" '
                f'text-anchor="end" transform="rotate(-45 {x + bar_width / 2:.1f} {height - 16})">'
                f"{escape(short_label)}</text>",
            ]
        )
    parts.append("</svg>")
    return "".join(parts)


def _summary_table(
    items: list[dict[str, Any]],
    dimension: str,
    *,
    process_label: str = "已提取",
    validation_label: str = "验收通过",
    quality_label: str = "合格",
) -> str:
    rows = []
    for item in items:
        counts = item["counts"]
        rows.append(
            "<tr>"
            f"<td>{escape(item['name'])}</td>"
            f"<td class=\"num\">{item['routes']:,}</td>"
            f"<td class=\"num\">{counts['discovered']:,}</td>"
            f"<td class=\"num\">{counts['accepted']:,}</td>"
            f"<td class=\"num\">{counts['rejected'] + counts['deferred']:,}</td>"
            f"<td class=\"num\">{counts['archived']:,}</td>"
            f"<td class=\"num\">{counts['processed']:,}</td>"
            f"<td class=\"num\">{counts['validation_accepted']:,}</td>"
            f"<td class=\"num\">{_human_bytes(item['size_bytes'])}</td>"
            "</tr>"
        )
    return (
        '<div class="table-wrap"><table class="data-table sortable">'
        f"<thead><tr><th>{escape(dimension)}</th><th class=\"num\">批次</th>"
        f'<th class="num">Bag</th><th class="num">{escape(quality_label)}</th>'
        '<th class="num">异常</th><th class="num">已归档</th>'
        f'<th class="num">{escape(process_label)}</th>'
        f'<th class="num">{escape(validation_label)}</th>'
        '<th class="num">大小</th></tr></thead><tbody>'
        + "".join(rows)
        + "</tbody></table></div>"
    )


def _option_values(values: Iterable[str]) -> str:
    return '<option value="">全部</option>' + "".join(
        f'<option value="{escape(value, quote=True)}">{escape(value)}</option>'
        for value in sorted(set(values))
    )


def render_html_report(
    data: dict[str, Any],
    auto_reload_seconds: int | None = None,
) -> str:
    routes = data["routes"]
    totals = data["totals"]
    legacy = data.get("source_kind") == "legacy_shijijingyuan"
    title = "世纪金源餐饮数据 · 综合分析报告" if legacy else "机器人数据 · 综合分析报告"
    process_label = "已检测" if legacy else "已提取"
    process_rate_label = "检测完成率" if legacy else "提取完成率"
    validation_label = "keep" if legacy else "验收通过"
    quality_label = "keep" if legacy else "合格"
    completed_state = "已保留" if legacy else "已验收"
    processed_state = "已检测" if legacy else "已提取"
    duration_label = "总拍摄时长（含估算）" if legacy else "已知拍摄时长"
    source_note = (
        "旧世纪金源文件树（只读扫描目录、Bag 大小和检测 JSON）"
        if legacy
        else "工作流状态、raw 文件树与 processed Manifest"
    )
    estimation = data.get("duration_estimation") or {}
    if legacy:
        error = estimation.get("estimation_error_percent")
        duration_note = (
            f"{estimation.get('precise_bag_count', 0):,} 个 Bag 使用检测 Manifest 精确时长；"
            f"其余 {estimation.get('estimated_bag_count', 0):,} 个按 "
            f"{estimation.get('seconds_per_gb', 0):.1f} 秒/GB 估算"
            + (f"，Manifest 子集自检误差 {error:.1f}%" if error is not None else "")
            + "。"
        )
    else:
        duration_note = "时长只累计 SDK 已识别的 Bag 时长，不对未知时长做估算。"
    by_store = _aggregate(routes, lambda item: item["store"])
    by_station = _aggregate(routes, lambda item: item["station"])
    by_date = _aggregate(routes, lambda item: item["date"])
    sessions = _session_rows(routes)
    bad_bags = _bad_bags(routes)
    stores = sorted({item["store"] for item in sessions})
    stations = sorted({item["station"] for item in sessions})

    session_rows = []
    for item in sessions:
        state = "有问题" if item["issues"] else (
            completed_state if item["validated"] == item["bag_count"] and item["bag_count"] else
            processed_state if item["processed"] == item["bag_count"] and item["bag_count"] else
            "已归档" if item["archived"] == item["bag_count"] and item["bag_count"] else
            "处理中"
        )
        session_rows.append(
            f'<tr data-store="{escape(item["store"], quote=True)}" '
            f'data-station="{escape(item["station"], quote=True)}" '
            f'data-state="{escape(state, quote=True)}">'
            f"<td>{escape(item['store'])}</td><td>{escape(item['station'])}</td>"
            f"<td>{escape(item['date'])}</td><td>{escape(item['session'])}</td>"
            f"<td>{escape(item['first_modified'][:16].replace('T', ' '))}</td>"
            f"<td class=\"num\">{item['bag_count']:,}</td>"
            f"<td class=\"num\">{_human_bytes(item['size_bytes'])}</td>"
            f"<td class=\"num\">{item['archived']:,}</td>"
            f"<td class=\"num\">{item['processed']:,}</td>"
            f"<td class=\"num\">{item['validated']:,}</td>"
            f"<td class=\"num\">{item['issues']:,}</td><td>{escape(state)}</td></tr>"
        )

    bad_rows = [
        "<tr>"
        f"<td>{escape(item['store'])}</td><td>{escape(item['station'])}</td>"
        f"<td>{escape(item['date'])}</td><td>{escape(item['file'])}</td>"
        f"<td class=\"num\">{_human_bytes(item['size_bytes'])}</td>"
        f"<td>{escape(item['quality'])}</td><td>{escape(item['processing'])}</td>"
        f"<td>{escape(item['validation'])}</td><td>{escape(item['reason'])}</td>"
        "</tr>"
        for item in bad_bags
    ]

    discovered = totals["discovered"]
    processed_rate = _percent(totals["processed"], discovered)
    validation_rate = _percent(totals["validation_accepted"], totals["processed"])
    layer_names = (
        {"raw": "原始 Bag", "processed": "检测 Manifest", "reports": "流程报告"}
        if legacy else
        {"raw": "raw", "processed": "processed", "reports": "reports"}
    )
    layer_cards = "".join(
        '<div class="kpi"><div class="kpi-v">{files:,}</div>'
        '<div class="kpi-l">{name} 文件 · {size}</div></div>'.format(
            files=data["layers"][layer]["file_count"],
            name=layer_names[layer],
            size=_human_bytes(data["layers"][layer]["total_bytes"]),
        )
        for layer in ("raw", "processed", "reports")
    )
    state_values = ["处理中", "已归档", processed_state, completed_state, "有问题"]
    reload_seconds = (
        max(5, int(auto_reload_seconds))
        if auto_reload_seconds is not None
        else None
    )
    reload_meta = (
        f'<meta http-equiv="refresh" content="{reload_seconds}"/>'
        if reload_seconds is not None
        else ""
    )
    reload_note = (
        f"；浏览器每 {reload_seconds} 秒自动重新载入此报告"
        if reload_seconds is not None
        else ""
    )

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
{reload_meta}
<title>{escape(title)}</title>
<style>
:root{{--bg:#f9f9f7;--surface:#fcfcfb;--ink:#0b0b0b;--ink2:#52514e;--muted:#898781;
--grid:#e1e0d9;--axis:#c3c2b7;--blue:#2a78d6;--red:#b42318;--border:rgba(11,11,11,.10);}}
*{{box-sizing:border-box}} html{{scroll-behavior:smooth}}
body{{margin:0;background:var(--bg);color:var(--ink);font-family:"Noto Sans CJK SC",system-ui,-apple-system,"Segoe UI",sans-serif;line-height:1.55}}
header{{padding:28px 40px 18px;border-bottom:1px solid var(--border);background:var(--surface)}}
h1{{margin:0 0 6px;font-size:24px}} .meta{{color:var(--ink2);font-size:13px}}
.summary{{display:flex;gap:14px;flex-wrap:wrap;margin-top:10px;color:var(--ink2);font-size:13px}}
.note{{color:var(--muted);font-size:12px}}
nav{{position:sticky;top:0;z-index:5;background:var(--surface);border-bottom:1px solid var(--border);padding:10px 40px;display:flex;gap:18px;flex-wrap:wrap;font-size:13px}}
nav a{{color:var(--ink2);text-decoration:none}} nav a:hover{{color:var(--blue)}}
main{{max-width:1240px;margin:0 auto;padding:24px 40px 80px}}
section{{background:var(--surface);border:1px solid var(--border);border-radius:10px;padding:20px 24px;margin-bottom:22px}}
section h2{{margin:0 0 14px;font-size:17px}}
.kpis{{display:grid;grid-template-columns:repeat(auto-fit,minmax(135px,1fr));gap:12px;margin-bottom:18px}}
.kpi{{border:1px solid var(--border);border-radius:10px;padding:14px 16px;background:var(--bg)}}
.kpi-v{{font-size:22px;font-weight:700;color:var(--blue);font-variant-numeric:tabular-nums}}
.kpi-l{{color:var(--muted);font-size:12px;margin-top:2px}}
.two-col{{display:grid;grid-template-columns:1fr 1fr;gap:20px}}
.chart{{display:block;width:100%;height:auto;overflow:visible}}
.chart text{{font:12px system-ui,sans-serif;fill:var(--ink2)}} .chart .axis-label{{font-size:10px}}
.bar{{fill:var(--blue)}} .bar-track{{fill:var(--grid)}} .axis{{stroke:var(--axis);stroke-width:1}}
.progress-grid{{display:grid;grid-template-columns:repeat(3,1fr);gap:18px}}
.progress-label{{display:flex;justify-content:space-between;font-size:13px;margin-bottom:6px}}
.progress-track{{height:12px;background:var(--grid);border-radius:999px;overflow:hidden}}
.progress-value{{height:100%;background:var(--blue)}}
.filter-row{{margin-bottom:10px;font-size:13px;color:var(--ink2);display:flex;gap:16px;align-items:center;flex-wrap:wrap}}
.filter-row select{{padding:5px 9px;border:1px solid var(--axis);border-radius:6px;background:var(--surface);font:inherit}}
.table-wrap{{overflow-x:auto}}
.data-table{{border-collapse:collapse;width:100%;font-size:13px;margin-top:10px}}
.data-table th,.data-table td{{border-bottom:1px solid var(--grid);padding:7px 10px;text-align:left;white-space:nowrap}}
.data-table th{{color:var(--ink2);font-weight:600;cursor:pointer;user-select:none;background:var(--bg)}}
.data-table th:hover{{color:var(--blue)}} .data-table td.num,.data-table th.num{{text-align:right;font-variant-numeric:tabular-nums}}
.data-table tbody tr:hover{{background:rgba(42,120,214,.05)}} .problem{{color:var(--red)}}
footer{{text-align:center;color:var(--muted);font-size:12px;padding:20px}}
@media(max-width:820px){{header,nav{{padding-left:18px;padding-right:18px}}main{{padding:18px 12px 60px}}section{{padding:16px 14px}}.two-col,.progress-grid{{grid-template-columns:1fr}}}}
</style>
</head>
<body>
<header>
<h1>{escape(title)}</h1>
<div class="meta">数据源（只读）：<b>{escape(data.get("source_root") or data["server_root"])}</b>　·　生成于 <b>{escape(data["generated_at"])}</b></div>
<div class="summary">{len(by_store):,} 店 · {len(by_station):,} 摊位 · {len(sessions):,} 场次 · {discovered:,} Bag · {_human_duration(data["total_duration_ms"])} · {_human_bytes(data["total_bytes"])}</div>
<div class="note">统计来源：{escape(source_note)}；{escape(duration_note)}{escape(reload_note)}</div>
</header>
<nav><a href="#overview">概览</a><a href="#store">按店铺</a><a href="#station">按摊位</a><a href="#date">按日期</a><a href="#progress">处理进度</a><a href="#sessions">场次明细</a><a href="#issues">异常 Bag</a></nav>
<main>
<section id="overview"><h2>概览</h2>
<div class="kpis">
<div class="kpi"><div class="kpi-v">{len(by_store):,}</div><div class="kpi-l">店铺</div></div>
<div class="kpi"><div class="kpi-v">{len(by_station):,}</div><div class="kpi-l">摊位</div></div>
<div class="kpi"><div class="kpi-v">{len(sessions):,}</div><div class="kpi-l">录制场次</div></div>
<div class="kpi"><div class="kpi-v">{discovered:,}</div><div class="kpi-l">Bag 文件</div></div>
<div class="kpi"><div class="kpi-v">{_human_duration(data["total_duration_ms"])}</div><div class="kpi-l">{escape(duration_label)}</div></div>
<div class="kpi"><div class="kpi-v">{_human_bytes(data["total_bytes"])}</div><div class="kpi-l">Bag 总大小</div></div>
<div class="kpi"><div class="kpi-v">{processed_rate:.1f}%</div><div class="kpi-l">{escape(process_rate_label)}</div></div>
</div>
<div class="kpis">{layer_cards}</div>
<div class="two-col">{_horizontal_chart(by_store, "duration_ms", f"按店铺 · {duration_label}")} {_vertical_chart(by_date, "按日期 · Bag 数")}</div>
</section>
<section id="store"><h2>按店铺</h2>{_summary_table(by_store, "店铺", process_label=process_label, validation_label=validation_label, quality_label=quality_label)}</section>
<section id="station"><h2>按摊位</h2>{_summary_table(by_station, "摊位", process_label=process_label, validation_label=validation_label, quality_label=quality_label)}</section>
<section id="date"><h2>按日期</h2>{_summary_table(sorted(by_date, key=lambda item:item["name"]), "日期", process_label=process_label, validation_label=validation_label, quality_label=quality_label)}</section>
<section id="progress"><h2>处理进度</h2>
<div class="progress-grid">
<div><div class="progress-label"><span>{escape(quality_label)} 率</span><b>{_percent(totals["accepted"], discovered):.1f}%</b></div><div class="progress-track"><div class="progress-value" style="width:{_percent(totals["accepted"], discovered):.2f}%"></div></div></div>
<div><div class="progress-label"><span>{escape(process_rate_label)}</span><b>{processed_rate:.1f}%</b></div><div class="progress-track"><div class="progress-value" style="width:{processed_rate:.2f}%"></div></div></div>
<div><div class="progress-label"><span>{escape(validation_label)} 率（{escape(process_label)}）</span><b>{validation_rate:.1f}%</b></div><div class="progress-track"><div class="progress-value" style="width:{validation_rate:.2f}%"></div></div></div>
</div>
<p class="note">{totals["rejected"]:,} 个坏 Bag，{totals["deferred"]:,} 个待复核 Bag，{totals["processing_failed"]:,} 个处理失败，{totals["validation_rejected"]:,} 个未通过。</p>
</section>
<section id="sessions"><h2>场次明细</h2>
<div class="filter-row"><label>店铺 <select id="store-filter">{_option_values(stores)}</select></label><label>摊位 <select id="station-filter">{_option_values(stations)}</select></label><label>状态 <select id="state-filter">{_option_values(state_values)}</select></label><span id="session-count">显示 {len(sessions):,} / {len(sessions):,} 场</span></div>
<div class="table-wrap"><table id="session-table" class="data-table sortable"><thead><tr><th>店铺</th><th>摊位</th><th>日期</th><th>场次</th><th>首个文件时间</th><th class="num">Bag</th><th class="num">大小</th><th class="num">归档</th><th class="num">{escape(process_label)}</th><th class="num">{escape(validation_label)}</th><th class="num">问题</th><th>状态</th></tr></thead><tbody>{"".join(session_rows)}</tbody></table></div>
</section>
<section id="issues"><h2>异常 Bag</h2>
<p class="note">{("旧手检 decision 为 reject_entire_video 的 Bag。" if legacy else "包含入库拒绝、文件未稳定、提取失败、验收未通过及其他带错误信息的 Bag。")}</p>
<div class="table-wrap"><table class="data-table sortable"><thead><tr><th>店铺</th><th>摊位</th><th>日期</th><th>文件</th><th class="num">大小</th><th>质检</th><th>{escape(process_label)}</th><th>{escape(validation_label)}</th><th>原因</th></tr></thead><tbody>{"".join(bad_rows) if bad_rows else '<tr><td colspan="9">暂无异常记录</td></tr>'}</tbody></table></div>
</section>
</main>
<footer>{escape(title)} · 单文件离线报告</footer>
<script>
(function(){{
  function value(text){{var cleaned=text.trim().replace(/,/g,"");var number=parseFloat(cleaned);return Number.isNaN(number)?text.trim():number;}}
  document.querySelectorAll("table.sortable thead th").forEach(function(th){{
    th.addEventListener("click",function(){{
      var table=th.closest("table"),body=table.querySelector("tbody"),rows=Array.from(body.querySelectorAll("tr"));
      var index=Array.from(th.parentElement.children).indexOf(th);
      var ascending=th.dataset.order!=="asc";table.querySelectorAll("th").forEach(function(item){{delete item.dataset.order;}});
      th.dataset.order=ascending?"asc":"desc";
      rows.sort(function(a,b){{var ac=a.children[index],bc=b.children[index];var av=value(ac?ac.textContent:""),bv=value(bc?bc.textContent:"");var result=typeof av==="number"&&typeof bv==="number"?av-bv:String(av).localeCompare(String(bv),"zh-CN");return ascending?result:-result;}});
      rows.forEach(function(row){{body.appendChild(row);}});
    }});
  }});
  var store=document.getElementById("store-filter"),station=document.getElementById("station-filter"),state=document.getElementById("state-filter"),counter=document.getElementById("session-count");
  function apply(){{
    var visible=0,rows=document.querySelectorAll("#session-table tbody tr");
    rows.forEach(function(row){{var show=(!store.value||row.dataset.store===store.value)&&(!station.value||row.dataset.station===station.value)&&(!state.value||row.dataset.state===state.value);row.hidden=!show;if(show)visible++;}});
    counter.textContent="显示 "+visible.toLocaleString()+" / "+rows.length.toLocaleString()+" 场";
  }}
  [store,station,state].forEach(function(select){{select.addEventListener("change",apply);}});
}})();
</script>
</body>
</html>
"""


def generate_html_report(
    server_root: Path,
    output_path: Path | None = None,
    *,
    auto_reload_seconds: int | None = None,
) -> Path:
    data = collect_report_data(server_root)
    destination = (
        output_path.expanduser().resolve()
        if output_path is not None
        else Path(data["server_root"]) / "reports" / "report.html"
    )
    _atomic_text(
        destination,
        render_html_report(data, auto_reload_seconds=auto_reload_seconds),
    )
    return destination
