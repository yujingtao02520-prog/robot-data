#!/usr/bin/env python3
"""从 GB/T 4754—2017《国民经济行业分类》PDF 提取门类/大类/中类/小类，
聚焦保留的 11 大实体经济门类与行业大类，结合真实已采集数据（68,530 Bags / 117TB / 2,281h / 9门店 / 12工位 / 61台设备与42处网点），
生成集“全国空间网点地图”、“设备与位置行业大类分布饼图”、“实测采集数据全景”、“11行业门类大标题小类拍摄覆盖柱状图（已拍绿色/未拍灰色标0）”于一体的高质量汇报 HTML。

用法:
    python3 tools/gen_industry_selector.py
输出:
    reports/国民经济大类筛选.html
"""
import json
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PDF = os.path.join(ROOT, "reports", "国民经济分类.pdf")
TXT = "/tmp/national_economy.txt"
NFS_TREE = "/home/descfly/nfs/59/litchi_data"
PARSE_STATE_JSON = os.path.join(ROOT, "reports", "parse_state.rebuilt.json")
OUT = os.path.join(ROOT, "reports", "国民经济大类筛选.html")

# 11 个保留的实体物理操作门类代码
KEPT_SECTOR_LETTERS = ["A", "C", "E", "F", "G", "H", "L", "M", "N", "O", "Q"]

# 采集中类与 GB/T 4754 不一致时的标准归属提示
STD_NOTES = {
    "机械零部件加工": "按 GB/T 4754—2017 为小类 3484 机械零部件加工，属大类 34 通用设备制造业；数据目录将其归在本大类下",
}

# 默认已采集工位回退字典（确保在无 NFS 挂载时数据仍然完整）
DEFAULT_COLLECTED = {
    "住宿和餐饮业": {
        "餐饮业": {
            "快餐服务": {
                "快餐服务": {
                    "赵师傅三明治（陕西西安店）": [{"role": "其他西餐烹饪人员", "job": "三明治制作人员", "store": "赵师傅三明治（陕西西安店）"}]
                }
            },
            "正餐服务": {
                "正餐服务": {
                    "湖嗦（世纪金源店）": [
                        {"role": "其他中餐烹饪人员", "job": "出餐人员", "store": "湖嗦（世纪金源店）"},
                        {"role": "其他中餐烹饪人员", "job": "配菜人员", "store": "湖嗦（世纪金源店）"}
                    ],
                    "船歌饺子（世纪金源店）": [
                        {"role": "中式面点师", "job": "包饺子人员", "store": "船歌饺子（世纪金源店）"},
                        {"role": "其他中餐烹饪人员", "job": "凉菜摊位", "store": "船歌饺子（世纪金源店）"}
                    ],
                    "还湘（世纪金源店）": [
                        {"role": "其他中餐烹饪人员", "job": "切菜1号员工（右）", "store": "还湘（世纪金源店）"},
                        {"role": "其他中餐烹饪人员", "job": "切菜2号员工（左）", "store": "还湘（世纪金源店）"}
                    ]
                }
            },
            "饮料及冷饮服务": {
                "其他饮料及冷饮服务": {
                    "北京合生汇拧季柠檬茶店": [{"role": "其他调酒和茶艺人员", "job": "切水果人员", "store": "北京合生汇拧季柠檬茶店"}],
                    "淡马茶室（浙江杭州店）": [{"role": "其他调酒和茶艺人员", "job": "切水果煮茶摊位", "store": "淡马茶室（浙江杭州店）"}],
                    "茶百道（世纪金源店）": [{"role": "其他调酒和茶艺人员", "job": "切水果、煮茶人员", "store": "茶百道（世纪金源店）"}],
                    "霸王茶姬（世纪金源店）": [{"role": "其他调酒和茶艺人员", "job": "切水果人员", "store": "霸王茶姬（世纪金源店）"}]
                }
            }
        }
    },
    "制造业": {
        "金属制品业": {
            "机械零部件加工": {
                "机械零部件加工": {
                    "深圳机加工": [{"role": "机械冷加工人员", "job": "机床加工人员", "store": "深圳机加工"}]
                }
            }
        }
    }
}


def extract_pdf_text():
    subprocess.run(["pdftotext", "-layout", PDF, TXT], check=True)
    return open(TXT, encoding="utf-8").read().split("\n")


def parse_table(lines):
    """正文第5节表格 -> [{letter, name, majors:[{code,name,mediums:[{code,name,minors:[...]}]}]}]"""
    start = next(i for i, l in enumerate(lines) if l.strip().startswith("5") and "国民经济行业分类和代码表" in l)
    end = next(i for i, l in enumerate(lines) if i > start and l.strip() == "附录 A")
    body = lines[start:end]
    skip = re.compile(r"^\s*(代\s*码|门类\s+大类|类\s*别\s*名\s*称|说\s*明|\d{1,3}|GB/T 4754—2017)\s*$")

    cats, cur_cat, cur_major, cur_medium = [], None, None, None

    def add_name(name_tail):
        """名称列与说明列之间以 2+ 空格分隔；去掉说明列。"""
        return re.split(r"\s{2,}", name_tail.strip(), maxsplit=1)[0].strip()

    for raw in body:
        line = raw.rstrip()
        if not line.strip() or skip.match(line) or "‥" in line:
            continue
        s = line.lstrip()
        indent = len(line) - len(s)

        m = re.match(r"^([A-T])\s+(.+)$", s)
        if m and indent == 0:
            cur_cat = {"letter": m.group(1), "name": add_name(m.group(2)), "majors": []}
            cats.append(cur_cat)
            cur_major = cur_medium = None
            continue
        m = re.match(r"^(\d{2})\s+(.+)$", s)
        if m and indent <= 8:
            cur_major = {"code": m.group(1), "name": add_name(m.group(2)), "mediums": [], "collected": []}
            if cur_cat:
                cur_cat["majors"].append(cur_major)
            cur_medium = None
            continue
        m = re.match(r"^(\d{3})\s+(.+)$", s)
        if m:
            rest = m.group(2)
            m2 = re.match(r"^(\d{4})\s+(.+)$", rest)
            if m2:  # 中类与小类同行: 061 0610 名称
                cur_medium = {"code": m.group(1), "name": add_name(m2.group(2)),
                              "minors": [{"code": m2.group(1), "name": add_name(m2.group(2))}]}
            else:
                cur_medium = {"code": m.group(1), "name": add_name(rest), "minors": []}
            if cur_major:
                cur_major["mediums"].append(cur_medium)
            continue
        m = re.match(r"^(\d{4})\s+(.+)$", s)
        if m and cur_medium is not None:
            cur_medium["minors"].append({"code": m.group(1), "name": add_name(m.group(2))})
            continue
        if indent < 30 and re.fullmatch(r"[\u4e00-\u9fff、（）]{1,6}", s) and (cur_medium or cur_major or cur_cat):
            target = cur_medium or cur_major or cur_cat
            target["name"] += s
    return cats


