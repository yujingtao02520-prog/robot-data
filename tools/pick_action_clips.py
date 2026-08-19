#!/usr/bin/env python3
"""从每个工位的候选视频里自动挑"动作最集中的 10 秒"并剪出片段。

选段算法（帧差法）：
  ffmpeg 低分辨率灰度 4fps 解码 → 相邻帧平均绝对差 → 逐 10 秒滑窗，
  取窗口内帧差的 25 分位（保证整段持续有动作，而不是一瞬间的高分），
  跳过片头 3 秒（设备启动/对焦）。同一工位多个候选时按 相对强度
  （窗口分位 / 全片中位帧差）选最稳的一段。

候选来源：
  tools/station_clip_previews.py build 生成的 manifest.json（已解析工位），
  外加 station_previews/_source_videos/<工位key>/ 下从 keep bag 转出的视频。

用法：
  python3 tools/pick_action_clips.py            # 全部工位
  python3 tools/pick_action_clips.py 03 05      # 只跑指定工位号
输出：
  station_clips/<工位>__<bag>__<起>秒.mp4
  station_clips/_sheets/...  每段 1fps 核验拼图
  station_clips/report.json / report.md
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parents[1]
PREVIEW_ROOT = REPO / "station_previews"
CLIPS_ROOT = REPO / "station_clips"
MANIFEST = PREVIEW_ROOT / "manifest.json"
FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"

W, H, FPS = 192, 108, 4          # 运动分析用的分辨率与采样率
CLIP_SEC = 10.0
SKIP_HEAD = 3.0                  # 跳过片头（启动/对焦）

STATIONS = [
    ("01", "湖嗦-出餐人员"), ("02", "湖嗦-配菜人员"), ("03", "船歌饺子-包饺子"),
    ("04", "还湘-切菜1号(右)"), ("05", "茶百道-切水果煮茶"), ("06", "霸王茶姬-切水果"),
    ("07", "船歌饺子-凉菜摊位"), ("08", "还湘-切菜2号(左)"), ("09", "拧季柠檬茶-切水果"),
    ("11", "深圳机加工-机床加工"), ("12", "赵师傅三明治-制作"), ("--", "杭州淡马"),
]
# 这些工位的候选 = _source_videos/<工位key>/（NFS keep bag 转出的）
KEEP_DIR_STATIONS = {"01", "05", "06", "07", "08", "09"}


def decode_motion(video: Path) -> np.ndarray:
    """返回 4fps 的逐帧平均绝对差序列。"""
    r = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(video),
         "-vf", f"fps={FPS},scale={W}:{H},format=gray", "-f", "rawvideo", "-"],
        capture_output=True)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.decode()[-300:])
    buf = np.frombuffer(r.stdout, dtype=np.uint8)
    n = len(buf) // (W * H)
    frames = buf[:n * W * H].reshape(n, H, W).astype(np.int16)
    if n < 2:
        raise RuntimeError("帧数不足")
    return np.abs(np.diff(frames, axis=0)).mean(axis=(1, 2))


def best_window(motion: np.ndarray, duration: float) -> dict:
    """10 秒滑窗，按窗口 25 分位帧差挑持续动作最强的窗口。"""
    win = int(CLIP_SEC * FPS)
    lo = int(SKIP_HEAD * FPS)
    hi = len(motion) - win - FPS  # 末尾留 1 秒
    med = float(np.median(motion))
    best = None
    for i in range(lo, max(lo + 1, hi)):
        seg = motion[i:i + win]
        p25 = float(np.percentile(seg, 25))
        mean = float(seg.mean())
        score = p25 / (med + 1e-6)  # 相对强度，跨场景可比
        cand = {"start": i / FPS, "p25": p25, "mean": mean,
                "rel": score, "median": med}
        if best is None or (p25, score) > (best["p25"], best["rel"]):
            best = cand
    best["end"] = min(best["start"] + CLIP_SEC, duration)
    return best


# data_preview 工位：直接扫店铺目录下全部视频（静置/无人片段多，要全量挑）
PREVIEW_STORE = {"11": "深圳机加工", "12": "西安赵师傅", "--": "杭州淡马"}
LOW_P25, LOW_REL = 1.0, 1.2  # 低于此视为"几乎没动作"


def candidates(station_key: str, sid: str) -> list[Path]:
    vids: list[Path] = []
    if sid in PREVIEW_STORE:
        d = REPO / "data_preview" / PREVIEW_STORE[sid]
        vids = sorted(d.glob("*/rgb.mp4"))
    if sid in KEEP_DIR_STATIONS:
        d = PREVIEW_ROOT / "_source_videos" / station_key
        vids = sorted(d.glob("*.mp4")) or vids
    if not vids and MANIFEST.is_file():
        m = json.loads(MANIFEST.read_text(encoding="utf-8"))
        vids = [Path(e["video"]) for e in m.get(station_key, [])]
    return [v for v in vids if v.is_file()]


def cut_clip(src: Path, start: float, out: Path) -> None:
    r = subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-ss", f"{start:.2f}", "-i", str(src),
         "-t", f"{CLIP_SEC:.2f}", "-an", "-c:v", "libx264", "-preset", "veryfast",
         "-crf", "18", str(out)], capture_output=True)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.decode()[-300:])


def clip_sheet(clip: Path, out: Path) -> None:
    vf = ("fps=1,scale=400:-2,"
          r"drawtext=fontfile=" + FONT + r":text='%{pts\:hms}':x=8:y=h-th-14:"
          "fontcolor=white:box=1:boxcolor=black@0.55:fontsize=20,tile=5x2")
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(clip),
                    "-vf", vf, "-frames:v", "1", str(out)], capture_output=True)


def probe_duration(path: Path) -> float:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                        "-of", "csv=p=0", str(path)], capture_output=True, text=True)
    try:
        return float(r.stdout.strip())
    except ValueError:
        return 0.0


def main() -> int:
    only = set(sys.argv[1:])
    CLIPS_ROOT.mkdir(exist_ok=True)
    (CLIPS_ROOT / "_sheets").mkdir(exist_ok=True)
    report = []
    for sid, name in STATIONS:
        if only and sid not in only:
            continue
        key = f"{sid}_{name}"
        vids = candidates(key, sid)
        if not vids:
            print(f"[{key}] 无候选视频，跳过")
            continue
        scored = []
        for v in vids:
            try:
                dur = probe_duration(v)
                win = best_window(decode_motion(v), dur)
                win["video"] = str(v)
                win["duration"] = dur
                scored.append(win)
            except Exception as e:
                print(f"[{key}] {v.name} 分析失败: {e}")
        if not scored:
            continue
        # 主排序：绝对 p25（画面里动作幅度），参考：相对强度
        best = max(scored, key=lambda w: w["p25"])
        flag = "  ⚠ 低动作" if best["p25"] < LOW_P25 and best["rel"] < LOW_REL else ""
        src = Path(best["video"])
        label = src.parent.name if src.parent.name.startswith("camera_") else src.stem
        out = CLIPS_ROOT / f"{key}__{label}__{int(best['start'])}s.mp4"
        cut_clip(src, best["start"], out)
        clip_sheet(out, CLIPS_ROOT / "_sheets" / f"{out.stem}.png")
        report.append({"station": key, "source": best["video"], "bag": label,
                       "duration": best["duration"],
                       "start": round(best["start"], 1), "end": round(best["end"], 1),
                       "motion_p25": round(best["p25"], 2),
                       "motion_median": round(best["median"], 2),
                       "motion_rel": round(best["rel"], 2),
                       "clip": str(out)})
        print(f"[{key}] {label} @{best['start']:.0f}s  p25={best['p25']:.2f} "
              f"rel={best['rel']:.1f} → {out.name}{flag}")
    (CLIPS_ROOT / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    lines = ["# 12 工位动作片段选段报告", "",
             "| 工位 | 来源 bag | 起点 | 窗口帧差p25 | 全片中位 | 相对强度 |",
             "|---|---|---|---|---|---|"]
    for r in report:
        lines.append(f"| {r['station']} | {r['bag']} | {r['start']}s | "
                     f"{r['motion_p25']} | {r['motion_median']} | {r['motion_rel']} |")
    (CLIPS_ROOT / "report.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"\n完成 {len(report)} 段 → {CLIPS_ROOT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
