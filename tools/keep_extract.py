#!/usr/bin/env python3
"""hand check keep 过滤入口：先筛 decision=keep 的 Bag，再调用 program extract。

把 tools/local_parse_pipeline.py 在宿主机侧做的 keep 过滤搬进容器，使镜像
自身具备"只解析 keep"的能力（共绩云等托管环境直接跑容器即可，无需宿主机
编排脚本）。过滤规则与流水线保持一致：

  - 每个 Bag 从所在目录向上（最多 4 级）找最近的
    hand_check_results_1fps_/batch_bag_hand_manifest.json；
  - 找不到 manifest（hand check 未跑完）→ 跳过（录制目录整体）；
  - manifest 中 decision != "keep" 的 Bag（按文件名匹配 relative_path）跳过。

用法（bag/目录参数必须写在最前面，其后所有参数原样透传给 program extract）：
  python tools/keep_extract.py <bag或目录>... [--keep-only|--no-keep-only] [--dry-run] [extract 参数...]
  python tools/keep_extract.py /data --output /out --workers 2
  python tools/keep_extract.py /data --dry-run              # 只打印过滤结果和将执行的命令
  python tools/keep_extract.py /data --no-keep-only --output /out   # 关闭过滤，全部解析

注意：透传给 extract 的路径参数（如 --output）建议用绝对路径。
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

MANIFEST_REL = Path("hand_check_results_1fps_") / "batch_bag_hand_manifest.json"
ANCESTOR_LIMIT = 4  # bag → raw_data → <stem> → 录制目录，向上找 4 级足够
WRAPPER_FLAGS = {"--keep-only", "--no-keep-only", "--dry-run"}


def find_manifest(bag: Path) -> Path | None:
    """返回离 bag 最近的 hand check manifest 路径；找不到返回 None。"""
    parent = bag.parent
    for _ in range(ANCESTOR_LIMIT):
        candidate = parent / MANIFEST_REL
        if candidate.is_file():
            return candidate
        if parent.parent == parent:
            break
        parent = parent.parent
    return None


def load_keep_set(manifest: Path) -> set[str] | None:
    """读取 manifest，返回 decision=keep 的 relative_path 集合；损坏返回 None。"""
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    keep: set[str] = set()
    for entry in data.get("bags") or []:
        if entry.get("decision") != "keep":
            continue
        rel = str(entry.get("relative_path") or "")
        if rel:
            keep.add(rel)
    return keep


def bag_in_keep(filename: str, keep: set[str]) -> bool:
    # 流水线按文件名匹配；兼容 relative_path 带相对子路径的写法
    return filename in keep or any(r.endswith(f"/{filename}") for r in keep)


def collect_bags(paths: list[str]) -> list[Path]:
    bags: set[Path] = set()
    for raw in paths:
        p = Path(raw)
        if p.is_file() and p.suffix == ".bag":
            bags.add(p.resolve())
        elif p.is_dir():
            bags.update(q.resolve() for q in p.rglob("*.bag") if q.is_file())
        else:
            print(f"✗ 路径不存在或不是 .bag/目录: {raw}", file=sys.stderr)
            sys.exit(2)
    return sorted(bags)


def filter_keep(bags: list[Path]) -> tuple[list[Path], dict[str, int], list[str]]:
    kept: list[Path] = []
    skipped = {"hand_check_pending": 0, "not_keep": 0, "manifest_broken": 0}
    reasons: list[str] = []
    pending_recordings: set[Path] = set()
    for bag in bags:
        manifest = find_manifest(bag)
        if manifest is None:
            if bag.parent not in pending_recordings:
                pending_recordings.add(bag.parent)
                reasons.append(f"hand check 未跑完，整体跳过: {bag.parent}")
            skipped["hand_check_pending"] += 1
            continue
        keep = load_keep_set(manifest)
        if keep is None:
            skipped["manifest_broken"] += 1
            reasons.append(f"manifest 损坏，跳过: {manifest}")
            continue
        if not bag_in_keep(bag.name, keep):
            skipped["not_keep"] += 1
            reasons.append(f"decision != keep，跳过: {bag.name} ({manifest.parent})")
            continue
        kept.append(bag)
    return kept, skipped, reasons


def split_argv(argv: list[str]) -> tuple[list[str], list[str], bool, bool]:
    """把命令行拆成 (bag/目录路径, extract 透传参数, keep_only, dry_run)。

    路径必须位于第一个 '-' 开头的参数之前；之后的裸参数视为 extract 参数的值，
    一并透传。wrapper 自有旗标（WRAPPER_FLAGS）在任何位置都被吃掉、不透传。
    """
    paths: list[str] = []
    passthrough: list[str] = []
    in_paths = True
    for tok in argv:
        if tok.startswith("-"):
            in_paths = False
            if tok not in WRAPPER_FLAGS:
                passthrough.append(tok)
        elif in_paths:
            paths.append(tok)
        else:
            passthrough.append(tok)
    keep_only = "--no-keep-only" not in argv
    dry_run = "--dry-run" in argv
    return paths, passthrough, keep_only, dry_run


def main() -> None:
    if "-h" in sys.argv or "--help" in sys.argv:
        print(__doc__)
        return
    paths, passthrough, keep_only, dry_run = split_argv(sys.argv[1:])
    if not paths:
        print(__doc__, file=sys.stderr)
        sys.exit(2)

    bags = collect_bags(paths)
    print(f"扫描: {len(bags)} 个 bag")
    if keep_only:
        bags, skipped, reasons = filter_keep(bags)
        print(f"keep 过滤: 保留 {len(bags)} | 跳过 {skipped}")
        for line in reasons:
            print(f"  - {line}")

    if not bags:
        print("没有待解析的 bag，结束。")
        return

    script_root = Path(__file__).resolve().parents[1]
    if not (Path.cwd() / "program").is_dir() and (script_root / "program").is_dir():
        os.chdir(script_root)  # 保证 `python -m program extract` 可导入
    cmd = [sys.executable, "-m", "program", "extract", *map(str, bags), *passthrough]
    if dry_run:
        print("[dry-run] 将执行:")
        print("  " + " ".join(cmd))
        return
    print(f"开始解析 {len(bags)} 个 bag …", flush=True)
    os.execvp(cmd[0], cmd)


if __name__ == "__main__":
    main()