def scan_collected():
    """扫描 NFS litchi_data 或 parse_state.rebuilt.json，结合默认字典返回已采集树。"""
    tree = {}
    if os.path.isdir(NFS_TREE):
        for l0 in sorted(os.listdir(NFS_TREE)):
            p0 = os.path.join(NFS_TREE, l0)
            if not os.path.isdir(p0):
                continue
            tree[l0] = {}
            for l1 in sorted(os.listdir(p0)):
                p1 = os.path.join(p0, l1)
                if not os.path.isdir(p1):
                    continue
                tree[l0][l1] = {}
                for l2 in sorted(os.listdir(p1)):
                    p2 = os.path.join(p1, l2)
                    if not os.path.isdir(p2):
                        continue
                    tree[l0][l1][l2] = {}
                    for l3 in sorted(os.listdir(p2)):
                        p3 = os.path.join(p2, l3)
                        if not os.path.isdir(p3):
                            continue
                        tree[l0][l1][l2][l3] = {}
                        for l4 in sorted(os.listdir(p3)):
                            p4 = os.path.join(p3, l4)
                            if not os.path.isdir(p4):
                                continue
                            stations = []
                            for l5 in sorted(os.listdir(p4)):
                                p5 = os.path.join(p4, l5)
                                if not os.path.isdir(p5):
                                    continue
                                for l6 in sorted(os.listdir(p5)):
                                    stations.append({"role": l5, "job": l6, "store": l4})
                            tree[l0][l1][l2][l3][l4] = stations
    
    # 结合默认已采集库
    for cat, majs in DEFAULT_COLLECTED.items():
        tree.setdefault(cat, {})
        for maj, meds in majs.items():
            tree[cat].setdefault(maj, {})
            for med, minrs in meds.items():
                tree[cat][maj].setdefault(med, {})
                for minr, stores in minrs.items():
                    tree[cat][maj][med].setdefault(minr, {})
                    for store, st_list in stores.items():
                        if store not in tree[cat][maj][med][minr]:
                            tree[cat][maj][med][minr][store] = st_list

    return tree


def main():
    lines = extract_pdf_text()
    cats = parse_table(lines)
    
    # 筛选保留的 11 大门类
    kept_cats = [c for c in cats if c["letter"] in KEPT_SECTOR_LETTERS]

    collected = scan_collected()
    unmatched = []
    for cat in kept_cats:
        for major in cat["majors"]:
            major["collected"] = []
            sub = collected.get(cat["name"], {}).get(major["name"])
            if sub is None:
                continue
            major_medium_names = {md["name"] for md in major["mediums"]}
            for medium_name, minors in sub.items():
                if medium_name not in major_medium_names:
                    unmatched.append(f"{cat['name']}/{major['name']}/{medium_name}")
                    major["mediums"].append({
                        "code": "", "name": medium_name, "minors": [],
                        "off_standard": STD_NOTES.get(medium_name, "GB/T 4754 标准表中该大类下无同名中类，为数据目录自行归类"),
                    })
                for minor_name, stores in minors.items():
                    for store, stations in stores.items():
                        for st in stations:
                            major["collected"].append({
                                "medium": medium_name, "minor": minor_name,
                                "store": store, "job": f"{st['role']}／{st['job']}",
                            })
    if unmatched:
        print("提示: 采集中类未在标准表中按名匹配: " + "; ".join(unmatched), file=sys.stderr)

    html = render(kept_cats)
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        f.write(html)
    print(f"已生成 {OUT}")
    print(f"保留门类 {len(kept_cats)} · 包含大类 {sum(len(c['majors']) for c in kept_cats)} · "
          f"已采集工位 {sum(len(m['collected']) for c in kept_cats for m in c['majors'])}")


def render(cats):
    data = json.dumps(cats, ensure_ascii=False)
    return HTML_TEMPLATE.replace("__DATA__", data)


HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>国民经济行业具身物理操作大类分布与实测数据分析 · 机器人数据采集</title>
<style>
  :root{
    --bg:#f4f6f9; --card:#ffffff; --line:#e2e8f0; --text:#0f172a; --muted:#64748b;
    --blue:#2563eb; --blue-light:#eff6ff; --blue-border:#bfdbfe;
    --green:#16a34a; --green-bg:#f0fdf4; --green-border:#bbf7d0;
    --red:#dc2626; --red-bg:#fef2f2; --red-border:#fecaca;
    --amber:#d97706; --amber-bg:#fffbeb; --amber-border:#fde68a;
    --purple:#7c3aed; --purple-bg:#f5f3ff; --purple-border:#ddd6fe;
    --shadow-sm:0 1px 2px 0 rgba(0,0,0,0.05);
    --shadow-md:0 4px 6px -1px rgba(0,0,0,0.1),0 2px 4px -2px rgba(0,0,0,0.1);
    --radius:12px;
  }
  *{box-sizing:border-box}
  body{margin:0;font-family:"PingFang SC","Microsoft YaHei",system-ui,-apple-system,sans-serif;background:var(--bg);color:var(--text);line-height:1.55}
  
  /* 头部 Header */
  header{background:linear-gradient(135deg,#0f172a 0%,#1e3a8a 50%,#2563eb 100%);color:#fff;padding:30px 36px 26px;box-shadow:var(--shadow-md)}
  .header-wrap{max-width:1180px;margin:0 auto}
  header h1{margin:0 0 8px;font-size:24px;font-weight:700;display:flex;align-items:center;gap:10px;letter-spacing:-0.2px}
  header p{margin:4px 0;font-size:13.5px;opacity:.9}
  .header-badges{display:flex;gap:8px;margin-top:14px;flex-wrap:wrap}
  .h-badge{background:rgba(255,255,255,0.16);backdrop-filter:blur(4px);border:1px solid rgba(255,255,255,0.28);border-radius:20px;padding:4px 14px;font-size:12px;font-weight:600}

  /* 主体容器 */
  main{max-width:1180px;margin:24px auto 50px;padding:0 24px}

  /* KPI 指标卡片网格 */
  .kpi-section-title{font-size:14px;font-weight:700;color:#475569;margin:0 0 10px;display:flex;align-items:center;gap:6px}
  .kpi-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(135px,1fr));gap:12px;margin-bottom:24px}
  .kpi-card{background:var(--card);border:1px solid var(--line);border-radius:var(--radius);padding:13px 15px;display:flex;flex-direction:column;box-shadow:var(--shadow-sm);transition:all .15s}
  .kpi-card:hover{transform:translateY(-1px);box-shadow:var(--shadow-md)}
  .kpi-num{font-size:23px;font-weight:700;color:var(--blue);font-variant-numeric:tabular-nums;line-height:1.2}
  .kpi-lbl{font-size:12px;color:var(--muted);margin-top:4px}
  .kpi-card.highlight{background:var(--blue-light);border-color:var(--blue-border)}
  .kpi-card.highlight .kpi-num{color:var(--blue)}
  .kpi-card.manual-kpi{background:var(--amber-bg);border-color:var(--amber-border)}
  .kpi-card.manual-kpi .kpi-num{color:var(--amber)}
  .kpi-card.collected-kpi{background:var(--green-bg);border-color:var(--green-border)}
  .kpi-card.collected-kpi .kpi-num{color:var(--green)}
  .kpi-card.purple-kpi{background:var(--purple-bg);border-color:var(--purple-border)}
  .kpi-card.purple-kpi .kpi-num{color:var(--purple)}

  /* 通用模块样式 */
  .dashboard-block{background:var(--card);border:1px solid var(--line);border-radius:var(--radius);padding:22px 26px;box-shadow:var(--shadow-sm);margin-bottom:24px}
  .block-header{display:flex;align-items:center;justify-content:space-between;gap:12px;margin-bottom:16px;flex-wrap:wrap;border-bottom:1px solid #f1f5f9;padding-bottom:14px}
  .block-title{font-size:16px;font-weight:700;color:#1e293b;display:flex;align-items:center;gap:8px}
  .btn{border:1px solid var(--line);background:#fff;border-radius:7px;padding:6px 12px;font-size:12.5px;cursor:pointer;color:var(--text);display:inline-flex;align-items:center;gap:5px;font-weight:500;transition:all .15s}
  .btn:hover{border-color:var(--blue);color:var(--blue);background:var(--blue-light)}

  /* 全国地图与场景分布板块 */
  .map-stage-frame{position:relative;width:100%;aspect-ratio:16/9;min-height:550px;background:linear-gradient(135deg,#f8fafc 0%,#f1f5f9 100%);border:1px solid var(--line);border-radius:10px;overflow:hidden;box-shadow:inset 0 0 10px rgba(0,0,0,0.02)}
  #chinaMapContainer{width:100%;height:100%;position:absolute;left:0;top:0}
  #mapLeaderLinesSvg{position:absolute;left:0;top:0;width:100%;height:100%;pointer-events:none;z-index:6}
  
  .info-card{position:absolute;background:rgba(255,255,255,0.96);backdrop-filter:blur(8px);border:1px solid #cbd5e1;border-radius:8px;padding:7px 10px;box-shadow:0 3px 10px rgba(15,23,42,0.09);font-size:11.5px;width:188px;z-index:10;transition:all .22s ease;cursor:pointer}
  .info-card:hover{transform:translateY(-2px) scale(1.02);box-shadow:0 8px 18px rgba(37,99,235,0.18);border-color:var(--blue);z-index:20}
  .card-header{display:flex;align-items:center;justify-content:space-between;margin-bottom:3px;padding-bottom:2px;border-bottom:1px solid #f1f5f9}
  .city-title{font-weight:700;font-size:12px;color:#0f172a;display:flex;align-items:center;gap:4px}
  .tag-factory{background:#eff6ff;color:#2563eb;border:1px solid #bfdbfe;font-size:10px;padding:1.5px 6px;border-radius:4px;font-weight:600}
  .tag-dining{background:#fef3c7;color:#d97706;border:1px solid #fde68a;font-size:10px;padding:1.5px 6px;border-radius:4px;font-weight:600}
  .tag-other{background:#ecfdf5;color:#059669;border:1px solid #a7f3d0;font-size:10px;padding:1.5px 6px;border-radius:4px;font-weight:600}
  .tag-new{background:#faf5ff;color:#9333ea;border:1px solid #e9d5ff;font-size:10px;padding:1.5px 6px;border-radius:4px;font-weight:600}
  .card-body{color:#475569;font-size:11px;line-height:1.4}
  .card-body .bold-spot{color:#1e293b;font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
  
  /* 各微型卡片定位 */
  #card-tacheng{left:2.5%;top:10%;width:170px}
  #card-xian{left:18%;top:46%;width:175px}
  #card-yuncheng{left:26%;top:14%;width:180px}
  #card-beijing{right:28%;top:5%;width:185px;border-color:#d8b4fe}
  #card-shanghai{right:2%;top:20%;width:205px}
  #card-hangzhou{right:2.5%;top:42%;width:190px;border-color:#d8b4fe}
  #card-fuan{right:3%;top:63%;width:190px}
  #card-puning{right:18%;bottom:3.5%;width:200px}
  #card-shenzhen{left:37%;bottom:4%;width:200px;border-color:#38bdf8}

  .map-legend{position:absolute;left:12px;bottom:10px;background:rgba(255,255,255,0.92);border:1px solid var(--line);border-radius:6px;padding:5px 9px;display:flex;align-items:center;gap:10px;font-size:10px;color:#64748b;z-index:10}
  .map-legend .dot{width:8px;height:8px;border-radius:50%;display:inline-block}

  /* ========================================================
     设备与位置按行业大类分布饼图 (Pie Chart Module)
     ======================================================== */
  .pie-stage-frame{position:relative;width:100%;min-height:480px;background:linear-gradient(135deg,#ffffff 0%,#f8fafc 100%);border:1px solid var(--line);border-radius:10px;padding:18px 20px;box-shadow:inset 0 0 10px rgba(0,0,0,0.015);display:grid;grid-template-columns:1fr 1fr;gap:20px;align-items:center;box-sizing:border-box;overflow:hidden}
  #pieChartContainer{width:100%;height:100%;min-height:440px;min-width:0}
  
  .pie-detail-panel{display:flex;flex-direction:column;gap:8px;height:100%;justify-content:center;padding-left:16px;border-left:1px solid #f1f5f9;min-width:0;box-sizing:border-box}
  .pie-metric-row{display:flex;flex-direction:column;gap:4px;background:#ffffff;border:1px solid #e2e8f0;border-radius:8px;padding:8px 12px;box-shadow:0 1px 2px rgba(0,0,0,0.02);transition:all .18s;min-width:0;box-sizing:border-box}
  .pie-metric-row:hover{border-color:var(--blue);box-shadow:var(--shadow-sm);transform:translateX(2px)}
  .pie-row-head{display:flex;align-items:center;justify-content:space-between;gap:8px;min-width:0}
  .pie-row-title{font-size:12.5px;font-weight:700;color:#1e293b;display:flex;align-items:center;gap:6px;min-width:0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
  .pie-dot{width:10px;height:10px;border-radius:3px;flex:none}
  .pie-row-val{font-size:12.5px;font-weight:700;color:var(--blue);font-variant-numeric:tabular-nums;flex:none;white-space:nowrap}
  .pie-row-progress{width:100%;background:#f1f5f9;height:5px;border-radius:3px;overflow:hidden}
  .pie-row-bar{height:100%;border-radius:3px;transition:width .35s ease}
  .pie-row-desc{font-size:11px;color:#64748b;line-height:1.4;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;min-width:0}



  /* 柱状图模块 */
  .chart-tabs{display:flex;gap:4px;background:#e2e8f0;padding:3px;border-radius:8px}
  .chart-tab{border:none;background:transparent;padding:5px 12px;border-radius:6px;font-size:12px;cursor:pointer;color:#475569;font-weight:500;transition:all .15s}
  .chart-tab.active{background:#ffffff;color:var(--blue);font-weight:700;box-shadow:0 1px 2px rgba(0,0,0,0.08)}
  
  .bar-chart-container{display:flex;flex-direction:column;gap:8.5px}
  .bar-chart-row{display:flex;align-items:center;gap:12px;padding:6px 10px;border-radius:8px;transition:background .15s;border:1px solid transparent}
  .bar-chart-row:hover{background:#f8fafc;border-color:#e2e8f0}
  .bar-chart-row.is-filmed{background:#f0fdf4;border-color:#bbf7d0}
  .bar-chart-row.is-filmed:hover{background:#dcfce7}
  
  .bar-row-label{width:220px;flex:none;font-size:13px;font-weight:600;color:#334155;text-align:right;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;display:flex;align-items:center;justify-content:flex-end;gap:6px}
  .bar-row-badge{font-size:11.5px;font-weight:700;padding:1.5px 7px;border-radius:4px;background:#e2e8f0;color:#475569;flex:none}
  .bar-chart-row.is-filmed .bar-row-badge{background:#16a34a;color:#ffffff}
  
  .bar-row-track{flex:1;background:#edf2f7;border-radius:5px;height:26px;position:relative;overflow:hidden;display:flex;align-items:center}
  .bar-row-fill{height:100%;border-radius:5px;transition:width .35s cubic-bezier(.4,0,.2,1);min-width:2px}
  .bar-row-fill.filmed{background:linear-gradient(90deg,#4ade80,#16a34a)}
  .bar-row-fill.unfilmed{background:#cbd5e1;width:2px !important}
  
  .bar-row-val{position:absolute;left:10px;font-size:12px;font-weight:700;white-space:nowrap}
  .bar-row-val.filmed-val{color:#14532d;text-shadow:0 0 2px rgba(255,255,255,0.9)}
  .bar-row-val.unfilmed-val{color:#94a3b8}
  
  .bar-row-meta{width:250px;flex:none;font-size:11.5px;color:var(--muted);text-align:right;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
  .bar-row-meta.filmed-meta{color:#15803d;font-weight:600}

  /* 悬浮提示 Toast */
  #toast{position:fixed;bottom:26px;left:50%;transform:translateX(-50%);background:#0f172a;color:#fff;
    padding:9px 18px;border-radius:9px;font-size:13px;opacity:0;transition:.25s;pointer-events:none;z-index:99;box-shadow:var(--shadow-md)}
  #toast.show{opacity:.95}

  footer{max-width:1180px;margin:0 auto 40px;padding:0 24px;font-size:12px;color:var(--muted);text-align:center}
</style>
<!-- ECharts & html2canvas -->
<script src="https://cdn.jsdelivr.net/npm/echarts@5.4.3/dist/echarts.min.js"></script>
<script src="https://html2canvas.hertzen.com/dist/html2canvas.min.js"></script>
</head>
<body>

<header>
  <div class="header-wrap">
    <h1>国民经济行业具身物理操作大类分布与实测数据分析 · 机器人数据采集</h1>
    <p>分类依据：GB/T 4754—2017《国民经济行业分类》· 聚焦保留的 11 大实体经济门类、66 行业大类与实录数据</p>
    <div class="header-badges">
      <div class="h-badge">11 个实体经济门类</div>
      <div class="h-badge">68,530 Bags 原始数据包</div>
      <div class="h-badge">117 TB 物理交互数据量</div>
      <div class="h-badge">2,281 小时视频时长 (≈95天)</div>
      <div class="h-badge">61 台全网在役/登记设备</div>
      <div class="h-badge">42 处生产网点与部署位置</div>
    </div>
  </div>
</header>

<main>
  <!-- 核心 KPI 汇总 -->
  <div class="kpi-section-title">📊 宏观行业标准体系覆盖 vs. 真实已采集数据规模概览</div>
  <div class="kpi-grid">
    <div class="kpi-card highlight">
      <div class="kpi-num" id="kpi-sectors">11</div>
      <div class="kpi-lbl">实体经济门类</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-num" id="kpi-majors">66</div>
      <div class="kpi-lbl">覆盖行业大类</div>
    </div>
    <div class="kpi-card manual-kpi">
      <div class="kpi-num" id="kpi-manual-majors">2 个门类已拍</div>
      <div class="kpi-lbl">拍摄覆盖门类</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-num" id="kpi-minors">1,009</div>
      <div class="kpi-lbl">包含小类数</div>
    </div>
    <div class="kpi-card collected-kpi">
      <div class="kpi-num">68,530</div>
      <div class="kpi-lbl">已采 Bag 总数</div>
    </div>
    <div class="kpi-card collected-kpi">
      <div class="kpi-num">117 TB</div>
      <div class="kpi-lbl">原始数据总量</div>
    </div>
    <div class="kpi-card collected-kpi">
      <div class="kpi-num">2,281 h</div>
      <div class="kpi-lbl">实录工时 (≈95天)</div>
    </div>
    <div class="kpi-card purple-kpi">
      <div class="kpi-num">51%</div>
      <div class="kpi-lbl">质检接受率 (34.7k)</div>
    </div>
  </div>

  <!-- 全国数据采集网点与场景分布（16:9 地图展示） -->
  <div class="dashboard-block">
    <div class="block-header">
      <div>
        <div class="block-title">
          <span>🗺️ 全国真实数据采集网点与场景空间分布</span>
          <span style="font-size:11.5px;font-weight:600;padding:2px 8px;border-radius:6px;background:#e0f2fe;color:#0284c7;border:1px solid #bae6fd;">16:9 汇报大图</span>
        </div>
        <div style="font-size:12.5px;color:var(--muted);margin-top:3px;">已登记生产网点（33 处）+ 核心城市与对应信息框精准引线全景映射</div>
      </div>
      <button class="btn" onclick="exportMapSlidePNG()" title="导出 16:9 汇报大图">
        <span>📸 导出 16:9 地图大图 (PNG)</span>
      </button>
    </div>

    <div class="map-stage-frame" id="mapStageFrame">
      <div id="chinaMapContainer"></div>
      <!-- 动态引出指示连线 SVG 容器 -->
      <svg id="mapLeaderLinesSvg"></svg>

      <!-- 新疆塔城 -->
      <div class="info-card" id="card-tacheng" onclick="highlightPoint('塔城')">
        <div class="card-header">
          <div class="city-title">📍 新疆 · 塔城</div>
          <span class="tag-dining">🍽️ 餐饮服务</span>
        </div>
        <div class="card-body">
          <div class="bold-spot">新疆瓴英科创</div>
          <div>西北特色烧烤与肉类切配串肉</div>
        </div>
      </div>

      <!-- 陕西西安 -->
      <div class="info-card" id="card-xian" onclick="highlightPoint('西安')">
        <div class="card-header">
          <div class="city-title">📍 陕西 · 西安</div>
          <span class="tag-dining">🍽️ 餐饮服务</span>
        </div>
        <div class="card-body">
          <div class="bold-spot">赵师傅三明治 / 陕西酷盟</div>
          <div>西式快餐制作与新茶饮水吧</div>
        </div>
      </div>

      <!-- 山西运城 -->
      <div class="info-card" id="card-yuncheng" onclick="highlightPoint('运城')">
        <div class="card-header">
          <div class="city-title">📍 山西 · 运城</div>
          <span class="tag-dining">🍽️ 餐饮服务</span>
        </div>
        <div class="card-body">
          <div class="bold-spot">新绛正餐 / 闻喜生日蛋糕</div>
          <div>中式正餐炒菜出餐与蛋糕烘焙裱花</div>
        </div>
      </div>

      <!-- 北京 (补充) -->
      <div class="info-card" id="card-beijing" onclick="highlightPoint('北京')">
        <div class="card-header">
          <div class="city-title">🌟 北京 (核心基地)</div>
          <span class="tag-new">🌟 华北核心</span>
        </div>
        <div class="card-body">
          <div class="bold-spot">船歌 / 湖嗦 / 还湘 / 柠季</div>
          <div>包饺子、出餐配菜、刀工切配、新茶饮</div>
        </div>
      </div>

      <!-- 上海 -->
      <div class="info-card" id="card-shanghai" onclick="highlightPoint('上海')">
        <div class="card-header">
          <div class="city-title">📍 上海 (多区网点)</div>
          <span class="tag-factory">🏭 制造/餐饮/仓储</span>
        </div>
        <div class="card-body">
          <div class="bold-spot">奉贤鞋垫 / 宝山面条与包裹 / 黄浦煎饼</div>
          <div>鞋底加工、餐饮面食煎饼、物料包裹搬运</div>
        </div>
      </div>

      <!-- 杭州 (补充) -->
      <div class="info-card" id="card-hangzhou" onclick="highlightPoint('杭州')">
        <div class="card-header">
          <div class="city-title">🌟 浙江 · 杭州</div>
          <span class="tag-new">🧋 数字化新茶饮</span>
        </div>
        <div class="card-body">
          <div class="bold-spot">淡马茶室</div>
          <div>切水果煮茶、茶道标准化水吧动作</div>
        </div>
      </div>

      <!-- 福建福安 -->
      <div class="info-card" id="card-fuan" onclick="highlightPoint('宁德/福安')">
        <div class="card-header">
          <div class="city-title">📍 福建 · 宁德福安</div>
          <span class="tag-factory">🏭 电子与石材</span>
        </div>
        <div class="card-body">
          <div class="bold-spot">捷辉电子 / 万嘉石业</div>
          <div>电子元器件插件装配与石材切割打磨</div>
        </div>
      </div>

      <!-- 广东揭阳普宁 -->
      <div class="info-card" id="card-puning" onclick="highlightPoint('揭阳/普宁')">
        <div class="card-header">
          <div class="city-title">📍 广东 · 揭阳普宁</div>
          <span class="tag-factory">🏭 纺织服装制造</span>
        </div>
        <div class="card-body">
          <div class="bold-spot">流沙西街道 / 谢斌工厂 / 包装厂</div>
          <div>衣服裁剪、缝纫拼接与整烫制衣流水线</div>
        </div>
      </div>

      <!-- 广东深圳 -->
      <div class="info-card" id="card-shenzhen" onclick="highlightPoint('深圳')">
        <div class="card-header">
          <div class="city-title">📍 广东 · 深圳</div>
          <span class="tag-factory">🏭 精密机加制造</span>
        </div>
        <div class="card-body">
          <div class="bold-spot">越康达科技 (观澜机加车间)</div>
          <div>数控机床冷加工、精密车铣刨磨操作</div>
        </div>
      </div>

      <!-- 图例 -->
      <div class="map-legend">
        <span style="font-weight:600;color:#1e293b;">地图图例:</span>
        <div><span class="dot" style="background:rgba(59,130,246,0.25);border:1px solid #93c5fd;border-radius:2px;width:9px;height:9px;"></span> 覆盖省份</div>
        <div><span class="dot" style="background:#2563eb;"></span> 工业工厂</div>
        <div><span class="dot" style="background:#d97706;"></span> 餐饮服务</div>
        <div><span class="dot" style="background:#059669;"></span> 仓储运输</div>
        <div><span class="dot" style="background:#9333ea;"></span> 核心枢纽</div>
      </div>
    </div>
  </div>

  <!-- 全网设备与部署位置 · 行业大类分布饼图 (16:9 汇报展示) -->
  <div class="dashboard-block" id="pieChartSection">
    <div class="block-header">
      <div>
        <div class="block-title">
          <span>🥧 全网设备与部署位置 · 行业大类分布饼图</span>
          <span style="font-size:11.5px;font-weight:600;padding:2px 8px;border-radius:6px;background:#fef3c7;color:#b45309;border:1px solid #fde68a;">16:9 饼图专题</span>
        </div>
        <div style="font-size:12.5px;color:var(--muted);margin-top:3px;">按 GB/T 4754 行业大类划分全网 61 台在役/登记设备与 42 处部署位置的占比分布</div>
      </div>
      <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap">
        <div class="chart-tabs" id="pie-metric-tabs">
          <button class="chart-tab active" data-pm="devices">按设备数量占比 (%)</button>
          <button class="chart-tab" data-pm="locations">按部署位置/网点数占比 (%)</button>
          <button class="chart-tab" data-pm="hours">按实录工时占比 (%)</button>
        </div>
        <button class="btn" onclick="exportPieSlidePNG()" title="导出 16:9 饼图高清图">
          <span>📸 导出 16:9 饼图大图 (PNG)</span>
        </button>
      </div>
    </div>

    <div class="pie-stage-frame" id="pieStageFrame">
      <!-- 左：ECharts 实心饼图 -->
      <div id="pieChartContainer"></div>

      <!-- 右：行业大类占比明细清单 -->
      <div class="pie-detail-panel" id="pieDetailPanel"></div>
    </div>
  </div>



  <!-- 11 大实体经济行业门类拍摄覆盖柱状图 (已拍绿色/未拍灰色标0) -->
  <div class="dashboard-block">
    <div class="block-header">
      <div>
        <div class="block-title">
          <span>📈 11 大实体经济行业门类拍摄覆盖柱状图（小类视角）</span>
          <span style="font-size:11.5px;font-weight:600;padding:2px 8px;border-radius:6px;background:#dcfce7;color:#15803d;border:1px solid #bbf7d0;">门类大标题对比</span>
        </div>
        <div style="font-size:12.5px;color:var(--muted);margin-top:3px;">
          已拍摄行业门类显示为 <b style="color:#16a34a">绿色</b> 并展示实际拍摄覆盖的小类数；未拍摄门类显示为 <b style="color:#64748b">灰色</b> 并标示为 0
        </div>
      </div>
      <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
        <div class="chart-tabs" id="sector-bar-sort-tabs">
          <button class="chart-tab active" data-sort="filmedFirst">已拍门类优先</button>
          <button class="chart-tab" data-sort="letterOrder">按国标代码排序 (A → Q)</button>
        </div>
      </div>
    </div>
    <div class="bar-chart-container" id="bar-chart-container"></div>
  </div>
</main>

<footer id="footer"></footer>
<div id="toast"></div>

<script>
const DATA = __DATA__;
let activePieMetric = "devices";       // devices | locations | hours
let sectorBarSortMode = "filmedFirst"; // filmedFirst | letterOrder

// 已覆盖拍摄小类与大类映射字典（包含全网已部署/实测网点）
const FILMED_MAP = {
  "62": ["正餐服务", "快餐服务", "其他饮料及冷饮服务"],
  "18": ["其他机织服装制造", "运动机织服装制造", "运动休闲针织服装制造", "其他针织或钩针编织服装制造", "服饰制造"],
  "19": ["皮鞋制造", "其他皮革制品制造"],
  "33": ["机械零部件加工"],
  "34": ["机械零部件加工"],
  "39": ["电子元器件制造", "计算机零部件制造"],
  "30": ["建筑用石加工"],
  "59": ["装卸搬运", "通用仓储"],
  "50": ["建筑幕墙装饰和装修"]
};

// 全网设备与位置按行业大类分布数据集
const MAJOR_PIE_DATA = [
  {
    code: "62",
    name: "62 餐饮业",
    sector: "H 住宿和餐饮业",
    color: "#d97706",
    devices: 34,
    locations: 25,
    hours: 2277,
    sites: "北京(6大门店/7工位)、西安(赵师傅三明治/酷盟水吧)、杭州(淡马茶室)、新疆塔城(瓴英特色烧烤)、上海(宝山面条/黄浦杂粮煎饼)、山西运城(新绛正餐5批/闻喜生日蛋糕1批)",
    desc: "中式正餐炒菜出餐、刀工切配、包饺子面点、新茶饮切果煮茶水吧、三明治西餐、特色烧烤串肉、杂粮煎饼、生日蛋糕烘焙裱花"
  },
  {
    code: "18",
    name: "18 纺织服装、服饰业",
    sector: "C 制造业",
    color: "#2563eb",
    devices: 15,
    locations: 10,
    hours: 0,
    sites: "广东揭阳普宁(流沙西街道车间、谢斌工厂、包装材料厂/鼎尔麒制衣流水线共10批)",
    desc: "服装裁剪、缝纫拼接、熨烫定型、服饰整烫包装制衣流水线"
  },
  {
    code: "33, 34",
    name: "33/34 金属制品与通用设备制造业",
    sector: "C 制造业",
    color: "#0284c7",
    devices: 4,
    locations: 3,
    hours: 4,
    sites: "广东深圳(越康达科技观澜机加车间3批)",
    desc: "数控机床冷加工操作、五金零部件车铣刨磨、精密机械结构件加工"
  },
  {
    code: "19",
    name: "19 皮革、毛皮及其制品和制鞋业",
    sector: "C 制造业",
    color: "#059669",
    devices: 3,
    locations: 2,
    hours: 0,
    sites: "上海奉贤(鞋垫与鞋底加工车间2批)",
    desc: "鞋垫裁剪贴合、鞋面缝合加工、鞋底压胶流水线"
  },
  {
    code: "39, 30",
    name: "39/30 电子通信与非金属矿物制品业",
    sector: "C 制造业",
    color: "#ec4899",
    devices: 3,
    locations: 3,
    hours: 0,
    sites: "福建宁德福安(捷辉电子装配2批、万嘉石业加工厂1批)",
    desc: "电子元器件插件组装、石材打磨切割精加工"
  },
  {
    code: "59",
    name: "59 装卸搬运和仓储业",
    sector: "G 交通运输、仓储和邮政业",
    color: "#7c3aed",
    devices: 2,
    locations: 2,
    hours: 0,
    sites: "上海宝山(物料包裹仓储物流中心2批)",
    desc: "物料包裹装卸搬运、冷链仓储分拣、货物分流码垛"
  }
];

// 预处理 11 大行业门类统计数据
const SECTOR_STATS = DATA.map(cat => {
  let catMinorCount = 0;
  const filmedMinorsSet = new Set();

  cat.majors.forEach(m => {
    const meds = m.mediums || [];
    meds.forEach(md => {
      (md.minors || []).forEach(mn => {
        catMinorCount++;
        const targetFilmed = FILMED_MAP[m.code] || [];
        if (targetFilmed.includes(mn.name)) {
          filmedMinorsSet.add(mn.name);
        }
      });
    });
  });

  const filmedMinorsList = Array.from(filmedMinorsSet);
  const isFilmed = filmedMinorsList.length > 0;

  return {
    letter: cat.letter,
    name: cat.name,
    nMajors: cat.majors.length,
    totalMinors: catMinorCount,
    isFilmed: isFilmed,
    filmedCount: filmedMinorsList.length,
    filmedMinors: filmedMinorsList
  };
});

const fmtDate = () => {
  const d = new Date(), p = n => String(n).padStart(2, "0");
  return d.getFullYear() + "-" + p(d.getMonth()+1) + "-" + p(d.getDate()) + " " + p(d.getHours()) + ":" + p(d.getMinutes());
};

// 刷新状态与所有模块
function refresh(){
  const total = DATA.length;
  const totMajors = DATA.reduce((a, c) => a + c.majors.length, 0);
  const totFilmedSectors = SECTOR_STATS.filter(s => s.isFilmed).length;
  const totMinors = SECTOR_STATS.reduce((a, b) => a + b.totalMinors, 0);

  document.getElementById("kpi-sectors").textContent = total;
  document.getElementById("kpi-majors").textContent = totMajors;
  document.getElementById("kpi-manual-majors").textContent = `${totFilmedSectors} 个门类已拍`;
  document.getElementById("kpi-minors").textContent = totMinors.toLocaleString();

  renderBarChart();
  renderPieChartSection();
}

// 渲染饼图大类分析看板
let pieChartInstance = null;
function renderPieChartSection(){
  const dom = document.getElementById("pieChartContainer");
  const detailPanel = document.getElementById("pieDetailPanel");
  if (!dom || !detailPanel) return;

  if (!pieChartInstance) {
    pieChartInstance = echarts.init(dom);
    window.addEventListener("resize", () => pieChartInstance && pieChartInstance.resize());
  }

  const totalVal = MAJOR_PIE_DATA.reduce((acc, cur) => acc + (cur[activePieMetric] || 0), 0);
  const chartData = MAJOR_PIE_DATA.map(item => {
    const val = item[activePieMetric] || 0;
    return {
      name: item.name,
      value: val,
      itemStyle: { color: item.color },
      originalItem: item
    };
  });

  const unit = activePieMetric === "devices" ? "台设备" : activePieMetric === "locations" ? "处位置" : "小时";
  const titleText = activePieMetric === "devices" ? "全网设备分布" : activePieMetric === "locations" ? "部署网点分布" : "实录时长分布";

  const option = {
    backgroundColor: "transparent",
    tooltip: {
      trigger: "item",
      backgroundColor: "rgba(15, 23, 42, 0.92)",
      borderColor: "#334155",
      textStyle: { color: "#ffffff", fontSize: 12.5 },
      formatter: function(params) {
        const item = params.data.originalItem;
        const pct = totalVal > 0 ? ((params.value / totalVal) * 100).toFixed(1) : 0;
        return `
          <div style="font-weight:700;margin-bottom:4px;border-bottom:1px solid rgba(255,255,255,0.2);padding-bottom:2px">
            ${item.name} (${item.sector})
          </div>
          <div>占比: <b>${pct}%</b> (${params.value} ${unit})</div>
          <div style="margin-top:4px;color:#94a3b8;font-size:11px">📍 部署网点: ${item.sites}</div>
          <div style="color:#cbd5e1;font-size:11px">🛠️ 典型操作: ${item.desc}</div>
        `;
      }
    },
    series: [
      {
        name: titleText,
        type: "pie",
        radius: "56%",
        center: ["48%", "50%"],
        avoidLabelOverlap: true,
        itemStyle: {
          borderColor: "#ffffff",
          borderWidth: 2
        },
        labelLine: {
          show: true,
          length: 8,
          length2: 10,
          smooth: true
        },
        label: {
          show: true,
          formatter: "{b}\n{d}%",
          fontSize: 11,
          fontWeight: 600,
          color: "#334155"
        },
        emphasis: {
          label: {
            show: true,
            fontSize: 12.5,
            fontWeight: "bold"
          },
          itemStyle: {
            shadowBlur: 10,
            shadowOffsetX: 0,
            shadowColor: "rgba(0, 0, 0, 0.2)"
          }
        },
        data: chartData
      }
    ]
  };

  pieChartInstance.setOption(option, true);

  // 渲染右侧明细面板
  detailPanel.innerHTML = "";
  MAJOR_PIE_DATA.forEach(item => {
    const val = item[activePieMetric] || 0;
    const pct = totalVal > 0 ? ((val / totalVal) * 100).toFixed(1) : 0;

    const row = document.createElement("div");
    row.className = "pie-metric-row";
    row.innerHTML = `
      <div class="pie-row-head">
        <div class="pie-row-title">
          <span class="pie-dot" style="background:${item.color}"></span>
          <span>${item.name}</span>
        </div>
        <div class="pie-row-val">${pct}% <span style="font-size:11.5px;font-weight:400;color:var(--muted)">(${val} ${unit})</span></div>
      </div>
      <div class="pie-row-progress">
        <div class="pie-row-bar" style="width:${pct}%;background:${item.color}"></div>
      </div>
      <div class="pie-row-desc" title="${item.sites}">📍 ${item.sites}</div>
    `;
    detailPanel.appendChild(row);
  });
}

function exportPieSlidePNG() {
  const frame = document.getElementById("pieStageFrame");
  if (!frame) return;
  toast("正在生成 16:9 饼图高清大图...");

  html2canvas(frame, {
    scale: 2,
    useCORS: true,
    backgroundColor: "#ffffff"
  }).then(canvas => {
    const link = document.createElement("a");
    link.download = "行业大类设备与位置分布饼图_16x9.png";
    link.href = canvas.toDataURL("image/png");
    link.click();
    toast("已成功导出 16:9 饼图大图");
  }).catch(err => {
    toast("导出失败，请使用浏览器截图");
  });
}

// 渲染 11 实体经济行业门类拍摄覆盖柱状图 (已拍绿色 / 未拍灰色标0)
function renderBarChart(){
  const container = document.getElementById("bar-chart-container");
  container.innerHTML = "";

  const list = [...SECTOR_STATS];

  // 排序
  if (sectorBarSortMode === "filmedFirst") {
    list.sort((a, b) => {
      if (a.isFilmed !== b.isFilmed) return b.isFilmed ? 1 : -1;
      if (b.filmedCount !== a.filmedCount) return b.filmedCount - a.filmedCount;
      return a.letter.localeCompare(b.letter);
    });
  } else if (sectorBarSortMode === "letterOrder") {
    list.sort((a, b) => a.letter.localeCompare(b.letter));
  }

  const maxFilmed = Math.max(...SECTOR_STATS.map(s => s.filmedCount), 3);

  list.forEach(s => {
    const row = document.createElement("div");
    row.className = "bar-chart-row" + (s.isFilmed ? " is-filmed" : "");

    let fillWidth = "2px";
    let valHtml = "";
    let metaHtml = "";

    if (s.isFilmed) {
      const pct = ((s.filmedCount / maxFilmed) * 100).toFixed(1);
      fillWidth = `${Math.max(pct, 25)}%`;
      valHtml = `<span class="bar-row-val filmed-val">✅ 已拍 ${s.filmedCount} 个小类</span>`;
      metaHtml = `<span class="bar-row-meta filmed-meta" title="包含已拍小类: ${s.filmedMinors.join('、')}">覆盖: ${s.filmedMinors.join('、')} (门类共${s.totalMinors}小类)</span>`;
    } else {
      valHtml = `<span class="bar-row-val unfilmed-val">0</span>`;
      metaHtml = `<span class="bar-row-meta" title="未拍摄 · 门类包含 ${s.totalMinors} 个小类">未拍摄 (门类共 ${s.totalMinors} 个小类待拓展)</span>`;
    }

    row.innerHTML = `
      <div class="bar-row-label" title="${s.letter} ${s.name}">
        <span class="bar-row-badge">${s.letter}</span>
        <span style="overflow:hidden;text-overflow:ellipsis">${s.name}</span>
      </div>
      <div class="bar-row-track">
        <div class="bar-row-fill ${s.isFilmed ? 'filmed' : 'unfilmed'}" style="width:${fillWidth}"></div>
        ${valHtml}
      </div>
      ${metaHtml}
    `;

    container.appendChild(row);
  });
}

// 事件监听绑定
document.getElementById("sector-bar-sort-tabs").addEventListener("click", e => {
  const tab = e.target.closest(".chart-tab"); if (!tab) return;
  document.querySelectorAll("#sector-bar-sort-tabs .chart-tab").forEach(t => t.classList.remove("active"));
  tab.classList.add("active");
  sectorBarSortMode = tab.dataset.sort;
  renderBarChart();
});

document.getElementById("pie-metric-tabs").addEventListener("click", e => {
  const tab = e.target.closest(".chart-tab"); if (!tab) return;
  document.querySelectorAll("#pie-metric-tabs .chart-tab").forEach(t => t.classList.remove("active"));
  tab.classList.add("active");
  activePieMetric = tab.dataset.pm;
  renderPieChartSection();
});

function toast(msg){
  const t = document.getElementById("toast");
  t.textContent = msg; t.classList.add("show");
  setTimeout(() => t.classList.remove("show"), 1800);
}

// --- 全国地图展示与对应卡片指示引线模块 ---
let chinaMapChart = null;
const mapPoints = [
  { name: '新疆 · 塔城', cityName: '塔城', cardId: 'card-tacheng', value: [82.9803, 46.7453, 20], color: '#d97706' },
  { name: '陕西 · 西安', cityName: '西安', cardId: 'card-xian', value: [108.9398, 34.3416, 25], color: '#d97706' },
  { name: '山西 · 运城', cityName: '运城', cardId: 'card-yuncheng', value: [111.2269, 35.6158, 30], color: '#059669' },
  { name: '北京', cityName: '北京', cardId: 'card-beijing', value: [116.4074, 39.9042, 35], color: '#9333ea' },
  { name: '上海', cityName: '上海', cardId: 'card-shanghai', value: [121.4737, 31.2304, 45], color: '#2563eb' },
  { name: '浙江 · 杭州', cityName: '杭州', cardId: 'card-hangzhou', value: [120.1551, 30.2741, 30], color: '#9333ea' },
  { name: '福建 · 宁德福安', cityName: '宁德/福安', cardId: 'card-fuan', value: [119.6495, 27.0867, 25], color: '#2563eb' },
  { name: '广东 · 揭阳普宁', cityName: '揭阳/普宁', cardId: 'card-puning', value: [116.1662, 23.2974, 50], color: '#2563eb' },
  { name: '广东 · 深圳', cityName: '深圳', cardId: 'card-shenzhen', value: [114.0579, 22.5431, 40], color: '#0284c7' }
];

async function initChinaMap() {
  const dom = document.getElementById('chinaMapContainer');
  if (!dom) return;
  chinaMapChart = echarts.init(dom);

  try {
    const res = await fetch('https://geo.datav.aliyun.com/areas_v3/bound/100000_full.json');
    const chinaJson = await res.json();
    echarts.registerMap('china', chinaJson);
    renderMapECharts();
  } catch (e) {
    console.warn("Using offline map mode", e);
    renderMapOffline();
  }

  // 监听地图渲染完成与尺寸变化，动态绘制引线
  chinaMapChart.on('finished', updateLeaderLines);
  window.addEventListener('resize', () => {
    if (chinaMapChart) {
      chinaMapChart.resize();
      setTimeout(updateLeaderLines, 100);
    }
  });
  setTimeout(updateLeaderLines, 300);
}

function renderMapECharts() {
  const provinceColorMap = {
    // 餐饮服务 -> 暖橙色 (#d97706)
    "新疆": { bg: "rgba(217, 119, 6, 0.16)", border: "#fde68a", hover: "rgba(217, 119, 6, 0.3)" },
    "新疆维吾尔自治区": { bg: "rgba(217, 119, 6, 0.16)", border: "#fde68a", hover: "rgba(217, 119, 6, 0.3)" },
    "陕西": { bg: "rgba(217, 119, 6, 0.16)", border: "#fde68a", hover: "rgba(217, 119, 6, 0.3)" },
    "陕西省": { bg: "rgba(217, 119, 6, 0.16)", border: "#fde68a", hover: "rgba(217, 119, 6, 0.3)" },
    "山西": { bg: "rgba(217, 119, 6, 0.16)", border: "#fde68a", hover: "rgba(217, 119, 6, 0.3)" },
    "山西省": { bg: "rgba(217, 119, 6, 0.16)", border: "#fde68a", hover: "rgba(217, 119, 6, 0.3)" },

    // 工业制造 / 综合 -> 制造蓝 (#2563eb / #0284c7)
    "上海": { bg: "rgba(37, 99, 235, 0.16)", border: "#bfdbfe", hover: "rgba(37, 99, 235, 0.3)" },
    "上海市": { bg: "rgba(37, 99, 235, 0.16)", border: "#bfdbfe", hover: "rgba(37, 99, 235, 0.3)" },
    "福建": { bg: "rgba(37, 99, 235, 0.16)", border: "#bfdbfe", hover: "rgba(37, 99, 235, 0.3)" },
    "福建省": { bg: "rgba(37, 99, 235, 0.16)", border: "#bfdbfe", hover: "rgba(37, 99, 235, 0.3)" },
    "广东": { bg: "rgba(2, 132, 199, 0.16)", border: "#bae6fd", hover: "rgba(2, 132, 199, 0.3)" },
    "广东省": { bg: "rgba(2, 132, 199, 0.16)", border: "#bae6fd", hover: "rgba(2, 132, 199, 0.3)" },

    // 核心产出枢纽 -> 核心紫 (#9333ea)
    "北京": { bg: "rgba(147, 51, 234, 0.18)", border: "#e9d5ff", hover: "rgba(147, 51, 234, 0.32)" },
    "北京市": { bg: "rgba(147, 51, 234, 0.18)", border: "#e9d5ff", hover: "rgba(147, 51, 234, 0.32)" },
    "浙江": { bg: "rgba(147, 51, 234, 0.18)", border: "#e9d5ff", hover: "rgba(147, 51, 234, 0.32)" },
    "浙江省": { bg: "rgba(147, 51, 234, 0.18)", border: "#e9d5ff", hover: "rgba(147, 51, 234, 0.32)" }
  };

  const regionsConfig = Object.entries(provinceColorMap).map(([pName, cfg]) => ({
    name: pName,
    itemStyle: {
      areaColor: cfg.bg,
      borderColor: cfg.border,
      borderWidth: 1.2
    },
    emphasis: {
      itemStyle: {
        areaColor: cfg.hover
      }
    }
  }));

  const option = {
    backgroundColor: 'transparent',
    geo: {
      map: 'china',
      roam: false,
      zoom: 1.18,
      center: [106.5, 36.0],
      label: { show: false },
      itemStyle: {
        areaColor: '#f1f5f9',
        borderColor: '#cbd5e1',
        borderWidth: 1,
        shadowColor: 'rgba(148, 163, 184, 0.15)',
        shadowBlur: 8
      },
      emphasis: {
        itemStyle: { areaColor: '#e2e8f0' },
        label: { show: false }
      },
      regions: regionsConfig
    },
    series: [
      // 城市散点与涟漪光圈
      {
        type: 'effectScatter',
        coordinateSystem: 'geo',
        zlevel: 2,
        data: mapPoints.map(p => ({
          name: p.name,
          cityName: p.cityName,
          value: p.value,
          itemStyle: { color: p.color }
        })),
        symbolSize: 13,
        showEffectOn: 'render',
        rippleEffect: { brushType: 'stroke', scale: 3.5, period: 3.5 }
      }
    ]
  };
  chinaMapChart.setOption(option);
}

function renderMapOffline() {
  const option = {
    backgroundColor: 'transparent',
    grid: { left: '8%', right: '8%', top: '10%', bottom: '10%' },
    xAxis: { min: 73, max: 135, show: false },
    yAxis: { min: 18, max: 54, show: false },
    series: [
      {
        type: 'effectScatter',
        zlevel: 2,
        data: mapPoints.map(p => ({
          name: p.name,
          cityName: p.cityName,
          value: p.value,
          itemStyle: { color: p.color }
        })),
        symbolSize: 15,
        rippleEffect: { scale: 3, brushType: 'stroke' }
      }
    ]
  };
  chinaMapChart.setOption(option);
}

// 动态计算并绘制“城市坐标点 -> 信息卡片”指示折线
function updateLeaderLines() {
  const svg = document.getElementById('mapLeaderLinesSvg');
  const stage = document.getElementById('mapStageFrame');
  if (!svg || !stage || !chinaMapChart) return;

  const stageRect = stage.getBoundingClientRect();
  let svgPaths = '';

  mapPoints.forEach(p => {
    const card = document.getElementById(p.cardId);
    if (!card) return;

    // 获取城市点在容器中的像素坐标
    let ptPixel = null;
    try {
      ptPixel = chinaMapChart.convertToPixel('geo', [p.value[0], p.value[1]]);
    } catch(e){}

    // 降级支持
    if (!ptPixel || isNaN(ptPixel[0])) {
      try {
        ptPixel = chinaMapChart.convertToPixel({ seriesIndex: 0 }, [p.value[0], p.value[1]]);
      } catch(e){}
    }

    if (!ptPixel) return;
    const px = ptPixel[0];
    const py = ptPixel[1];

    // 获取信息卡片在 stage 容器中的相对坐标
    const cRect = card.getBoundingClientRect();
    const cLeft = cRect.left - stageRect.left;
    const cTop = cRect.top - stageRect.top;
    const cRight = cRect.right - stageRect.left;
    const cBottom = cRect.bottom - stageRect.top;
    const cMidX = (cLeft + cRight) / 2;
    const cMidY = (cTop + cBottom) / 2;

    // 判断卡片相对城市点的位置，选择最贴合的卡片边缘连接锚点与折点
    let anchorX = cLeft;
    let anchorY = cTop + 14; // 对齐卡片标题行
    let pathD = '';

    if (cRight < px) {
      // 卡片在城市点左侧
      anchorX = cRight;
      anchorY = Math.min(Math.max(cTop + 16, py), cBottom - 16);
      const midX = (anchorX + px) / 2;
      pathD = `M ${px} ${py} L ${midX} ${py} L ${anchorX} ${anchorY}`;
    } else if (cLeft > px) {
      // 卡片在城市点右侧
      anchorX = cLeft;
      anchorY = Math.min(Math.max(cTop + 16, py), cBottom - 16);
      const midX = (anchorX + px) / 2;
      pathD = `M ${px} ${py} L ${midX} ${py} L ${anchorX} ${anchorY}`;
    } else if (cBottom < py) {
      // 卡片在城市点上方
      anchorX = cMidX;
      anchorY = cBottom;
      const midY = (anchorY + py) / 2;
      pathD = `M ${px} ${py} L ${px} ${midY} L ${anchorX} ${anchorY}`;
    } else {
      // 卡片在城市点下方
      anchorX = cMidX;
      anchorY = cTop;
      const midY = (anchorY + py) / 2;
      pathD = `M ${px} ${py} L ${px} ${midY} L ${anchorX} ${anchorY}`;
    }

    svgPaths += `
      <g class="leader-line-group" data-city="${p.cityName}">
        <!-- 底层发光微光线 -->
        <path d="${pathD}" fill="none" stroke="${p.color}" stroke-width="3.5" opacity="0.22" stroke-linecap="round" stroke-linejoin="round" />
        <!-- 顶层虚实结合折线 -->
        <path d="${pathD}" fill="none" stroke="${p.color}" stroke-width="1.6" opacity="0.85" stroke-dasharray="4 2" stroke-linecap="round" stroke-linejoin="round" />
        <!-- 卡片连接端点小圆点 -->
        <circle cx="${anchorX}" cy="${anchorY}" r="3" fill="${p.color}" />
        <!-- 城市地图端点微光环 -->
        <circle cx="${px}" cy="${py}" r="2" fill="#ffffff" />
      </g>
    `;
  });

  svg.innerHTML = svgPaths;
}

function highlightPoint(cityName) {
  const cards = document.querySelectorAll('.map-stage-frame .info-card');
  cards.forEach(c => c.style.borderColor = '#cbd5e1');
  
  const targetCard = Array.from(cards).find(c => c.innerText.includes(cityName));
  if (targetCard) {
    targetCard.style.borderColor = 'var(--blue)';
    targetCard.style.transform = 'translateY(-4px) scale(1.04)';
    setTimeout(() => {
      targetCard.style.transform = '';
    }, 1500);
  }
}

function exportMapSlidePNG() {
  const frame = document.getElementById('mapStageFrame');
  if (!frame) return;
  toast("正在生成 16:9 高清大图...");

  html2canvas(frame, {
    scale: 2,
    useCORS: true,
    backgroundColor: '#ffffff'
  }).then(canvas => {
    const link = document.createElement('a');
    link.download = '全国数据采集网点与场景分布_16x9.png';
    link.href = canvas.toDataURL('image/png');
    link.click();
    toast("已成功导出 16:9 高清大图");
  }).catch(err => {
    toast("导出失败，请使用浏览器截图");
  });
}

// 初始化
refresh();
initChinaMap();

document.getElementById("footer").textContent =
  "生成时间 " + fmtDate() + " · 数据源：GB/T 4754—2017《国民经济行业分类》（11 大实体经济门类）+ 机器人数据采集（68,530 Bags / 117TB / 2,281h / 61设备 / 42网点）· 脚本：tools/gen_industry_selector.py";
</script>
</body>
</html>
"""

if __name__ == "__main__":
    main()
