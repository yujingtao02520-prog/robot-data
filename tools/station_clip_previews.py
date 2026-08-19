#!/usr/bin/env python3
"""12 个工位的动作片段预览与剪切工具。

用法：
  python3 tools/station_clip_previews.py build                # 扫描本地视频源，生成预览（时间戳拼图 + 快进预览）和 index.html
  python3 tools/station_clip_previews.py build --refresh      # 删除旧预览后重建
  python3 tools/station_clip_previews.py cut picks.json       # 按 picks 剪出片段到 station_clips/

build 的视频来源（自动发现）：
  1. local_pipeline_staging/out/<录制>/<bag>/rgb.mp4        —— 工位归属从 parse_state.json 的服务器路径推导
  2. data_preview/<店铺>/<bag>/rgb.mp4                       —— 深圳机加工 / 西安赵师傅 / 杭州淡马
  3. station_previews/_source_videos/<工位目录>/*.mp4        —— 从硬盘 bag 转出的 rgb 视频（见 orbbec_loader/converter.py）

每个工位最多选 --per-station 个候选视频（按 bag 序号均匀取样），每个候选生成：
  _sheets/<工位>__<bag>.png    每 5 秒一帧的时间戳拼图（1 格 = 5 秒）
  _fast/<工位>__<bag>.mp4      12 倍速快进预览，画面上烧录的是真实时间戳

picks.json 格式（video 为 build 输出的 manifest.json 里的候选路径）：
  { "02_湖嗦配菜": [ {"video": "/abs/rgb.mp4", "start": 35.0, "end": 45.0} ] }
"""
from __future__ import annotations

import argparse
import html
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote

REPO = Path(__file__).resolve().parents[1]
STAGING = REPO / "local_pipeline_staging"
PREVIEW_ROOT = REPO / "station_previews"
CLIPS_ROOT = REPO / "station_clips"
STATION_MAP = REPO / "configs/upload_device_station_map.json"
PARSE_STATE = STAGING / "parse_state.json"
DATA_PREVIEW = REPO / "data_preview"
FONT = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")

# 12 工位：station_map 的 11 个 + 杭州淡马（未进映射表）。
# 名称同时用于 parse_state 路径匹配（店铺关键字）。
STATIONS: list[tuple[str, str, list[str]]] = [
    ("01", "湖嗦-出餐人员", ["湖嗦", "出餐"]),
    ("02", "湖嗦-配菜人员", ["湖嗦", "配菜"]),
    ("03", "船歌饺子-包饺子", ["船歌饺子", "包饺子"]),
    ("04", "还湘-切菜1号(右)", ["还湘", "切菜1"]),
    ("05", "茶百道-切水果煮茶", ["茶百道"]),
    ("06", "霸王茶姬-切水果", ["霸王茶姬"]),
    ("07", "船歌饺子-凉菜摊位", ["船歌饺子", "凉菜"]),
    ("08", "还湘-切菜2号(左)", ["还湘", "切菜2"]),
    ("09", "拧季柠檬茶-切水果", ["拧季"]),
    ("11", "深圳机加工-机床加工", ["机加工"]),
    ("12", "赵师傅三明治-制作", ["赵师傅"]),
    ("--", "杭州淡马", ["淡马"]),
]
STATION_KEY = {sid: f"{sid}_{name}" for sid, name, _ in STATIONS}


def run(cmd: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True)


def probe_duration(path: Path) -> float:
    r = run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "csv=p=0", str(path)])
    try:
        return float(r.stdout.strip())
    except ValueError:
        return 0.0


def recording_station_from_parse_state() -> dict[str, str]:
    """录制目录名 -> 工位 key。匹配 parse_state 服务器路径里的 店铺/工位 关键字。"""
    out: dict[str, str] = {}
    if not PARSE_STATE.is_file():
        return out
    for key in json.loads(PARSE_STATE.read_text(encoding="utf-8")):
        m = re.search(r"(camera_glove_recording_\d{8}_\d{6})/", key)
        if not m or m.group(1) in out:
            continue
        for sid, _, kws in STATIONS:
            if all(kw in key for kw in kws):
                out[m.group(1)] = STATION_KEY[sid]
                break
    return out


