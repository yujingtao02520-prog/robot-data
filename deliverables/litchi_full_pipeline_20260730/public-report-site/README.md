# Litchi Data Report

面向公网的实时数据报告站点，展示现场 Bag 的采集、质量筛选、服务器归档、提取与对齐进度。

## 数据边界

公开接口只保存聚合统计，不接收原始 Bag、服务器绝对路径、文件名或人员信息。`POST /api/report` 使用 `REPORT_INGEST_TOKEN` 保护，公开页面只读取最新快照。

## 本地开发

```bash
npm install
npm run dev
npm run build
node --test tests/rendered-html.test.mjs
```

## 数据存储

- D1 逻辑绑定：`DB`
- 数据表：`report_snapshots`
- 页面刷新：每 60 秒
- 数据过期提示：超过 3 分钟未同步

本地数据同步由项目根目录的 `program/public_report_sync.py` 完成。
