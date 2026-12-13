#!/usr/bin/env bash
# 建立隔離的 Python 環境（不碰系統 Python）
set -euo pipefail
cd "$(dirname "$0")"
command -v uv >/dev/null || { echo "需要 uv：brew install uv"; exit 1; }
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python lxml requests pillow pyobjc-core pyobjc-framework-Cocoa pyobjc-framework-WebKit \
  "babeldoc==0.7.1"   # PDF 引擎（AGPL-3.0）。內部 API，版本固定，升級前要重跑 tests/test_pdf.py
echo "✅ 環境就緒。接著執行 ./build-app.sh 建立 app。"
