#!/usr/bin/env python3
"""本地回流解析流水线：服务器拉取已上传完成的 Bag → 本地 D2C 解析 → 传回 processed 树。

为什么有这个脚本：服务器（Xeon Silver 4514Y）跑 D2C 会随机丢帧（实测任何配置都丢），
本地 9950X3D 实测 0 丢帧且更快。瓶颈在传输（下行 ~91MB/s，上行 ~57MB/s），
因此拉取 / 解析 / 回传三级流水线重叠：解析第 i 批时，第 i+1 批在拉取、
第 i-1 批产物在回传（见 run_once）。

"上传完成"的判定（条件同时满足）：
  1. hand check manifest 存在（keep 模式下，见下条；--no-keep-only 时改为查上传台账
     upload_log.csv 的 status=completed，--scan-all 可跳过）；
  2. 目录内无 rsync 临时文件，且所有 Bag 的 mtime 距今超过 --min-age-minutes。

只解析 hand check 判定为 keep 的 Bag（默认开启，--no-keep-only 关闭）：
  读取每个录制目录下 hand_check_results_1fps_/batch_bag_hand_manifest.json，
  无该文件（hand check 未跑完）的录制目录整体跳过，decision != "keep" 的 Bag 跳过。

上传避让（默认开启，--no-pause-on-upload 关闭）：
  每次拉取/回传前检查本机是否有以上传方向连服务器的 rsync（上传工具的特征），
  有则暂停传输并每 --pause-interval 秒重查，上传结束后自动恢复；本地解析阶段
  不占网络，不暂停。

产物传回 --processed-root（litchi_processed_data 英文文件树）：
  <processed-root>/<英文相对路径>/<录制目录>/<bag_stem>/raw_data/
    ├── <bag>.bag                （硬链接自 litchi_data，不占双份空间）
    ├── camera_intrinsics.json
    ├── rgb/ depth/ rgb.mp4 imu.csv manifest.json rgb_depth_matches.csv
目录段翻译见 configs/tree_translation_cn_en.json（--translation-map 可换），
日期目录段的 '.' 改成 '_'（2026.7.13 → 2026_7_13）。

用法：
  python3 tools/local_parse_pipeline.py --dry-run     # 只扫描并打印计划
  python3 tools/local_parse_pipeline.py               # 跑一轮
  python3 tools/local_parse_pipeline.py --loop        # 循环守护（默认 10 分钟一轮）
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

DEFAULT_SERVER = "user@192.168.10.59"
DEFAULT_REMOTE_ROOT = "/data/litchi_data"
DEFAULT_PROCESSED_ROOT = "/data/litchi_processed_data"
DEFAULT_LEDGER = str(Path.home() / "upload-tool/log/upload_log.csv")
DEFAULT_IMAGE = "docker.litchibot.internal/data-platform/align:20260811"
DEFAULT_TRANSLATION_MAP = Path(__file__).resolve().parents[1] / "configs" / "tree_translation_cn_en.json"
RECORDING_RE = re.compile(r"camera_glove_recording_\d{8}_\d{6}")
DATE_DIR_RE = re.compile(r"^\d{4}\.\d{1,2}\.\d{1,2}$")
RSYNC_PART_RE = re.compile(r"^\..+\.[A-Za-z0-9]{6}$")  # rsync 未完成的临时文件
STATE_LOCK = threading.Lock()  # push 线程与主线程都会写 parse_state.json


def load_translation(path: Path) -> dict[str, str]:
    """加载中文目录段→英文目录段映射；文件不存在时返回空表（按原文镜像）。"""
    if not path.is_file():
        log(f"⚠️ 翻译表不存在: {path}，目标路径将保留中文段")
        return {}
    payload = json.loads(path.read_text(encoding="utf-8"))
    return dict(payload.get("map") or {})


@dataclass
class Bag:
    remote_path: str
    recording: str          # 服务器上录制目录绝对路径
    stem: str               # camera_1_rgb_depth_001
    size: int
    mtime: float
    target_manifest: str = ""  # processed 树上的 manifest.json 路径（用于判已完成）
    target_raw_data: str = ""


@dataclass
class RunState:
    path: Path
    data: dict = field(default_factory=dict)

    @classmethod
    def load(cls, path: Path) -> "RunState":
        if path.is_file():
            return cls(path, json.loads(path.read_text(encoding="utf-8")))
        return cls(path, {})

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.data, ensure_ascii=False, indent=1), encoding="utf-8")


def log(msg: str) -> None:
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


def write_status(staging: Path, **fields) -> None:
    """增量写 pipeline_status.json（原子替换），供 GUI 页实时展示进度。"""
    with STATE_LOCK:
        path = staging / "pipeline_status.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        except Exception:
            data = {}
        data.update(fields)
        data["ts"] = datetime.now().isoformat(timespec="seconds")
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)


def recording_context(args, recording: str) -> dict:
    """从录制目录路径提取 店铺/岗位/日期/录制名，用于 GUI 展示。"""
    parts = Path(recording).relative_to(args.remote_root).parts

    def at(index: int) -> str:
        return parts[index] if len(parts) >= -index else ""

    return {"store": at(-5), "occupation": at(-4), "role": at(-3),
            "date": at(-2), "recording": parts[-1] if parts else recording}


def upload_active(args) -> list[str]:
    """检测本机正在向解析服务器上传的 rsync 进程（目的端为 server 的即上传）。

    上传工具（program/uploading/transport.py:77）的 rsync 命令最后一个参数是
    `user@host:<远端目录>`；本脚本的拉取 remote 在首参，回传的目的端在
    processed_root 下（显式排除），因此不会误判自己。
    """
    cp = run(["pgrep", "-a", "rsync"], check=False)
    dest_prefix = f"{args.server}:"
    hits = []
    for line in cp.stdout.splitlines():
        _, _, cmdline = line.partition(" ")
        argv = cmdline.split()
        if argv and argv[-1].startswith(dest_prefix) and args.processed_root not in argv[-1]:
            hits.append(cmdline[:100])
    return hits


def wait_network_idle(args, staging: Path) -> None:
    """上传进行中时暂停（只在传输前调用；本地解析阶段不占网络不暂停）。"""
    if not args.pause_on_upload:
        return
    while True:
        hits = upload_active(args)
        if not hits:
            return
        log(f"检测到上传进行中（{len(hits)} 个 rsync），暂停传输，{args.pause_interval}s 后重查…")
        write_status(staging, network={"phase": "waiting_upload",
                                       "detail": f"检测到 {len(hits)} 个上传 rsync"})
        time.sleep(args.pause_interval)


def run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, text=True, capture_output=True, **kw)


def ssh(server: str, remote_cmd: str, check: bool = True, input_text: str | None = None) -> subprocess.CompletedProcess:
    cp = run(["ssh", "-o", "BatchMode=yes", server, remote_cmd], input=input_text)
    if check and cp.returncode != 0:
        raise RuntimeError(f"ssh 失败: {remote_cmd[:120]}\n{cp.stderr.strip()}")
    return cp


# ---------------------------------------------------------------- 扫描与筛选

def remote_scan(args) -> tuple[list[Bag], set[str], float]:
    """返回 (全部 bag, 含 rsync 临时文件的目录集合, 服务器当前 epoch)。"""
    cp = ssh(args.server, (
        f"date +%s; "
        f"find {args.remote_root!r} -type f -name '*.bag' -printf '%T@ %s %p\\n'; "
        f"echo ===DIRTY===; "
        f"find {args.remote_root!r} -type f -name '.*.??????' -printf '%h\\n' | sort -u"
    ), check=True)
    lines = cp.stdout.splitlines()
    server_now = float(lines[0])
    sep = lines.index("===DIRTY===")
    dirty = set(lines[sep + 1:])

    bags: list[Bag] = []
    for line in lines[1:sep]:
        parts = line.split(" ", 2)
        if len(parts) != 3:
            continue
        mtime, size, path = float(parts[0]), int(parts[1]), parts[2]
        recording = str(Path(path).parent)
        if not RECORDING_RE.search(Path(recording).name):
            continue  # 只认录制目录里的 bag（跳过 bench_bags 等杂项）
        bags.append(Bag(path, recording, Path(path).stem, size, mtime))
    return bags, dirty, server_now


def load_ledger_completed(ledger: Path) -> set[str]:
    """台账中 status=completed 的录制目录名集合。"""
    done: set[str] = set()
    if not ledger.is_file():
        log(f"⚠️ 台账不存在: {ledger}（如需免台账扫描用 --scan-all）")
        return done
    with ledger.open(encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            if row.get("status") == "completed" and row.get("folder_name"):
                done.add(row["folder_name"])
    return done


def target_paths(args, bag: Bag) -> tuple[str, str]:
    """bag → processed 树的 raw_data 目录与 manifest 路径（litchi_processed_data 英文格式）。

    行业/品类/门店/岗位段按翻译表转英文；日期段 '.' → '_'；未命中翻译表的段
    保留原文并告警一次（防止新门店静默生成中文目录）。
    """
    rel = Path(bag.recording).relative_to(args.remote_root)
    parts = []
    for p in rel.parts:
        if DATE_DIR_RE.match(p):
            parts.append(p.replace(".", "_"))
        elif p in args.translation:
            parts.append(args.translation[p])
        else:
            if RECORDING_RE.search(p) is None and p not in args._warned_segments:
                args._warned_segments.add(p)
                log(f"⚠️ 目录段未在翻译表中，按原文保留: {p}")
            parts.append(p)
    raw_data = str(Path(args.processed_root, *parts, bag.stem, "raw_data"))
    return raw_data, str(Path(raw_data, "manifest.json"))


def load_keep_sets(args, recordings: list[str]) -> dict[str, set[str] | None]:
    """批量读取录制目录的 hand check manifest，返回 {录制目录: keep 文件名集合}。

    None 表示该录制目录没有 manifest（hand check 未跑完）。单次 ssh 完成。
    """
    remote_py = (
        "import json,sys\n"
        "for rec in sys.stdin:\n"
        "    rec=rec.rstrip('\\n')\n"
        "    if not rec: continue\n"
        "    try:\n"
        "        m=json.load(open(rec+'/hand_check_results_1fps_/batch_bag_hand_manifest.json'))\n"
        "        keep=[b.get('relative_path') for b in (m.get('bags') or []) if b.get('decision')=='keep']\n"
        "        print(json.dumps({'rec':rec,'keep':keep}))\n"
        "    except Exception:\n"
        "        print(json.dumps({'rec':rec,'keep':None}))\n"
    )
    cp = ssh(args.server, "python3 -c " + shlex.quote(remote_py),
             check=False, input_text="\n".join(recordings) + "\n")
    result: dict[str, set[str] | None] = {}
    for line in cp.stdout.splitlines():
        try:
            row = json.loads(line)
        except Exception:
            continue
        keep = row.get("keep")
        result[row["rec"]] = set(keep) if keep is not None else None
    return result


def find_candidates(args, state: RunState) -> list[Bag]:
    bags, dirty, server_now = remote_scan(args)
    ledger_done = set() if args.scan_all else load_ledger_completed(Path(args.ledger))
    min_age = args.min_age_minutes * 60

    # 服务器上已有 manifest 的跳过（一次性 ssh 批量判断）
    candidates: list[Bag] = []
    skipped = {"not_in_ledger": 0, "too_fresh": 0, "dirty": 0, "already_done": 0,
               "too_small": 0, "recently_failed": 0}
    for bag in bags:
        if bag.size < args.min_size_gb * (1 << 30):
            skipped["too_small"] += 1
            continue
        if args.include and not any(s in bag.remote_path for s in args.include):
            skipped["not_included"] = skipped.get("not_included", 0) + 1
            continue
        rec_name = Path(bag.recording).name
        # keep 模式下 hand check manifest 即"上传完成"凭据（见下方 keep 过滤），
        # 不卡台账（早期数据由旧流程上传，台账无记录）；--no-keep-only 时才查台账。
        if not args.keep_only and not args.scan_all and rec_name not in ledger_done:
            skipped["not_in_ledger"] += 1
            continue
        if bag.recording in dirty:
            skipped["dirty"] += 1
            continue
        if server_now - bag.mtime < min_age:
            skipped["too_fresh"] += 1
            continue
        key = bag.remote_path
        entry = state.data.get(key)
        if entry and entry.get("status") == "done":
            skipped["already_done"] += 1
            continue
        # 冷却重试：failed 状态的 bag 在 --retry-failed-after 分钟内不重选，
        # 过期后自动重新进入候选（重试一次）。既不让坏 bag 每轮重拉重解析，
        # 也不永久放弃（临时性失败过期后还能自愈）。
        if entry and entry.get("status") == "failed":
            finished_at = entry.get("finished_at")
            age_sec: float | None = None
            if finished_at:
                try:
                    age_sec = time.time() - datetime.fromisoformat(finished_at).timestamp()
                except (ValueError, OSError):
                    age_sec = None
            if age_sec is not None and age_sec < args.retry_failed_after * 60:
                skipped["recently_failed"] += 1
                continue
        bag.target_raw_data, bag.target_manifest = target_paths(args, bag)
        candidates.append(bag)

    # 服务器端再核对一次（防止状态文件与实际不符）；manifest 路径走 stdin 避免命令超长
    if candidates:
        by_manifest = {b.target_manifest: b for b in candidates}
        cp = ssh(args.server,
                 "while IFS= read -r p; do [ -f \"$p\" ] && echo \"$p\"; done",
                 check=False, input_text="\n".join(by_manifest) + "\n")
        done_remote = set(cp.stdout.split())
        before = len(candidates)
        candidates = [b for b in candidates if b.target_manifest not in done_remote]
        skipped["already_done"] += before - len(candidates)

    # hand check keep 过滤：无 manifest 的录制目录整体跳过，decision != keep 的 bag 跳过
    if candidates and args.keep_only:
        keep_sets = load_keep_sets(args, sorted({b.recording for b in candidates}))
        before = len(candidates)
        pending = {b.recording for b in candidates if keep_sets.get(b.recording) is None}
        skipped["hand_check_pending"] = sum(1 for b in candidates if b.recording in pending)
        candidates = [b for b in candidates if b.recording not in pending]
        before_keep = len(candidates)
        candidates = [b for b in candidates
                      if Path(b.remote_path).name in (keep_sets.get(b.recording) or set())]
        skipped["not_keep"] = before_keep - len(candidates)
        log(f"hand check: {len(pending)} 个录制目录未跑完，keep 过滤 {before} → {len(candidates)}")

    log(f"扫描: 服务器共 {len(bags)} bag | 待解析 {len(candidates)} | 跳过 {skipped}")
    return candidates


# ---------------------------------------------------------------- 流水线

def pull(args, bags: list[Bag], staging: Path) -> None:
    total = len(bags)
    for index, bag in enumerate(bags, 1):
        local_dir = staging / "bags" / Path(bag.recording).name
        local_dir.mkdir(parents=True, exist_ok=True)
        write_status(staging, network={"phase": "pulling", "item": bag.stem,
                                       "item_index": index, "item_count": total})
        for remote in (bag.remote_path, bag.remote_path.replace(".bag", "_intrinsics.json")):
            cp = run(["rsync", "-a", f"{args.server}:{remote}", str(local_dir) + "/"])
            if cp.returncode != 0 and remote.endswith(".bag"):
                raise RuntimeError(f"rsync 拉取失败: {remote}\n{cp.stderr.strip()}")
        log(f"  拉取 {bag.stem} ({bag.size >> 20} MiB) [{index}/{total}]")
    write_status(staging, network={"phase": "idle"})


def extract(args, bags: list[Bag], staging: Path, rate: float, workers: int) -> None:
    """对一批 bag 跑 docker 解析。bags 必须属于同一录制目录。"""
    rec = Path(bags[0].recording).name
    out_root = staging / "out" / rec
    out_root.mkdir(parents=True, exist_ok=True)
    cmd = [
        "docker", "run", "--rm", "--user", f"{__import__('os').getuid()}:{__import__('os').getgid()}",
        "-v", f"{staging}:/work", args.image,
        "python", "-m", "program", "extract",
        *[f"/work/bags/{rec}/{Path(b.remote_path).name}" for b in bags],
        "--output", f"/work/out/{rec}",
        "--workers", str(workers), "--playback-rate", str(rate),
        "--video-encoder", args.video_encoder, "--video-preset", args.video_preset,
        "--video-pixel-format", args.video_pixel_format, "--video-crf", str(args.video_crf),
    ]
    log(f"  解析 {len(bags)} bag（{workers} 并行 {rate:g}×）…")
    write_status(staging, extract={"percent": 0.0, "message": f"{len(bags)} bag {workers} 并行 {rate:g}×"})
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, errors="replace")
    tail: list[str] = []
    assert proc.stdout is not None
    for line in proc.stdout:
        print(line, end="", flush=True)
        tail.append(line)
        m = re.match(r"\[\s*(\d+(?:\.\d+)?)%\]\s*(.*)", line)
        if m:
            write_status(staging, extract={"percent": float(m.group(1)),
                                           "message": m.group(2).strip()[:80]})
    if proc.wait() != 0:
        raise RuntimeError(f"docker 解析失败:\n{''.join(tail[-40:])}")


def validate(args, bags: list[Bag], staging: Path) -> tuple[list[Bag], list[Bag]]:
    """按 manifest 校验，返回 (合格, 需重跑)。"""
    ok, bad = [], []
    for bag in bags:
        mf = staging / "out" / Path(bag.recording).name / bag.stem / "manifest.json"
        try:
            m = json.loads(mf.read_text(encoding="utf-8"))
            missing = m["frame_integrity"]["rgb_frame_numbers"]["estimated_missing_frames"]
            if m.get("status") == "succeeded" and missing <= args.missing_threshold:
                ok.append(bag)
                continue
            log(f"  {bag.stem}: missing={missing} status={m.get('status')} → 待重跑")
        except Exception as exc:
            log(f"  {bag.stem}: manifest 异常 {exc} → 待重跑")
        bad.append(bag)
    return ok, bad


def push(args, bags: list[Bag], staging: Path, state: RunState) -> None:
    total = len(bags)
    for index, bag in enumerate(bags, 1):
        write_status(staging, network={"phase": "pushing", "item": bag.stem,
                                       "item_index": index, "item_count": total})
        rec = Path(bag.recording).name
        local_out = staging / "out" / rec / bag.stem
        remote_bag_name = Path(bag.remote_path).name
        # 1) 建目录 + bag 硬链接（同 /data 文件系统，不占双份空间；失败退化为 rsync 复制）
        ssh(args.server, f"mkdir -p '{bag.target_raw_data}'")
        cp = ssh(args.server, f"ln '{bag.remote_path}' '{bag.target_raw_data}/{remote_bag_name}' 2>/dev/null || echo LINKFAIL", check=False)
        if "LINKFAIL" in cp.stdout:
            cp2 = run(["rsync", "-a", str(staging / "bags" / rec / remote_bag_name),
                       f"{args.server}:{bag.target_raw_data}/"])
            if cp2.returncode != 0:
                raise RuntimeError(f"bag 回传失败: {cp2.stderr.strip()}")
        # 2) 解析产物 rsync 回传
        cp = run(["rsync", "-a", str(local_out) + "/", f"{args.server}:{bag.target_raw_data}/"])
        if cp.returncode != 0:
            raise RuntimeError(f"产物回传失败 {bag.stem}: {cp.stderr.strip()}")
        # 3) 服务器端确认 manifest 落盘
        ssh(args.server, f"test -f '{bag.target_manifest}'")
        m = json.loads((local_out / "manifest.json").read_text(encoding="utf-8"))
        with STATE_LOCK:
            state.data[bag.remote_path] = {
                "status": "done",
                "size": bag.size, "mtime": bag.mtime,
                "matched": m.get("matched_frames"),
                "missing": m["frame_integrity"]["rgb_frame_numbers"]["estimated_missing_frames"],
                "target": bag.target_raw_data,
                "finished_at": datetime.now().isoformat(timespec="seconds"),
            }
            state.save()
        log(f"  回传完成 {bag.stem} → {bag.target_raw_data}")
    write_status(staging, network={"phase": "idle"})


def cleanup(bags: list[Bag], staging: Path) -> None:
    for bag in bags:
        rec = Path(bag.recording).name
        for p in (staging / "bags" / rec / Path(bag.remote_path).name,
                  staging / "bags" / rec / Path(bag.remote_path).name.replace(".bag", "_intrinsics.json"),
                  staging / "out" / rec / bag.stem):
            if p.is_dir():
                shutil.rmtree(p, ignore_errors=True)
            elif p.exists():
                p.unlink(missing_ok=True)


def _recording_sort_key(recording: str) -> tuple[str, str]:
    """按录制目录名里的时间戳（YYYYMMDD_HHMMSS，补零）排严格时间序。"""
    m = RECORDING_RE.search(Path(recording).name)
    return (m.group().replace("camera_glove_recording_", "") if m else "", recording)


def run_once(args, state: RunState, staging: Path) -> int:
    """单轮执行：拉取/解析/回传三级流水线重叠。

    时序（批次 i 解析时，i+1 在拉取、i-1 在回传）：
      puller 线程:  [pull i]      [pull i+1]      [pull i+2]
      主线程:              [extract i]     [extract i+1]
      pusher 线程:                  [push i-1 产物]  [push i 产物]
    网络阶段（拉取/回传）开始前都会先等上传避让；解析只占本地算力不等待。
    """
    write_status(staging, phase="scanning", batch_index=0, batch_count=0)
    candidates = find_candidates(args, state)
    if not candidates:
        write_status(staging, phase="idle", network={"phase": "idle"})
        return 0
    # 按录制时间从早到晚、组内按 bag 名，切成有序批次；总量不超过 max_bags_per_run
    by_rec: dict[str, list[Bag]] = {}
    for bag in candidates:
        by_rec.setdefault(bag.recording, []).append(bag)
    batches: list[list[Bag]] = []
    quota = args.max_bags_per_run
    for recording, rec_bags in sorted(by_rec.items(), key=lambda kv: _recording_sort_key(kv[0])):
        rec_bags.sort(key=lambda b: b.stem)
        log(f"录制目录 {Path(recording).name}: 待解析 {len(rec_bags)} bag")
        for i in range(0, len(rec_bags), args.batch_bags):
            if quota <= 0:
                break
            batch = rec_bags[i:i + min(args.batch_bags, quota)]
            batches.append(batch)
            quota -= len(batch)
    if args.dry_run:
        for batch in batches:
            for b in batch:
                log(f"  [dry-run] {b.remote_path} → {b.target_raw_data}")
        return sum(len(b) for b in batches)
    # 流水线最多两批在途（当前批 + 预取批），按此校验暂存空间
    in_flight = sum(b.size for batch in batches[:2] for b in batch)
    free_gb = shutil.disk_usage(staging).free / (1 << 30)
    need_gb = in_flight * 2 / (1 << 30) + 10
    if free_gb < need_gb:
        log(f"⚠️ 暂存空间不足（剩 {free_gb:.0f}G，需 {need_gb:.0f}G），本轮停止")
        return 0

    def stage_pull(batch: list[Bag]) -> None:
        wait_network_idle(args, staging)
        pull(args, batch, staging)

    def stage_push(ok: list[Bag]) -> None:
        wait_network_idle(args, staging)
        push(args, ok, staging, state)
        cleanup(ok, staging)

    done_count = 0
    with ThreadPoolExecutor(1, thread_name_prefix="puller") as pull_ex, \
            ThreadPoolExecutor(1, thread_name_prefix="pusher") as push_ex:
        prefetch = pull_ex.submit(stage_pull, batches[0])
        pending_push = None
        for index, batch in enumerate(batches):
            write_status(staging, batch_index=index + 1, batch_count=len(batches),
                         context=recording_context(args, batch[0].recording))
            prefetch.result()  # 当前批拉取完成（异常在此抛出，下一轮自动续跑）
            if index + 1 < len(batches):
                prefetch = pull_ex.submit(stage_pull, batches[index + 1])
            write_status(staging, phase="extracting")
            try:
                extract(args, batch, staging, args.rate, args.workers)
                ok, bad = validate(args, batch, staging)
                if bad:
                    log(f"  {len(bad)} bag 以 1× 单进程重跑")
                    write_status(staging, phase="retrying")
                    extract(args, bad, staging, 1.0, 1)
                    ok_retry, still_bad = validate(args, bad, staging)
                    ok += ok_retry
                    for b in still_bad:
                        with STATE_LOCK:
                            state.data[b.remote_path] = {"status": "failed", "size": b.size,
                                                         "mtime": b.mtime,
                                                         "finished_at": datetime.now().isoformat(timespec="seconds")}
                            state.save()
                        log(f"  ❌ {b.stem} 1× 重跑仍不合格，已标记 failed，跳过回传")
                    cleanup(still_bad, staging)
            except Exception as exc:
                # docker 解析进程级失败（参数不认、坏 bag、容器内 OOM/NVENC 报错等）
                # 不能让单批拖垮整轮：整批标记 failed、清暂存、跳过，继续下一批。
                log(f"  ⚠️ 批次解析异常（{len(batch)} bag），整批标记 failed 跳过：{exc}")
                with STATE_LOCK:
                    for b in batch:
                        state.data[b.remote_path] = {
                            "status": "failed", "size": b.size,
                            "mtime": b.mtime,
                            "finished_at": datetime.now().isoformat(timespec="seconds"),
                        }
                    state.save()
                cleanup(batch, staging)
                write_status(staging, phase="extracting",
                             extract={"percent": 0.0, "message": "本批异常已跳过"})
                continue
            if pending_push is not None:
                pending_push.result()  # 上一批回传完成后再交下一批
            pending_push = push_ex.submit(stage_push, ok)
            done_count += len(batch)
        if pending_push is not None:
            pending_push.result()
    write_status(staging, phase="idle", network={"phase": "idle"}, extract=None)
    return done_count


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--server", default=DEFAULT_SERVER)
    ap.add_argument("--remote-root", default=DEFAULT_REMOTE_ROOT)
    ap.add_argument("--processed-root", default=DEFAULT_PROCESSED_ROOT)
    ap.add_argument("--ledger", default=DEFAULT_LEDGER)
    ap.add_argument("--staging", default="local_pipeline_staging")
    ap.add_argument("--image", default=DEFAULT_IMAGE)
    ap.add_argument("--workers", type=int, default=4, choices=range(1, 5))
    ap.add_argument("--rate", type=float, default=2.0, help="本地回放倍率（丢帧超阈值会自动 1× 重跑）")
    ap.add_argument("--missing-threshold", type=int, default=5, help="单包允许的最大 missing，超过则 1× 重跑")
    ap.add_argument("--batch-bags", type=int, default=8, help="每批拉取/解析的 bag 数")
    ap.add_argument("--max-bags-per-run", type=int, default=40, help="单轮最多处理的 bag 数")
    ap.add_argument("--min-age-minutes", type=float, default=30, help="bag mtime 稳定多久才算上传完成")
    ap.add_argument("--retry-failed-after", type=float, default=60,
                    help="failed 状态的 bag 冷却 N 分钟后才重试（避免坏 bag 每轮重拉重解析，默认 60）")
    ap.add_argument("--min-size-gb", type=float, default=1.0)
    ap.add_argument("--scan-all", action="store_true", help="不查台账，只看目录稳定性（慎用）")
    ap.add_argument("--keep-only", action=argparse.BooleanOptionalAction, default=True,
                    help="只解析 hand check 判定 keep 的 bag（默认开启）")
    ap.add_argument("--pause-on-upload", action=argparse.BooleanOptionalAction, default=True,
                    help="检测到本机正在向服务器 rsync 上传时暂停传输（默认开启）")
    ap.add_argument("--pause-interval", type=int, default=30, help="上传中时的重查间隔秒")
    ap.add_argument("--include", action="append", default=None, metavar="子串",
                    help="只处理远端路径包含该子串的 bag，可多次指定（或关系）。"
                         "例: --include '湖嗦（世纪金源店）/其他中餐烹饪人员/配菜人员'")
    ap.add_argument("--video-encoder", default="libx264")
    ap.add_argument("--video-preset", default="ultrafast")
    ap.add_argument("--video-pixel-format", choices=("yuv420p", "yuv444p"), default="yuv420p")
    ap.add_argument("--video-crf", type=int, default=17)
    ap.add_argument("--translation-map", default=str(DEFAULT_TRANSLATION_MAP),
                    help="中文目录段→英文目录段 JSON（默认 configs/tree_translation_cn_en.json）")
    ap.add_argument("--loop", action="store_true")
    ap.add_argument("--interval", type=int, default=120, help="--loop 的轮询间隔秒")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    args.translation = load_translation(Path(args.translation_map))
    args._warned_segments = set()

    staging = Path(args.staging).resolve()
    staging.mkdir(parents=True, exist_ok=True)
    state = RunState.load(staging / "parse_state.json")

    if args.loop:
        while True:
            try:
                n = run_once(args, state, staging)
            except Exception as exc:
                # 兜底：批次内已 try/except，这里接住 run_once 其它层面的异常
                # （扫描、拉取/回传网络错误、磁盘等），保证 --loop 永不退出。
                log(f"⚠️ 本轮异常，跳过继续下一轮：{exc}\n{traceback.format_exc()}")
                write_status(staging, phase="idle", network={"phase": "idle"}, extract=None)
                n = 0
            log(f"本轮处理 {n} bag；{args.interval}s 后下一轮")
            time.sleep(args.interval)
    n = run_once(args, state, staging)
    log(f"完成，本轮处理 {n} bag")
    return 0


if __name__ == "__main__":
    sys.exit(main())
