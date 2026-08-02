"use client";

import { useCallback, useEffect, useMemo, useState } from "react";

type Counts = {
  discovered: number; accepted: number; rejected: number; deferred: number;
  archived: number; processed: number; processingFailed: number;
};
type Layer = { name: string; fileCount: number; totalBytes: number };
type RouteSummary = {
  store: string; station: string; date: string; bagCount: number;
  accepted: number; rejected: number; pending: number; processed: number; sizeBytes: number;
  durationMs?: number;
};
type ReportSnapshot = {
  status: "ready" | "waiting";
  generatedAt: string | null; receivedAt: string | null; sourceKind: string;
  counts: Counts; totalBytes: number; totalDurationMs: number;
  layers: Layer[]; routes: RouteSummary[];
};
type StoreAggregate = {
  name: string; bagCount: number; accepted: number; rejected: number; pending: number;
  processed: number; sizeBytes: number; durationMs: number; stations: Set<string>; dates: Set<string>;
};
type DailyAggregate = {
  date: string; bagCount: number; accepted: number; rejected: number; pending: number;
  processed: number; sizeBytes: number; durationMs: number;
};

const ALL_STORES = "全部门店";
const emptySnapshot: ReportSnapshot = {
  status: "waiting", generatedAt: null, receivedAt: null, sourceKind: "等待首次同步",
  counts: { discovered: 0, accepted: 0, rejected: 0, deferred: 0, archived: 0, processed: 0, processingFailed: 0 },
  totalBytes: 0, totalDurationMs: 0, layers: [], routes: [],
};

const nf = new Intl.NumberFormat("zh-CN");
const formatNumber = (value: number) => nf.format(Math.round(value || 0));
function formatBytes(value: number) {
  if (!value) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB", "PB"];
  const exponent = Math.min(Math.floor(Math.log(value) / Math.log(1024)), units.length - 1);
  const amount = value / 1024 ** exponent;
  return `${amount >= 100 ? amount.toFixed(0) : amount.toFixed(1)} ${units[exponent]}`;
}
function formatDuration(value: number, compact = false) {
  if (!value) return compact ? "0h" : "0 小时";
  const hours = value / 3_600_000;
  if (hours >= 1) return compact ? `${hours.toFixed(1)}h` : `${hours.toFixed(1)} 小时`;
  const minutes = Math.round(value / 60_000);
  return compact ? `${minutes}m` : `${minutes} 分钟`;
}
function formatDate(value: string | null) {
  if (!value) return "等待数据";
  return new Intl.DateTimeFormat("zh-CN", {
    month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false,
  }).format(new Date(value));
}
function shortDate(value: string) {
  const [, month = "", day = ""] = value.split("-");
  return month && day ? `${month}/${day}` : value;
}
const percent = (value: number, total: number) => total ? Math.min(100, Math.max(0, value / total * 100)) : 0;
const isCalendarDate = (value: string) => /^\d{4}-\d{2}-\d{2}$/.test(value);

