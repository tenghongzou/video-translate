#!/usr/bin/env bash
# macOS 打包：產出 dist/VideoTranslate.app（onedir + windowed）
set -euo pipefail

cd "$(dirname "$0")/.."

# 抓釘選版本的隨包 ffmpeg（已存在會跳過）
.venv/bin/python scripts/fetch_ffmpeg.py --platform macos

.venv/bin/pyinstaller packaging/VideoTranslate.spec \
    --noconfirm \
    --distpath dist \
    --workpath build

APP_PATH="$(pwd)/dist/VideoTranslate.app"
echo ""
echo "Build finished:"
echo "  App:  ${APP_PATH}"
echo "  Size: $(du -sh "${APP_PATH}" | cut -f1)"
