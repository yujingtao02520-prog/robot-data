#!/usr/bin/env bash
set -euo pipefail

LOADER_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PYTHON_BIN="${PYTHON_BIN:-python3}"

cd "$LOADER_DIR"
exec "$PYTHON_BIN" gui.py "$@"