export default function Home() {
  const [snapshot, setSnapshot] = useState<ReportSnapshot>(emptySnapshot);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [selectedStore, setSelectedStore] = useState(ALL_STORES);

  const refresh = useCallback(async () => {
    try {
      const response = await fetch("/api/report", { cache: "no-store" });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      setSnapshot(await response.json() as ReportSnapshot);
      setError("");
    } catch {
      setError("暂时无法读取云端报告，正在自动重试");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    const initialRefresh = window.setTimeout(() => void refresh(), 0);
    const refreshTimer = window.setInterval(() => void refresh(), 60_000);
    return () => { window.clearTimeout(initialRefresh); window.clearInterval(refreshTimer); };
  }, [refresh]);

  const durationPerByte = snapshot.totalBytes ? snapshot.totalDurationMs / snapshot.totalBytes : 0;
  const routeDuration = useCallback((route: RouteSummary) =>
    route.durationMs && route.durationMs > 0 ? route.durationMs : route.sizeBytes * durationPerByte,
  [durationPerByte]);

  const stores = useMemo(() => {
    const grouped = new Map<string, StoreAggregate>();
    for (const route of snapshot.routes) {
      const item = grouped.get(route.store) ?? {
        name: route.store, bagCount: 0, accepted: 0, rejected: 0, pending: 0, processed: 0,
        sizeBytes: 0, durationMs: 0, stations: new Set<string>(), dates: new Set<string>(),
      };
      item.bagCount += route.bagCount;
      item.accepted += route.accepted;
      item.rejected += route.rejected;
      item.pending += route.pending;
      item.processed += route.processed;
      item.sizeBytes += route.sizeBytes;
      item.durationMs += routeDuration(route);
      if (route.station && route.station !== "未分类") item.stations.add(route.station);
      if (isCalendarDate(route.date)) item.dates.add(route.date);
      grouped.set(route.store, item);
    }
    return [...grouped.values()].sort((a, b) => b.durationMs - a.durationMs);
  }, [snapshot.routes, routeDuration]);

  const activeStore = selectedStore === ALL_STORES || stores.some(store => store.name === selectedStore)
    ? selectedStore : ALL_STORES;
  const filteredRoutes = useMemo(() => activeStore === ALL_STORES
    ? snapshot.routes
    : snapshot.routes.filter(route => route.store === activeStore), [snapshot.routes, activeStore]);

  const daily = useMemo(() => {
    const grouped = new Map<string, DailyAggregate>();
    for (const route of filteredRoutes) {
      if (!isCalendarDate(route.date)) continue;
      const item = grouped.get(route.date) ?? {
        date: route.date, bagCount: 0, accepted: 0, rejected: 0, pending: 0,
        processed: 0, sizeBytes: 0, durationMs: 0,
      };
      item.bagCount += route.bagCount;
      item.accepted += route.accepted;
      item.rejected += route.rejected;
      item.pending += route.pending;
      item.processed += route.processed;
      item.sizeBytes += route.sizeBytes;
      item.durationMs += routeDuration(route);
      grouped.set(route.date, item);
    }
    return [...grouped.values()].sort((a, b) => a.date.localeCompare(b.date));
  }, [filteredRoutes, routeDuration]);

  const allDates = useMemo(() => [...new Set(snapshot.routes.map(route => route.date).filter(isCalendarDate))].sort(), [snapshot.routes]);
  const hasExactRouteDuration = snapshot.routes.some(route => Boolean(route.durationMs));
  const selectedAggregate = activeStore === ALL_STORES ? null : stores.find(store => store.name === activeStore) ?? null;
  const viewCounts: Counts = selectedAggregate ? {
    discovered: selectedAggregate.bagCount, accepted: selectedAggregate.accepted, rejected: selectedAggregate.rejected,
    deferred: 0, archived: selectedAggregate.bagCount, processed: selectedAggregate.processed, processingFailed: 0,
  } : snapshot.counts;
  const viewBytes = selectedAggregate?.sizeBytes ?? snapshot.totalBytes;
  const viewDuration = selectedAggregate?.durationMs ?? snapshot.totalDurationMs;
  const activeDays = daily.length;
  const pending = Math.max(0, viewCounts.discovered - viewCounts.accepted - viewCounts.rejected - viewCounts.deferred);
  const processedRate = percent(viewCounts.processed, viewCounts.discovered);
  const decisionRate = percent(viewCounts.accepted + viewCounts.rejected, viewCounts.discovered);
  const acceptedRate = percent(viewCounts.accepted, viewCounts.accepted + viewCounts.rejected);
  const avgDailyDuration = activeDays ? viewDuration / activeDays : 0;
  const avgDailyBags = activeDays ? viewCounts.discovered / activeDays : 0;
  const avgBagDuration = viewCounts.discovered ? viewDuration / viewCounts.discovered : 0;
  const storagePerHour = viewDuration ? viewBytes / (viewDuration / 3_600_000) : 0;
  const isLive = snapshot.status === "ready" && !error;
  const scopeLabel = activeStore === ALL_STORES ? "全部门店" : activeStore;
  const dateSpan = daily.length ? `${shortDate(daily[0].date)}—${shortDate(daily[daily.length - 1].date)}` : "等待日期数据";

  const defaultLayers: Layer[] = [
    { name: "raw", fileCount: 0, totalBytes: 0 },
    { name: "processed", fileCount: 0, totalBytes: 0 },
    { name: "reports", fileCount: 0, totalBytes: 0 },
  ];

  return (
    <main>
      <div className="ambient ambient-one" /><div className="ambient ambient-two" />
      <header className="site-header">
        <a className="brand" href="#overview" aria-label="返回数据总览">
          <span className="brand-mark" aria-hidden="true">L</span>
          <span><strong>Litchi Data Report</strong><small>实时数据报告</small></span>
        </a>
        <nav className="header-nav" aria-label="页面导航">
          <a href="#trends">趋势</a><a href="#stores">店铺</a><a href="#pipeline">流程</a>
        </nav>
        <div className="live-cluster" role="status" aria-live="polite">
          <span className={`live-pill ${isLive ? "is-live" : "is-stale"}`}><i aria-hidden="true" />
            {isLive ? "数据在线" : snapshot.status === "waiting" ? "等待同步" : "数据延迟"}
          </span>
          <button className="refresh-button" onClick={() => void refresh()} disabled={loading}>{loading ? "刷新中" : "立即刷新"}</button>
        </div>
      </header>

      <section className="hero" id="overview">
        <div>
          <p className="eyebrow">PUBLIC OPERATIONS DASHBOARD</p>
          <h1>从记录规模，<br /><span>看到每天的真实进度。</span></h1>
          <p className="hero-copy">覆盖 Bag 数量、记录时长、数据容量、质量结果和处理进度，并按日期与店铺展开分布。页面每 60 秒获取一次云端最新快照。</p>
        </div>
        <div className="freshness-card">
          <div className="scope-row"><div><span>当前统计范围</span><strong>{scopeLabel}</strong></div>
            <label>筛选门店<select value={activeStore} onChange={event => setSelectedStore(event.target.value)}>
              <option value={ALL_STORES}>{ALL_STORES}</option>{stores.map(store => <option value={store.name} key={store.name}>{store.name}</option>)}
            </select></label>
          </div>
          <div className="freshness-meta"><span>云端最后接收</span><strong>{formatDate(snapshot.receivedAt)}</strong><p>数据生成于 {formatDate(snapshot.generatedAt)}</p></div>
          <div className="freshness-line"><i style={{ width: isLive ? "100%" : snapshot.status === "ready" ? "38%" : "4%" }} /></div>
          <small>{error || `${activeDays} 个活跃采集日 · ${dateSpan}`}</small>
        </div>
      </section>

      <section className="metrics-grid" aria-label="核心指标">
        <Metric tone="cyan" label="全部 Bag" value={formatNumber(viewCounts.discovered)} detail={`${formatBytes(viewBytes)} 数据容量`} />
        <Metric tone="mint" label="总记录时长" value={formatDuration(viewDuration)} detail={`${activeDays} 个活跃采集日`} />
        <Metric tone="amber" label="日均记录时长" value={formatDuration(avgDailyDuration)} detail={`${formatNumber(avgDailyBags)} Bag / 活跃日`} />
        <Metric tone="mint" label="有效 Bag" value={formatNumber(viewCounts.accepted)} detail={`${acceptedRate.toFixed(1)}% 已判定通过率`} />
        <Metric tone="cyan" label="平均 Bag 时长" value={formatDuration(avgBagDuration)} detail={`${decisionRate.toFixed(1)}% 已完成质量判定`} />
        <Metric tone="amber" label="日均 Bag" value={formatNumber(avgDailyBags)} detail={`统计区间 ${dateSpan}`} />
        <Metric tone="rose" label="坏 Bag" value={formatNumber(viewCounts.rejected)} detail={`${formatNumber(pending)} 个尚未判定`} />
        <Metric tone="cyan" label="记录数据密度" value={`${formatBytes(storagePerHour)}/h`} detail="平均每小时产生的数据量" />
      </section>

      <section className="charts-grid" id="trends">
        <article className="panel chart-panel chart-span-2">
          <ChartHeading kicker="DAILY VOLUME" title="每日 Bag 数与质量构成" subtitle={`${scopeLabel} · 柱高为 Bag 数，颜色区分有效、坏与待判定`} />
          <ChartLegend />
          <DailyStackedChart rows={daily} />
        </article>
        <article className="panel chart-panel">
          <ChartHeading kicker="DAILY DURATION" title="每日记录时长" subtitle={`${scopeLabel} · ${hasExactRouteDuration ? "使用路线汇总时长" : "按容量占比分配总时长（估算）"}`} />
          <DailyDurationChart rows={daily} />
        </article>
      </section>

      <section className="charts-grid" id="stores">
        <article className="panel chart-panel">
          <ChartHeading kicker="STORE RANKING" title="各店铺记录时长" subtitle={`${stores.length} 个门店 · ${hasExactRouteDuration ? "路线汇总时长" : "按容量占比估算"}`} />
          <StoreDurationChart stores={stores} selectedStore={activeStore} />
        </article>
        <article className="panel chart-panel chart-span-2">
          <ChartHeading kicker="QUALITY MIX" title="各店铺质量构成" subtitle="有效、坏与尚未判定 Bag 占比；右侧为已判定通过率" />
          <StoreQualityChart stores={stores} selectedStore={activeStore} />
        </article>
      </section>

      <section className="panel heatmap-panel">
        <ChartHeading kicker="RECORDING DISTRIBUTION" title="店铺 × 日期记录分布" subtitle="颜色越亮表示当日 Bag 越多；悬停或点按可查看精确数量" />
        <RecordingHeatmap stores={stores} dates={allDates} routes={snapshot.routes} />
      </section>

      <section className="content-grid" id="pipeline">
        <article className="panel progress-panel">
          <div className="panel-heading"><div><p className="section-kicker">PIPELINE</p><h2>全流程完成度</h2></div><strong>{processedRate.toFixed(1)}%</strong></div>
          <div className="big-progress" aria-label={`处理进度 ${processedRate.toFixed(1)}%`}><i style={{ width: `${processedRate}%` }} /></div>
          <div className="pipeline-stages">
            <Stage index="01" label="现场采集" detail={`${formatNumber(viewCounts.discovered)} Bag`} state="complete" />
            <Stage index="02" label="质量筛选" detail={`${formatNumber(viewCounts.accepted + viewCounts.rejected)} 已判定`} state="complete" />
            <Stage index="03" label="服务器归档" detail={`${formatNumber(viewCounts.archived)} 已归档`} state="active" />
            <Stage index="04" label="提取与对齐" detail={`${formatNumber(viewCounts.processed)} 已处理`} />
          </div>
        </article>
        <article className="panel capacity-panel">
          <div className="panel-heading"><div><p className="section-kicker">STORAGE</p><h2>文件树统计</h2></div><span className="duration-chip">{formatDuration(snapshot.totalDurationMs)}</span></div>
          <div className="layer-list">{(snapshot.layers.length ? snapshot.layers : defaultLayers).map(layer => (
            <div className="layer-row" key={layer.name}><span className={`layer-dot layer-${layer.name}`} />
              <div><strong>{layer.name}</strong><small>{formatNumber(layer.fileCount)} 个文件</small></div><b>{formatBytes(layer.totalBytes)}</b>
            </div>
          ))}</div>
        </article>
      </section>

      <section className="panel stores-panel">
        <div className="panel-heading stores-heading"><div><p className="section-kicker">STORE DETAIL</p><h2>门店记录明细</h2></div><span>{stores.length} 个门店</span></div>
        {stores.length ? <div className="table-wrap"><table><thead><tr><th>门店</th><th>摊位</th><th>Bag 总数</th><th>记录时长</th><th>日均时长</th><th>有效 / 坏</th><th>处理进度</th><th>容量</th></tr></thead><tbody>
          {stores.map(store => { const rate = percent(store.processed, store.bagCount); return <tr key={store.name}>
            <td><strong>{store.name}</strong><small>{store.dates.size} 个采集日期</small></td><td>{store.stations.size || "未分类"}</td><td>{formatNumber(store.bagCount)}</td>
            <td>{formatDuration(store.durationMs)}</td><td>{formatDuration(store.dates.size ? store.durationMs / store.dates.size : 0)}</td>
            <td><span className="good-count">{formatNumber(store.accepted)}</span><span className="divider">/</span><span className="bad-count">{formatNumber(store.rejected)}</span></td>
            <td><div className="table-progress"><i style={{ width: `${rate}%` }} /></div><small>{rate.toFixed(0)}%</small></td><td>{formatBytes(store.sizeBytes)}</td>
          </tr>; })}
        </tbody></table></div> : <div className="empty-state"><span>•••</span><strong>网站已经就绪，等待本地首次同步</strong><p>同步完成后，这里会自动出现门店、摊位和处理进度。</p></div>}
      </section>

      <section className="method-note" aria-label="数据口径说明">
        <strong>统计口径</strong><span>日均值按有记录的活跃采集日计算；已判定通过率 = 有效 Bag ÷（有效 + 坏 Bag）。{hasExactRouteDuration ? "店铺与日期时长来自路线汇总。" : "当前店铺与日期时长按数据容量占总容量的比例估算，总记录时长为扫描结果。"}</span>
      </section>

      <footer><span>Litchi Data Report</span><span>数据源：{snapshot.sourceKind || "等待首次同步"}</span><span>公开页面不包含原始 Bag 与服务器路径</span></footer>
    </main>
  );
}

function Metric({ tone, label, value, detail }: { tone: string; label: string; value: string; detail: string }) {
  return <article className={`metric-card metric-${tone}`}><span>{label}</span><strong>{value}</strong><small>{detail}</small></article>;
}
function Stage({ index, label, detail, state = "" }: { index: string; label: string; detail: string; state?: string }) {
  return <div><span className={`stage-icon ${state}`}>{index}</span><strong>{label}</strong><small>{detail}</small></div>;
}
function ChartHeading({ kicker, title, subtitle }: { kicker: string; title: string; subtitle: string }) {
  return <div className="chart-heading"><p className="section-kicker">{kicker}</p><h2>{title}</h2><span>{subtitle}</span></div>;
}
function ChartLegend() {
  return <div className="chart-legend" aria-label="图例"><span><i className="legend-accepted" />有效</span><span><i className="legend-rejected" />坏</span><span><i className="legend-pending" />待判定</span></div>;
}
function DailyStackedChart({ rows }: { rows: DailyAggregate[] }) {
  if (!rows.length) return <ChartEmpty />;
  const max = Math.max(...rows.map(row => row.bagCount), 1);
  return <div className="chart-scroll"><div className="daily-stack-chart" style={{ minWidth: `${Math.max(660, rows.length * 54)}px` }} role="img" aria-label="每日 Bag 数与质量构成柱状图">
    {rows.map(row => <div className="daily-column" key={row.date} title={`${row.date}：${formatNumber(row.bagCount)} Bag；有效 ${formatNumber(row.accepted)}；坏 ${formatNumber(row.rejected)}；待判定 ${formatNumber(row.pending)}`}>
      <span className="bar-value">{formatNumber(row.bagCount)}</span>
      <div className="bar-well"><div className="stacked-bar" style={{ height: `${Math.max(3, row.bagCount / max * 100)}%` }}>
        {row.accepted > 0 && <i className="segment-accepted" style={{ flexGrow: row.accepted }} />}
        {row.rejected > 0 && <i className="segment-rejected" style={{ flexGrow: row.rejected }} />}
        {row.pending > 0 && <i className="segment-pending" style={{ flexGrow: row.pending }} />}
      </div></div><strong>{shortDate(row.date)}</strong>
    </div>)}
  </div></div>;
}
function DailyDurationChart({ rows }: { rows: DailyAggregate[] }) {
  if (!rows.length) return <ChartEmpty />;
  const max = Math.max(...rows.map(row => row.durationMs), 1);
  return <div className="chart-scroll"><div className="duration-chart" style={{ minWidth: `${Math.max(460, rows.length * 38)}px` }} role="img" aria-label="每日记录时长柱状图">
    {rows.map(row => <div className="duration-column" key={row.date} title={`${row.date}：${formatDuration(row.durationMs)}`}>
      <span>{formatDuration(row.durationMs, true)}</span><div className="duration-well"><i style={{ height: `${Math.max(2, row.durationMs / max * 100)}%` }} /></div><strong>{shortDate(row.date)}</strong>
    </div>)}
  </div></div>;
}
function StoreDurationChart({ stores, selectedStore }: { stores: StoreAggregate[]; selectedStore: string }) {
  if (!stores.length) return <ChartEmpty />;
  const max = Math.max(...stores.map(store => store.durationMs), 1);
  return <div className="ranking-list" role="img" aria-label="各店铺记录时长横向排名图">{stores.map((store, index) =>
    <div className={`ranking-row ${selectedStore === store.name ? "is-selected" : ""}`} key={store.name} title={`${store.name}：${formatDuration(store.durationMs)}`}>
      <span className="rank-number">{String(index + 1).padStart(2, "0")}</span><div><strong>{store.name}</strong><div className="ranking-track"><i style={{ width: `${store.durationMs / max * 100}%` }} /></div></div><b>{formatDuration(store.durationMs)}</b>
    </div>)}
  </div>;
}
function StoreQualityChart({ stores, selectedStore }: { stores: StoreAggregate[]; selectedStore: string }) {
  if (!stores.length) return <ChartEmpty />;
  return <div className="quality-list">{stores.map(store => {
    const decided = store.accepted + store.rejected;
    const passRate = percent(store.accepted, decided);
    return <div className={`quality-row ${selectedStore === store.name ? "is-selected" : ""}`} key={store.name}>
      <div className="quality-label"><strong>{store.name}</strong><span>{formatNumber(store.bagCount)} Bag</span></div>
      <div className="quality-track" title={`有效 ${formatNumber(store.accepted)}；坏 ${formatNumber(store.rejected)}；待判定 ${formatNumber(store.pending)}`}>
        <i className="segment-accepted" style={{ width: `${percent(store.accepted, store.bagCount)}%` }} />
        <i className="segment-rejected" style={{ width: `${percent(store.rejected, store.bagCount)}%` }} />
        <i className="segment-pending" style={{ width: `${percent(store.pending, store.bagCount)}%` }} />
      </div><b>{passRate.toFixed(1)}%</b>
    </div>;
  })}</div>;
}
function RecordingHeatmap({ stores, dates, routes }: { stores: StoreAggregate[]; dates: string[]; routes: RouteSummary[] }) {
  if (!stores.length || !dates.length) return <ChartEmpty />;
  const values = new Map<string, number>();
  for (const route of routes) values.set(`${route.store}\u0000${route.date}`, (values.get(`${route.store}\u0000${route.date}`) ?? 0) + route.bagCount);
  const max = Math.max(...values.values(), 1);
  const columns = `repeat(${dates.length}, minmax(34px, 1fr))`;
  return <div className="heatmap-scroll"><div className="heatmap" style={{ minWidth: `${Math.max(760, 190 + dates.length * 36)}px` }} role="img" aria-label="店铺与日期 Bag 数热力图">
    <div className="heatmap-header"><span /><div style={{ gridTemplateColumns: columns }}>{dates.map(date => <b key={date}>{shortDate(date)}</b>)}</div></div>
    {stores.map(store => <div className="heatmap-row" key={store.name}><strong>{store.name}</strong><div style={{ gridTemplateColumns: columns }}>{dates.map(date => {
      const value = values.get(`${store.name}\u0000${date}`) ?? 0;
      const alpha = value ? 0.14 + value / max * 0.76 : 0.035;
      return <span key={date} style={{ backgroundColor: `rgba(82,216,245,${alpha})` }} title={`${store.name} · ${date}：${formatNumber(value)} Bag`} aria-label={`${store.name} ${date} ${formatNumber(value)} Bag`} />;
    })}</div></div>)}
  </div></div>;
}
function ChartEmpty() {
  return <div className="chart-empty"><span>•••</span><p>等待可视化数据</p></div>;
}
