"""產生 macOS App icon：SVG（膠框＋字幕條語彙）→ .iconset → .icns。

用法：.venv/bin/python scripts/make_icon.py
產出：packaging/VideoTranslate.icns（供 PyInstaller BUNDLE(icon=…)）

圖形本身定義在 video_translate.app.icons.app_icon_pixmap()——runtime 的
Dock 進度要把進度條畫在同一張圖上（見 app/dock.py），兩份 SVG 會走鐘。
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path


# .iconset 需要的尺寸（點數, 倍率）
_SIZES = [(16, 1), (16, 2), (32, 1), (32, 2), (128, 1), (128, 2), (256, 1), (256, 2), (512, 1), (512, 2)]


def _render_png(px: int, dest: Path) -> None:
    from video_translate.app import icons

    icons.app_icon_pixmap(px).save(str(dest), "PNG")


def main() -> int:
    from PySide6.QtGui import QGuiApplication

    app = QGuiApplication.instance() or QGuiApplication([])  # noqa: F841 - QPixmap 需要

    project_root = Path(__file__).resolve().parent.parent
    out_icns = project_root / "packaging" / "VideoTranslate.icns"

    with tempfile.TemporaryDirectory() as tmp:
        iconset = Path(tmp) / "VideoTranslate.iconset"
        iconset.mkdir()
        for points, scale in _SIZES:
            suffix = f"@{scale}x" if scale > 1 else ""
            _render_png(points * scale, iconset / f"icon_{points}x{points}{suffix}.png")
        subprocess.run(
            ["iconutil", "-c", "icns", str(iconset), "-o", str(out_icns)], check=True
        )
    print(f"OK {out_icns}（{out_icns.stat().st_size // 1024} KB）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
