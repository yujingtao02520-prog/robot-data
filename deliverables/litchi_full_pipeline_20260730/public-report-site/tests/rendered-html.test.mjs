import assert from "node:assert/strict";
import { access, readFile } from "node:fs/promises";
import test from "node:test";

const previewRoot = new URL("../app/_sites-preview/", import.meta.url);

test("builds the public report dashboard", async () => {
  const [page, layout, worker] = await Promise.all([
    readFile(new URL("../app/page.tsx", import.meta.url), "utf8"),
    readFile(new URL("../app/layout.tsx", import.meta.url), "utf8"),
    readFile(new URL("../dist/server/index.js", import.meta.url), "utf8"),
  ]);
  assert.match(page, /Litchi Data Report/);
  assert.match(page, /从记录规模/);
  assert.match(page, /全流程完成度/);
  assert.match(page, /总记录时长/);
  assert.match(page, /日均记录时长/);
  assert.match(page, /每日 Bag 数与质量构成/);
  assert.match(page, /店铺 × 日期记录分布/);
  assert.match(page, /role="status"/);
  assert.match(layout, /实时数据报告/);
  assert.match(worker, /api\/report/);
  assert.doesNotMatch(page + layout, /codex-preview|react-loading-skeleton/);
});

test("removes the temporary preview surface", async () => {
  await assert.rejects(access(previewRoot));
});
