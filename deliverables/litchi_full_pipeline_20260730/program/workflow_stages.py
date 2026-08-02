"""可选择、可恢复的全流程阶段执行器。

阶段固定按 intake -> archive -> extract -> validate -> analyze 顺序执行。
未选择上游阶段时，会从状态报告、raw 文件树或 processed manifest 恢复输入。
"""
from __future__ import annotations

import copy
from pathlib import Path
import json
import time
from typing import Any, Callable, Iterable

from program.extractor import ExtractOptions, extract_bag
from program.html_report import generate_html_report
from program.workflow import (
    BagQualityOptions,
    WorkflowConfig,
    WorkflowRoute,
    _atomic_json,
    _companion_intrinsics_path,
    _copy_file_atomically,
    _existing_successful_manifest,
    _file_tree_statistics,
    _now,
    _route_roots,
    _summary,
    _validate_export,
    _write_global_summary,
    _write_route_report,
    inspect_bag,
)


STAGE_ORDER = ("intake", "archive", "extract", "validate", "analyze")
STAGE_LABELS = {
    "intake": "入库质检",
    "archive": "分类归档",
    "extract": "D2C 提取",
    "validate": "输出验收",
    "analyze": "统计分析",
}
ProgressCallback = Callable[[str], None]


def normalize_stages(stages: Iterable[str] | None) -> tuple[str, ...]:
    if stages is None:
        return STAGE_ORDER
    requested = {str(stage).strip().lower() for stage in stages if str(stage).strip()}
    unknown = requested.difference(STAGE_ORDER)
    if unknown:
        raise ValueError(f"未知工作流阶段：{', '.join(sorted(unknown))}")
    if not requested:
        raise ValueError("至少选择一个工作流阶段")
    return tuple(stage for stage in STAGE_ORDER if stage in requested)


def _empty_record(relative: Path) -> dict[str, Any]:
    return {
        "source_path": "",
        "source_relative_path": str(relative),
        "file_name": relative.name,
        "file_size_bytes": 0,
        "modified_at": None,
        "bag_duration_ms": None,
        "quality_status": "pending",
        "quality_reason": "",
        "sdk_probe": None,
        "archive_status": "pending",
        "archive_path": "",
        "archive_sidecar_path": "",
        "processing_status": "pending",
        "output_dir": "",
        "manifest_path": "",
        "validation_status": "pending",
        "validation_path": "",
        "analysis_status": "pending",
        "analysis_path": "",
        "error": "",
    }


def _load_records(report_root: Path) -> list[dict[str, Any]]:
    path = report_root / "workflow_status.json"
    if not path.is_file():
        return []
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return []
    records = payload.get("bags")
    return list(records) if isinstance(records, list) else []


