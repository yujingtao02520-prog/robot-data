#!/usr/bin/env python3
"""从 litchi_processed_data 文件树重建本地 D2C 解析台账。"""
from __future__ import annotations

import argparse
from datetime import datetime
import json
from pathlib import Path, PurePosixPath
import re
import sys


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PROCESSED_ROOT = Path("/home/descfly/nfs/59/litchi_processed_data")
DEFAULT_TRANSLATION_MAP = PROJECT_ROOT / "configs" / "tree_translation_cn_en.json"
DEFAULT_OUTPUT = PROJECT_ROOT / "reports" / "parse_state.rebuilt.json"
REMOTE_RAW_ROOT = PurePosixPath("/data/litchi_data")
REMOTE_PROCESSED_ROOT = PurePosixPath("/data/litchi_processed_data")
DATE_RE = re.compile(r"^(\d{4})_(\d{1,2})_(\d{1,2})$")
RECORDING_RE = re.compile(r"^camera_glove_recording_\d{8}_\d{6}$")


def load_inverse_translation(path: Path) -> dict[str, str]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    mapping = dict(payload.get("map") or {})
    inverse: dict[str, str] = {}
    for chinese, english in mapping.items():
        if english in inverse and inverse[english] != chinese:
            raise ValueError(f"英文目录映射不唯一：{english}")
        inverse[english] = chinese
    return inverse


def state_entry(
    manifest_path: Path,
    processed_root: Path,
    inverse_translation: dict[str, str],
) -> tuple[str, dict[str, object]] | None:
    try:
        relative = manifest_path.relative_to(processed_root)
    except ValueError:
        return None
    parts = relative.parts
    if len(parts) < 6 or parts[-2:] != ("raw_data", "manifest.json"):
        return None

    date_match = DATE_RE.match(parts[-5])
    recording = parts[-4]
    bag_stem = parts[-3]
    if date_match is None or RECORDING_RE.match(recording) is None:
        return None

    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(manifest, dict):
        return None

    route = [inverse_translation.get(segment, segment) for segment in parts[:-5]]
    date = ".".join(date_match.groups())
    source = REMOTE_RAW_ROOT.joinpath(*route, date, recording, f"{bag_stem}.bag")
    target = REMOTE_PROCESSED_ROOT.joinpath(*parts[:-1])
    frame_integrity = manifest.get("frame_integrity") or {}
    rgb_numbers = frame_integrity.get("rgb_frame_numbers") or {}
    finished_at = datetime.fromtimestamp(manifest_path.stat().st_mtime).astimezone()
    entry: dict[str, object] = {
        "status": "done",
        "matched": int(manifest.get("matched_frames") or 0),
        "missing": int(rgb_numbers.get("estimated_missing_frames") or 0),
        "target": str(target),
        "finished_at": finished_at.isoformat(timespec="seconds"),
        "recovered_from_processed": True,
    }
    return str(source), entry


def rebuild(
    processed_root: Path,
    output: Path,
    translation_map: Path,
) -> dict[str, int]:
    inverse = load_inverse_translation(translation_map)
    state: dict[str, dict[str, object]] = {}
    scanned = invalid = duplicates = 0
    for manifest_path in processed_root.rglob("manifest.json"):
        scanned += 1
        recovered = state_entry(manifest_path, processed_root, inverse)
        if recovered is None:
            invalid += 1
            continue
        key, entry = recovered
        if key in state:
            duplicates += 1
        state[key] = entry
        if scanned % 1000 == 0:
            print(f"已扫描 {scanned:,} 个 manifest，已恢复 {len(state):,} 条", flush=True)

    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_suffix(output.suffix + ".tmp")
    temporary.write_text(
        json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    temporary.replace(output)
    return {
        "scanned": scanned,
        "recovered": len(state),
        "invalid": invalid,
        "duplicates": duplicates,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--processed-root", type=Path, default=DEFAULT_PROCESSED_ROOT)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--translation-map", type=Path, default=DEFAULT_TRANSLATION_MAP)
    args = parser.parse_args()

    processed_root = args.processed_root.expanduser().resolve()
    if not processed_root.is_dir():
        raise SystemExit(f"处理结果目录不存在：{processed_root}")
    summary = rebuild(
        processed_root,
        args.output.expanduser().resolve(),
        args.translation_map.expanduser().resolve(),
    )
    print(json.dumps(summary, ensure_ascii=False), flush=True)
    print(args.output.expanduser().resolve(), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
