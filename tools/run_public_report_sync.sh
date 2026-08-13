#!/usr/bin/env bash
# 常驻推送公网报告快照（含本地解析回流台账）到 litchi-data-report.pages.dev。
# token 存于 reports/public_report_sync.env（600 权限，reports/ 已被 gitignore）。
# 用法: tools/run_public_report_sync.sh [间隔秒数，默认 10800（3 小时）]
set -euo pipefail
cd "$(dirname "$0")/.."
set -a
# shellcheck source=/dev/null
. reports/public_report_sync.env
set +a
# pages.dev 已在 Clash Verge 全局规则里配置直连，这里再兜底绕开本地代理
export no_proxy="${no_proxy:-},.pages.dev,litchi-data-report.pages.dev"
export NO_PROXY="${NO_PROXY:-},.pages.dev,litchi-data-report.pages.dev"
exec python3 -m program.public_report_sync --interval "${1:-10800}"