def _record_map(records: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {
        str(item.get("source_relative_path") or item.get("file_name") or index): item
        for index, item in enumerate(records)
    }


def _discover_existing_artifacts(
    roots: dict[str, Path],
    records: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """用 raw Bag 和 processed manifest 补全独立阶段所需输入。"""
    items = _record_map(records)

    if roots["raw"].is_dir():
        for bag in sorted(roots["raw"].rglob("*.bag")):
            relative = bag.relative_to(roots["raw"])
            key = str(relative)
            item = items.get(key)
            if item is None:
                item = inspect_bag(
                    bag,
                    BagQualityOptions(sdk_probe=False),
                    skip_sdk_probe=True,
                )
                item["source_relative_path"] = key
                items[key] = item
            item["quality_status"] = "accepted"
            item["archive_status"] = "already_present"
            item["archive_path"] = str(bag.resolve())
            item["file_size_bytes"] = bag.stat().st_size
            item.setdefault("analysis_status", "pending")
            item.setdefault("analysis_path", "")

    if roots["processed"].is_dir():
        for manifest_path in sorted(roots["processed"].rglob("manifest.json")):
            output_dir = manifest_path.parent
            relative_output = output_dir.relative_to(roots["processed"])
            relative_bag = relative_output.with_suffix(".bag")
            key = str(relative_bag)
            item = items.get(key)
            if item is None:
                item = _empty_record(relative_bag)
                items[key] = item
            item["output_dir"] = str(output_dir.resolve())
            item["manifest_path"] = str(manifest_path.resolve())
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except Exception as exc:
                item["processing_status"] = "failed"
                item["error"] = f"manifest 无法读取：{exc}"
            else:
                item["processing_status"] = (
                    "succeeded"
                    if manifest.get("status") == "succeeded"
                    else str(manifest.get("status") or "failed")
                )
            item.setdefault("analysis_status", "pending")
            item.setdefault("analysis_path", "")

    return [items[key] for key in sorted(items)]


def _merge_downstream(
    scanned: list[dict[str, Any]],
    existing: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    existing_by_path = _record_map(existing)
    preserved = (
        "archive_status",
        "archive_path",
        "archive_sidecar_path",
        "processing_status",
        "output_dir",
        "manifest_path",
        "validation_status",
        "validation_path",
        "analysis_status",
        "analysis_path",
    )
    for item in scanned:
        previous = existing_by_path.get(str(item["source_relative_path"]))
        if previous is None:
            continue
        for key in preserved:
            value = previous.get(key)
            if value not in (None, "", "pending"):
                item[key] = value
    return scanned


def _stage_inputs_outputs(
    stage: str,
    source_root: Path,
    roots: dict[str, Path],
) -> tuple[list[str], list[str]]:
    report_root = roots["reports"]
    if stage == "intake":
        return [str(source_root)], [
            str(report_root / "bag_inventory.csv"),
            str(report_root / "bad_bags.csv"),
        ]
    if stage == "archive":
        return [
            str(source_root),
            str(report_root / "workflow_status.json"),
        ], [str(roots["raw"])]
    if stage == "extract":
        return [str(roots["raw"])], [str(roots["processed"])]
    if stage == "validate":
        return [str(roots["processed"])], [str(report_root / "validations")]
    return [
        str(roots["raw"]),
        str(roots["processed"]),
        str(report_root / "validations"),
    ], [
        str(report_root / "analysis"),
        str(report_root / "analysis_report.md"),
    ]


def _write_stage_report(
    route: WorkflowRoute,
    roots: dict[str, Path],
    source_root: Path,
    stage: str,
    started_at: str,
    elapsed_seconds: float,
    before: dict[str, Any],
    after: dict[str, Any],
    errors: list[str],
) -> dict[str, Any]:
    inputs, outputs = _stage_inputs_outputs(stage, source_root, roots)
    report_path = roots["reports"] / "stages" / f"{stage}.json"
    payload = {
        "schema": "robot_data.workflow_stage_report.v1",
        "stage": stage,
        "stage_label": STAGE_LABELS[stage],
        "report_path": str(report_path),
        "status": "succeeded" if not errors else "completed_with_issues",
        "started_at": started_at,
        "completed_at": _now(),
        "elapsed_seconds": round(elapsed_seconds, 3),
        "batch_id": route.batch.batch_id,
        "metadata": route.batch.metadata.to_dict(),
        "inputs": inputs,
        "outputs": outputs,
        "input_summary": before,
        "output_summary": after,
        "errors": errors,
    }
    _atomic_json(report_path, payload)
    return payload


def _scan_intake(
    config: WorkflowConfig,
    route: WorkflowRoute,
    source_root: Path,
    records: list[dict[str, Any]],
    skip_sdk_probe: bool,
    progress: ProgressCallback | None,
) -> list[dict[str, Any]]:
    scanned: list[dict[str, Any]] = []
    bags = sorted(path for path in source_root.rglob("*.bag") if path.is_file())
    if progress:
        progress(f"[{route.batch.batch_id}] 入库质检：发现 {len(bags)} 个 Bag")
    for index, bag in enumerate(bags, start=1):
        item = inspect_bag(bag, config.quality, skip_sdk_probe=skip_sdk_probe)
        item["source_relative_path"] = str(bag.relative_to(source_root))
        item.setdefault("analysis_status", "pending")
        item.setdefault("analysis_path", "")
        scanned.append(item)
        if progress:
            progress(
                f"[{route.batch.batch_id}] 入库质检 {index}/{len(bags)}："
                f"{bag.name} -> {item['quality_status']}"
            )
    return _merge_downstream(scanned, records)


def _archive_records(
    route: WorkflowRoute,
    roots: dict[str, Path],
    records: list[dict[str, Any]],
    progress: ProgressCallback | None,
    checkpoint: Callable[[], None],
) -> list[str]:
    errors: list[str] = []
    candidates = [item for item in records if item.get("quality_status") == "accepted"]
    if not candidates:
        return ["没有通过入库质检的 Bag；请先执行入库质检阶段"]
    for index, item in enumerate(candidates, start=1):
        source_text = str(item.get("source_path") or "")
        source = Path(source_text) if source_text else None
        if source is None or not source.is_file():
            message = f"{item.get('file_name')}: 缺少现场源文件"
            item["archive_status"] = "failed"
            item["error"] = message
            errors.append(message)
            continue
        archive = roots["raw"] / Path(item["source_relative_path"])
        try:
            item["archive_status"] = _copy_file_atomically(source, archive)
            item["archive_path"] = str(archive)
            companion = _companion_intrinsics_path(source)
            if companion is not None:
                companion_target = archive.with_name(companion.name)
                _copy_file_atomically(companion, companion_target)
                item["archive_sidecar_path"] = str(companion_target)
        except Exception as exc:
            message = f"{source.name}: {exc}"
            item["archive_status"] = "failed"
            item["error"] = f"归档失败：{exc}"
            errors.append(message)
        if progress:
            progress(
                f"[{route.batch.batch_id}] 分类归档 {index}/{len(candidates)}："
                f"{source.name} -> {item['archive_status']}"
            )
        checkpoint()
    return errors


def _extract_records(
    route: WorkflowRoute,
    roots: dict[str, Path],
    records: list[dict[str, Any]],
    progress: ProgressCallback | None,
    checkpoint: Callable[[], None],
) -> list[str]:
    errors: list[str] = []
    candidates = [
        item
        for item in records
        if item.get("archive_status") in {"copied", "already_present"}
    ]
    if not candidates:
        return ["raw 文件树中没有可提取的 Bag；请先执行分类归档阶段"]
    options = ExtractOptions(**route.batch.extraction_options.to_dict())
    for index, item in enumerate(candidates, start=1):
        archive = Path(item["archive_path"])
        output_dir = roots["processed"] / Path(item["source_relative_path"]).with_suffix("")
        item["output_dir"] = str(output_dir)
        existing = _existing_successful_manifest(output_dir)
        if existing is not None:
            item["processing_status"] = "succeeded"
            item["manifest_path"] = str(output_dir / "manifest.json")
            if progress:
                progress(
                    f"[{route.batch.batch_id}] D2C 提取 {index}/{len(candidates)}："
                    f"复用 {output_dir.name}"
                )
            checkpoint()
            continue
        try:
            manifest = extract_bag(
                archive,
                roots["processed"],
                options,
                route.batch,
                output_dir_override=output_dir,
                progress=(
                    lambda message, _: progress(f"[{route.batch.batch_id}] {message}")
                    if progress
                    else None
                ),
            )
            item["manifest_path"] = str(output_dir / "manifest.json")
            item["processing_status"] = (
                "succeeded" if manifest.get("status") == "succeeded" else "failed"
            )
            if item["processing_status"] != "succeeded":
                item["error"] = str(manifest.get("error") or "提取 manifest 标记为失败")
                errors.append(f"{archive.name}: {item['error']}")
        except Exception as exc:
            item["processing_status"] = "failed"
            item["error"] = f"D2C 提取失败：{exc}"
            errors.append(f"{archive.name}: {exc}")
        if progress:
            progress(
                f"[{route.batch.batch_id}] D2C 提取 {index}/{len(candidates)}："
                f"{archive.name} -> {item['processing_status']}"
            )
        checkpoint()
    return errors


def _validate_records(
    route: WorkflowRoute,
    roots: dict[str, Path],
    records: list[dict[str, Any]],
    progress: ProgressCallback | None,
    checkpoint: Callable[[], None],
) -> list[str]:
    errors: list[str] = []
    candidates = [
        item for item in records if item.get("processing_status") == "succeeded"
    ]
    if not candidates:
        return ["processed 文件树中没有成功 manifest；请先执行 D2C 提取阶段"]
    validations_root = roots["reports"] / "validations"
    for index, item in enumerate(candidates, start=1):
        output_dir = Path(item["output_dir"])
        validation_path = (
            validations_root / Path(item["source_relative_path"]).with_suffix(".json")
        )
        item["validation_path"] = str(validation_path)
        try:
            validation = _validate_export(output_dir, validation_path)
            item["validation_status"] = str(validation.get("status") or "failed")
            if item["validation_status"] != "accepted":
                failed = ", ".join(validation.get("failed_checks") or [])
                item["error"] = f"导出验收未通过：{failed}"
                errors.append(f"{output_dir.name}: {failed}")
        except Exception as exc:
            item["validation_status"] = "failed"
            item["error"] = f"导出验收器失败：{exc}"
            errors.append(f"{output_dir.name}: {exc}")
        if progress:
            progress(
                f"[{route.batch.batch_id}] 输出验收 {index}/{len(candidates)}："
                f"{output_dir.name} -> {item['validation_status']}"
            )
        checkpoint()
    return errors


def _path_profile(paths: Iterable[Path]) -> dict[str, int]:
    files = [path for path in paths if path.is_file()]
    return {
        "file_count": len(files),
        "total_bytes": sum(path.stat().st_size for path in files),
    }


def analyze_processed_output(
    output_dir: Path,
    report_dir: Path,
    *,
    validation_path: Path | None = None,
) -> dict[str, Any]:
    """分析一个已提取目录，并同时生成 JSON 与 Markdown 报告。"""
    output_dir = output_dir.expanduser().resolve()
    report_dir = report_dir.expanduser().resolve()
    manifest_path = output_dir / "manifest.json"
    if not manifest_path.is_file():
        raise FileNotFoundError(f"缺少 manifest：{manifest_path}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    rgb = _path_profile((output_dir / "rgb").glob("frame_*.jpg"))
    depth = _path_profile((output_dir / "depth").glob("aligned_depth_*.npz"))
    top_level = _path_profile(path for path in output_dir.iterdir() if path.is_file())

    validation: dict[str, Any] | None = None
    if validation_path is not None and validation_path.is_file():
        validation = json.loads(validation_path.read_text(encoding="utf-8"))

    matched_frames = int(manifest.get("matched_frames") or 0)
    file_tree = _file_tree_statistics(output_dir)
    storage = {
        "rgb_jpeg": rgb,
        "aligned_depth_npz": depth,
        "top_level_files": top_level,
        "whole_output": file_tree,
    }
    largest_layer = max(
        ("rgb_jpeg", "aligned_depth_npz", "top_level_files"),
        key=lambda name: storage[name]["total_bytes"],
    )
    findings = [
        f"manifest 状态为 {manifest.get('status', 'unknown')}，匹配帧数 {matched_frames}。",
        f"输出共 {file_tree['file_count']} 个文件，{file_tree['total_bytes']} bytes。",
        f"占用最大的产物层为 {largest_layer}。",
    ]
    if validation is not None:
        findings.append(
            "独立验收通过。"
            if validation.get("status") == "accepted"
            else f"独立验收未通过：{', '.join(validation.get('failed_checks') or [])}"
        )

    payload = {
        "schema": "robot_data.processed_output_analysis.v1",
        "generated_at": _now(),
        "output_dir": str(output_dir),
        "manifest_path": str(manifest_path),
        "status": manifest.get("status"),
        "matched_frames": matched_frames,
        "elapsed_seconds": manifest.get("elapsed_seconds"),
        "duration_ms": manifest.get("duration_ms"),
        "storage": storage,
        "validation": validation,
        "findings": findings,
    }
    report_dir.mkdir(parents=True, exist_ok=True)
    json_path = report_dir / "analysis.json"
    markdown_path = report_dir / "analysis.md"
    _atomic_json(json_path, payload)

    validation_text = (
        validation.get("status", "unknown") if validation is not None else "未提供"
    )
    markdown = "\n".join(
        [
            f"# {output_dir.name} 处理结果分析",
            "",
            f"- 输入目录：{output_dir}",
            f"- Manifest 状态：{manifest.get('status', 'unknown')}",
            f"- 匹配帧数：{matched_frames}",
            f"- 独立验收：{validation_text}",
            "",
            "## 文件与空间统计",
            "",
            "| 产物 | 文件数 | 大小（bytes） |",
            "| --- | ---: | ---: |",
            f"| RGB JPEG | {rgb['file_count']} | {rgb['total_bytes']} |",
            f"| Aligned Depth NPZ | {depth['file_count']} | {depth['total_bytes']} |",
            f"| 顶层文件 | {top_level['file_count']} | {top_level['total_bytes']} |",
            f"| 全部输出 | {file_tree['file_count']} | {file_tree['total_bytes']} |",
            "",
            "## 分析结论",
            "",
            *[f"- {finding}" for finding in findings],
            "",
        ]
    )
    markdown_path.write_text(markdown, encoding="utf-8")
    payload["analysis_json"] = str(json_path)
    payload["analysis_markdown"] = str(markdown_path)
    return payload


def _write_route_analysis(
    route: WorkflowRoute,
    roots: dict[str, Path],
    analyses: list[dict[str, Any]],
) -> Path:
    path = roots["reports"] / "analysis_report.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        f"# {route.batch.batch_id} 全流程分析报告",
        "",
        f"- 生成时间：{_now()}",
        f"- 分析输出数：{len(analyses)}",
        "",
        "| 输出 | 状态 | 匹配帧数 | 文件数 | 总大小（bytes） | 验收 |",
        "| --- | --- | ---: | ---: | ---: | --- |",
    ]
    for analysis in analyses:
        validation = analysis.get("validation") or {}
        whole = analysis["storage"]["whole_output"]
        lines.append(
            "| {name} | {status} | {frames} | {files} | {size} | {validation} |".format(
                name=Path(analysis["output_dir"]).name,
                status=analysis.get("status", ""),
                frames=analysis.get("matched_frames", 0),
                files=whole["file_count"],
                size=whole["total_bytes"],
                validation=validation.get("status", "未提供"),
            )
        )
    lines.extend(["", "## 逐项结论", ""])
    for analysis in analyses:
        lines.append(f"### {Path(analysis['output_dir']).name}")
        lines.extend(f"- {finding}" for finding in analysis["findings"])
        lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def _analyze_records(
    route: WorkflowRoute,
    roots: dict[str, Path],
    records: list[dict[str, Any]],
    progress: ProgressCallback | None,
    checkpoint: Callable[[], None],
) -> list[str]:
    errors: list[str] = []
    analyses: list[dict[str, Any]] = []
    candidates = [
        item for item in records if item.get("processing_status") == "succeeded"
    ]
    if not candidates:
        return ["processed 文件树中没有成功 manifest；无法生成分析报告"]
    for index, item in enumerate(candidates, start=1):
        output_dir = Path(item["output_dir"])
        report_dir = (
            roots["reports"]
            / "analysis"
            / Path(item["source_relative_path"]).with_suffix("")
        )
        validation_text = str(item.get("validation_path") or "")
        validation_path = Path(validation_text) if validation_text else None
        try:
            analysis = analyze_processed_output(
                output_dir,
                report_dir,
                validation_path=validation_path,
            )
            analyses.append(analysis)
            item["analysis_status"] = "succeeded"
            item["analysis_path"] = analysis["analysis_markdown"]
        except Exception as exc:
            item["analysis_status"] = "failed"
            item["error"] = f"统计分析失败：{exc}"
            errors.append(f"{output_dir.name}: {exc}")
        if progress:
            progress(
                f"[{route.batch.batch_id}] 统计分析 {index}/{len(candidates)}："
                f"{output_dir.name} -> {item['analysis_status']}"
            )
        checkpoint()
    _write_route_analysis(route, roots, analyses)
    return errors


def _run_route_selected(
    config: WorkflowConfig,
    route: WorkflowRoute,
    stages: tuple[str, ...],
    *,
    skip_sdk_probe: bool,
    progress: ProgressCallback | None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    source_root = (config.incoming_root / route.source).resolve()
    roots = _route_roots(config, route)
    roots["reports"].mkdir(parents=True, exist_ok=True)
    workflow_started = _now()
    records = _discover_existing_artifacts(
        roots,
        _load_records(roots["reports"]),
    )
    stage_reports: list[dict[str, Any]] = []

    for stage in stages:
        records = _discover_existing_artifacts(roots, records)
        before = copy.deepcopy(_summary(records, roots))
        stage_started = _now()
        timer = time.perf_counter()
        errors: list[str] = []

        def checkpoint() -> None:
            _write_route_report(
                route,
                roots,
                records,
                f"{stage}_running",
                workflow_started,
            )

        if progress:
            progress(f"[{route.batch.batch_id}] 开始阶段：{STAGE_LABELS[stage]}")

        if stage == "intake":
            records = _scan_intake(
                config,
                route,
                source_root,
                records,
                skip_sdk_probe,
                progress,
            )
        elif stage == "archive":
            errors = _archive_records(route, roots, records, progress, checkpoint)
        elif stage == "extract":
            errors = _extract_records(route, roots, records, progress, checkpoint)
        elif stage == "validate":
            errors = _validate_records(route, roots, records, progress, checkpoint)
        elif stage == "analyze":
            errors = _analyze_records(route, roots, records, progress, checkpoint)

        records = _discover_existing_artifacts(roots, records)
        after = copy.deepcopy(_summary(records, roots))
        _write_route_report(route, roots, records, f"{stage}_completed", workflow_started)
        stage_reports.append(
            _write_stage_report(
                route,
                roots,
                source_root,
                stage,
                stage_started,
                time.perf_counter() - timer,
                before,
                after,
                errors,
            )
        )
        if progress:
            suffix = "（有问题）" if errors else ""
            progress(f"[{route.batch.batch_id}] 完成阶段：{STAGE_LABELS[stage]}{suffix}")

    return (
        _write_route_report(route, roots, records, "selected_stages_completed", workflow_started),
        stage_reports,
    )


def _write_global_analysis(
    config: WorkflowConfig,
    route_reports: list[dict[str, Any]],
) -> Path:
    path = config.server_root / "reports" / "analysis_report.md"
    lines = [
        "# 机器人数据全流程汇总分析",
        "",
        f"- 生成时间：{_now()}",
        f"- 门店/工位批次数：{len(route_reports)}",
        "",
        "| 门店 | 工位 | 日期 | Bag | 合格 | 坏包 | 已归档 | 已提取 | 验收通过 |",
        "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for report in route_reports:
        metadata = report["batch"]["metadata"]
        counts = report["summary"]["bag_counts"]
        lines.append(
            "| {store} | {station} | {date} | {discovered} | {accepted} | "
            "{rejected} | {archived} | {processed} | {validated} |".format(
                store=metadata.get("store_name", ""),
                station=metadata.get("location_code", ""),
                date=metadata.get("collection_date", ""),
                discovered=counts["discovered"],
                accepted=counts["accepted"],
                rejected=counts["rejected"],
                archived=counts["archived"],
                processed=counts["processed"],
                validated=counts["validation_accepted"],
            )
        )
    lines.extend(
        [
            "",
            "## 说明",
            "",
            "- 坏包与待稳定文件请查看各批次 bad_bags.csv。",
            "- 每个阶段的输入、输出、耗时和错误位于各批次 stages/*.json。",
            "- 每个 Bag 的详细空间与验收结论位于各批次 analysis/。",
            "",
        ]
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def _validate_config_for_stages(
    config: WorkflowConfig,
    stages: tuple[str, ...],
) -> None:
    config.quality.validate()
    if not config.routes:
        raise ValueError("配置至少需要一条 route")
    needs_incoming = bool(set(stages).intersection({"intake", "archive"}))
    if needs_incoming and not config.incoming_root.is_dir():
        raise FileNotFoundError(f"现场数据根目录不存在：{config.incoming_root}")
    for route in config.routes:
        route.destination_parts()
        source = config.incoming_root / route.source
        if needs_incoming and not source.is_dir():
            raise FileNotFoundError(f"来源目录不存在：{source}")


def run_selected_workflow(
    config: WorkflowConfig,
    *,
    stages: Iterable[str] | None = None,
    skip_sdk_probe: bool = False,
    progress: ProgressCallback | None = None,
) -> dict[str, Any]:
    """按选定阶段执行，并为每个阶段生成输入、输出和分析报告。"""
    selected = normalize_stages(stages)
    _validate_config_for_stages(config, selected)
    route_reports: list[dict[str, Any]] = []
    stage_reports: list[dict[str, Any]] = []
    for route in config.routes:
        route_report, reports = _run_route_selected(
            config,
            route,
            selected,
            skip_sdk_probe=skip_sdk_probe,
            progress=progress,
        )
        route_reports.append(route_report)
        stage_reports.extend(reports)

    summary = _write_global_summary(config, route_reports)
    issues = [
        report
        for report in stage_reports
        if report.get("status") != "succeeded"
    ]
    if issues:
        summary["status"] = "completed_with_issues"
        _atomic_json(config.server_root / "reports" / "workflow_summary.json", summary)
    analysis_path = (
        _write_global_analysis(config, route_reports)
        if "analyze" in selected
        else None
    )
    html_report_path: Path | None = None
    html_report_error: str | None = None
    try:
        html_report_path = generate_html_report(config.server_root)
    except Exception as exc:
        html_report_error = str(exc)
        if progress:
            progress(f"综合 HTML 报告生成失败：{exc}")
    index = {
        "schema": "robot_data.workflow_stage_index.v1",
        "generated_at": _now(),
        "status": summary["status"],
        "selected_stages": list(selected),
        "stage_reports": stage_reports,
        "analysis_report": str(analysis_path) if analysis_path else None,
        "html_report": str(html_report_path) if html_report_path else None,
        "html_report_error": html_report_error,
        "summary_report": str(config.server_root / "reports" / "workflow_summary.json"),
    }
    _atomic_json(config.server_root / "reports" / "stage_index.json", index)
    return {**summary, "selected_stages": list(selected), "stage_index": index}

