#!/usr/bin/env bash
# macOS 打包：產出 dist/VideoTranslate.app（onedir + windowed）
set -euo pipefail

cd "$(dirname "$0")/.."

.venv/bin/pyinstaller packaging/VideoTranslate.spec \
    --noconfirm \
    --distpath dist \
    --workpath build

APP_PATH="$(pwd)/dist/VideoTranslate.app"
echo ""
echo "Build finished:"
echo "  App:  ${APP_PATH}"
echo "  Size: $(du -sh "${APP_PATH}" | cut -f1)"
