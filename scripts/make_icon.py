"""產生 macOS App icon：SVG（膠框＋字幕條語彙）→ .iconset → .icns。

用法：.venv/bin/python scripts/make_icon.py
產出：packaging/VideoTranslate.icns（供 PyInstaller BUNDLE(icon=…)）

設計：Big Sur 式圓角方塊、Azure 品牌漸層底、白色膠框圖形＋
底部兩條字幕條——「影片進、字幕出」一眼可讀。
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path

# 1024 viewBox；圓角方塊留 10% 邊距（macOS 慣例）
_SVG = """<svg xmlns="http://www.w3.org/2000/svg" width="{px}" height="{px}" viewBox="0 0 1024 1024">
  <defs>
    <linearGradient id="bg" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0" stop-color="#87CEEB"/>
      <stop offset="1" stop-color="#0C7095"/>
    </linearGradient>
  </defs>
  <rect x="100" y="100" width="824" height="824" rx="185" fill="url(#bg)"/>
  <!-- 膠框：圓角外框＋左右齒孔線＋橫向分隔 -->
  <g fill="none" stroke="#FFFFFF" stroke-width="44" stroke-linecap="round">
    <rect x="268" y="248" width="488" height="360" rx="48"/>
    <line x1="388" y1="268" x2="388" y2="588"/>
    <line x1="636" y1="268" x2="636" y2="588"/>
    <line x1="288" y1="428" x2="736" y2="428"/>
  </g>
  <!-- 字幕條：一長一短，圓頭 -->
  <g fill="#FFFFFF">
    <rect x="268" y="672" width="488" height="52" rx="26"/>
    <rect x="356" y="764" width="312" height="52" rx="26"/>
  </g>
</svg>"""

# .iconset 需要的尺寸（點數, 倍率）
_SIZES = [(16, 1), (16, 2), (32, 1), (32, 2), (128, 1), (128, 2), (256, 1), (256, 2), (512, 1), (512, 2)]


def _render_png(px: int, dest: Path) -> None:
    from PySide6.QtCore import QByteArray
    from PySide6.QtGui import QPixmap

    pm = QPixmap()
    ok = pm.loadFromData(QByteArray(_SVG.format(px=px).encode("utf-8")), "SVG")
    assert ok and not pm.isNull(), f"SVG render 失敗（{px}px）"
    pm.save(str(dest), "PNG")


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