def discover_sources() -> dict[str, list[Path]]:
    """工位 key -> 候选 rgb.mp4 列表（全量，取样在 build 里做）。"""
    sources: dict[str, list[Path]] = {STATION_KEY[sid]: [] for sid, _, _ in STATIONS}
    rec2station = recording_station_from_parse_state()

    for mp4 in sorted(STAGING.glob("out/*/*/rgb.mp4")):
        station = rec2station.get(mp4.parents[1].name)
        if station in sources:
            sources[station].append(mp4)

    preview_store_station = {"深圳机加工": "11", "西安赵师傅": "12", "杭州淡马": "--"}
    for store, sid in preview_store_station.items():
        sources[STATION_KEY[sid]].extend(
            sorted((DATA_PREVIEW / store).glob("*/rgb.mp4")))

    for station_dir in sorted((PREVIEW_ROOT / "_source_videos").glob("*/")):
        m = re.match(r"(\d{2}|--)_", station_dir.name)
        if m and m.group(1) in STATION_KEY:
            sources[STATION_KEY[m.group(1)]].extend(sorted(station_dir.glob("*.mp4")))

    return {k: v for k, v in sources.items() if v}


def pick_spread(videos: list[Path], n: int) -> list[Path]:
    if len(videos) <= n:
        return videos
    idx = sorted({round(i * (len(videos) - 1) / (n - 1)) for i in range(n)})
    return [videos[i] for i in idx]


def contact_sheet(src: Path, dst: Path) -> None:
    vf = (
        "fps=1/5,scale=400:-2,"
        r"drawtext=fontfile=" + str(FONT) + r":text='%{pts\:hms}':x=8:y=h-th-14:"
        "fontcolor=white:box=1:boxcolor=black@0.55:fontsize=20,tile=6x4"
    )
    r = run(["ffmpeg", "-y", "-v", "error", "-i", str(src), "-vf", vf,
             "-frames:v", "1", str(dst)])
    if r.returncode != 0:
        raise RuntimeError(f"拼图失败 {src.name}: {r.stderr[-400:]}")


def fast_preview(src: Path, dst: Path) -> None:
    # 先烧录原始时间戳再做 12 倍速，预览里读到的时间即真实时间。
    vf = (
        r"drawtext=fontfile=" + str(FONT) + r":text='%{pts\:hms}':x=12:y=h-th-16:"
        "fontcolor=white:box=1:boxcolor=black@0.55:fontsize=22,"
        "setpts=PTS/12,scale=720:-2"
    )
    r = run(["ffmpeg", "-y", "-v", "error", "-i", str(src), "-vf", vf, "-an",
             "-c:v", "libx264", "-preset", "veryfast", "-crf", "27",
             "-movflags", "+faststart", str(dst)])
    if r.returncode != 0:
        raise RuntimeError(f"快进预览失败 {src.name}: {r.stderr[-400:]}")


