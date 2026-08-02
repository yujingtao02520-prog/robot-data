import { env } from "cloudflare:workers";

type RuntimeEnv = { DB: D1Database; REPORT_INGEST_TOKEN?: string };
type UnknownRecord = Record<string, unknown>;

const runtimeEnv = env as unknown as RuntimeEnv;
const MAX_BODY_BYTES = 1_000_000;
const SCHEMA_SQL = `CREATE TABLE IF NOT EXISTS report_snapshots (
  id TEXT PRIMARY KEY,
  generated_at TEXT NOT NULL,
  received_at TEXT NOT NULL,
  payload TEXT NOT NULL
)`;

async function ensureSchema() {
  await runtimeEnv.DB.prepare(SCHEMA_SQL).run();
}
function object(value: unknown): UnknownRecord {
  return value && typeof value === "object" && !Array.isArray(value) ? value as UnknownRecord : {};
}
function number(value: unknown) {
  const parsed = Number(value);
  return Number.isFinite(parsed) && parsed >= 0 ? parsed : 0;
}
function text(value: unknown, fallback = "", maxLength = 120) {
  const result = typeof value === "string" ? value.trim() : "";
  return (result || fallback).slice(0, maxLength);
}
function isoDate(value: unknown) {
  const candidate = text(value, "", 64);
  const date = new Date(candidate);
  return Number.isNaN(date.getTime()) ? new Date().toISOString() : date.toISOString();
}
function sanitizePayload(input: unknown) {
  const root = object(input);
  const counts = object(root.counts);
  const layers = Array.isArray(root.layers) ? root.layers.slice(0, 12) : [];
  const routes = Array.isArray(root.routes) ? root.routes.slice(0, 500) : [];
  return {
    status: "ready" as const,
    generatedAt: isoDate(root.generatedAt),
    sourceKind: text(root.sourceKind, "workflow", 80),
    counts: {
      discovered: number(counts.discovered), accepted: number(counts.accepted),
      rejected: number(counts.rejected), deferred: number(counts.deferred),
      archived: number(counts.archived), processed: number(counts.processed),
      processingFailed: number(counts.processingFailed),
    },
    totalBytes: number(root.totalBytes),
    totalDurationMs: number(root.totalDurationMs),
    layers: layers.map(value => {
      const layer = object(value);
      return { name: text(layer.name, "unknown", 40), fileCount: number(layer.fileCount), totalBytes: number(layer.totalBytes) };
    }),
    routes: routes.map(value => {
      const route = object(value);
      return {
        store: text(route.store, "未分类", 120), station: text(route.station, "未分类", 120),
        date: text(route.date, "未知日期", 32), bagCount: number(route.bagCount),
        accepted: number(route.accepted), rejected: number(route.rejected), pending: number(route.pending),
        processed: number(route.processed), sizeBytes: number(route.sizeBytes), durationMs: number(route.durationMs),
      };
    }),
  };
}
function json(data: unknown, status = 200) {
  return Response.json(data, { status, headers: { "Cache-Control": "no-store, max-age=0", "X-Content-Type-Options": "nosniff" } });
}

export async function GET() {
  await ensureSchema();
  const row = await runtimeEnv.DB.prepare("SELECT generated_at, received_at, payload FROM report_snapshots WHERE id = ?")
    .bind("latest").first<{ generated_at: string; received_at: string; payload: string }>();
  if (!row) {
    return json({
      status: "waiting", generatedAt: null, receivedAt: null, sourceKind: "等待首次同步",
      counts: { discovered: 0, accepted: 0, rejected: 0, deferred: 0, archived: 0, processed: 0, processingFailed: 0 },
      totalBytes: 0, totalDurationMs: 0, layers: [], routes: [],
    });
  }
  try {
    return json({ ...JSON.parse(row.payload), generatedAt: row.generated_at, receivedAt: row.received_at });
  } catch {
    return json({ error: "云端报告数据损坏，请重新同步" }, 500);
  }
}

export async function POST(request: Request) {
  const expectedToken = runtimeEnv.REPORT_INGEST_TOKEN;
  const authorization = request.headers.get("authorization");
  if (!expectedToken || authorization !== `Bearer ${expectedToken}`) return json({ error: "未授权" }, 401);
  const contentLength = Number(request.headers.get("content-length") || 0);
  if (contentLength > MAX_BODY_BYTES) return json({ error: "报告数据过大" }, 413);
  let raw: string;
  try { raw = await request.text(); } catch { return json({ error: "无法读取请求" }, 400); }
  if (new TextEncoder().encode(raw).byteLength > MAX_BODY_BYTES) return json({ error: "报告数据过大" }, 413);
  let input: unknown;
  try { input = JSON.parse(raw); } catch { return json({ error: "JSON 格式错误" }, 400); }
  const payload = sanitizePayload(input);
  const receivedAt = new Date().toISOString();
  await ensureSchema();
  await runtimeEnv.DB.prepare(`INSERT INTO report_snapshots (id, generated_at, received_at, payload)
    VALUES (?, ?, ?, ?)
    ON CONFLICT(id) DO UPDATE SET generated_at = excluded.generated_at, received_at = excluded.received_at, payload = excluded.payload`)
    .bind("latest", payload.generatedAt, receivedAt, JSON.stringify(payload)).run();
  return json({ ok: true, generatedAt: payload.generatedAt, receivedAt });
}