def build(args: argparse.Namespace) -> int:
    sheets = PREVIEW_ROOT / "_sheets"
    fast = PREVIEW_ROOT / "_fast"
    if args.refresh:
        for d in (sheets, fast):
            shutil.rmtree(d, ignore_errors=True)
    sheets.mkdir(parents=True, exist_ok=True)
    fast.mkdir(parents=True, exist_ok=True)

    sources = discover_sources()
    manifest: dict[str, list[dict]] = {}
    for station, videos in sources.items():
        entries = []
        for src in pick_spread(videos, args.per_station):
            duration = probe_duration(src)
            if duration <= 0:  # 转换中的半成品或不可读文件
                continue
            # staging/data_preview 的视频父目录是 bag 名；_source_videos 里用文件名
            label = (src.parent.name if src.parent.name.startswith("camera_")
                     else src.stem)
            stem = f"{station}__{label}"
            sheet = sheets / f"{stem}.png"
            fastv = fast / f"{stem}.mp4"
            if not sheet.exists():
                contact_sheet(src, sheet)
            if not fastv.exists():
                fast_preview(src, fastv)
            entries.append({
                "video": str(src),
                "label": label,
                "sheet": str(sheet.relative_to(PREVIEW_ROOT)),
                "fast": str(fastv.relative_to(PREVIEW_ROOT)),
                "duration": round(duration, 1),
            })
            print(f"[{station}] {label}  {entries[-1]['duration']}s")
        manifest[station] = entries

    (PREVIEW_ROOT / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    write_index(manifest)
    missing = [STATION_KEY[sid] for sid, _, _ in STATIONS
               if STATION_KEY[sid] not in sources]
    print(f"\n预览输出: {PREVIEW_ROOT}/index.html")
    if missing:
        print("本机无数据的工位: " + ", ".join(missing))
    return 0


def write_index(manifest: dict[str, list[dict]]) -> None:
    cards = []
    for sid, name, _ in STATIONS:
        key = STATION_KEY[sid]
        entries = manifest.get(key, [])
        head = f"{sid}　{name}" if sid != "--" else name
        if not entries:
            cards.append(
                f'<section class="st"><h2>{html.escape(head)}</h2>'
                f'<p class="miss">⚠ 本机未找到视频数据</p></section>')
            continue
        items = []
        for e in entries:
            vid = quote(e["fast"])
            img = quote(e["sheet"])
            items.append(
                f'<div class="cand"><h3>{html.escape(e["label"])}'
                f'　<span class="dur">{e["duration"]}s</span></h3>'
                f'<img loading="lazy" src="{img}">'
                f'<video controls preload="none" src="{vid}"></video>'
                f'<p class="src">{html.escape(e["video"])}</p></div>')
        cards.append(
            f'<section class="st"><h2>{html.escape(head)}</h2>'
            + "".join(items) + "</section>")

    doc = f"""<!doctype html><meta charset="utf-8">
<title>12 工位动作片段挑选</title>
<style>
 body{{font-family:system-ui,sans-serif;max-width:1500px;margin:24px auto;padding:0 16px;background:#fafafa}}
 .hint{{background:#fff8dc;border:1px solid #e0c96a;padding:10px 14px;border-radius:8px;line-height:1.7}}
 .st{{background:#fff;border:1px solid #ddd;border-radius:10px;padding:14px 18px;margin:18px 0}}
 .cand{{margin:14px 0;padding:10px;border:1px solid #eee;border-radius:8px}}
 .cand img,.cand video{{max-width:100%;display:block;margin:8px 0}}
 .dur{{color:#888;font-weight:normal;font-size:.85em}}
 .src{{color:#999;font-size:.8em;word-break:break-all}}
 .miss{{color:#c00}}
</style>
<h1>12 工位 · 动作片段挑选</h1>
<div class="hint">
 每个候选视频约 2 分钟：<b>拼图每格 = 5 秒</b>（左下角是时间戳）；快进视频为 <b>12 倍速</b>，画面左下角烧录的是<b>真实时间</b>。<br>
 挑好后回复：<b>工位名｜视频(bag)名｜开始秒数</b>（例如：03 船歌包饺子｜camera_1_rgb_depth_523｜35 秒起），我会从该点剪约 10 秒。
</div>
{"".join(cards)}
"""
    (PREVIEW_ROOT / "index.html").write_text(doc, encoding="utf-8")


def cut(args: argparse.Namespace) -> int:
    picks = json.loads(Path(args.picks).read_text(encoding="utf-8"))
    CLIPS_ROOT.mkdir(exist_ok=True)
    ok = 0
    for station, items in picks.items():
        for it in items:
            src = Path(it["video"])
            start = float(it["start"])
            end = float(it.get("end", start + 10))
            out = CLIPS_ROOT / f"{station}__{src.parent.name}__{int(start)}s.mp4"
            r = run(["ffmpeg", "-y", "-v", "error", "-ss", str(start), "-to", str(end),
                     "-i", str(src), "-an", "-c:v", "libx264", "-preset", "veryfast",
                     "-crf", "18", str(out)])
            if r.returncode != 0:
                print(f"✗ {out.name}: {r.stderr[-300:]}")
            else:
                print(f"✓ {out}  ({round(probe_duration(out), 1)}s)")
                ok += 1
    print(f"\n完成 {ok} 段，输出目录: {CLIPS_ROOT}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="生成预览和 index.html")
    b.add_argument("--per-station", type=int, default=3, help="每工位候选视频数")
    b.add_argument("--refresh", action="store_true", help="删除旧预览后重建")
    b.set_defaults(fn=build)
    c = sub.add_parser("cut", help="按 picks.json 剪片段")
    c.add_argument("picks", help="picks.json 路径")
    c.set_defaults(fn=cut)
    args = ap.parse_args()
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
