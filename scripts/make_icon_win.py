"""產生 Windows App icon：SVG（膠框＋字幕條語彙）→ 多尺寸 .ico。

用法：.venv\\Scripts\\python.exe scripts\\make_icon_win.py
產出：packaging/VideoTranslate.ico（供 PyInstaller EXE(icon=…)）

設計與 macOS 版（scripts/make_icon.py）同一套 SVG：Azure 品牌漸層底、
白色膠框圖形＋底部兩條字幕條。macOS 用 iconutil 產 .icns，Windows 無
iconutil，這裡把各尺寸 PNG（PySide6 render）手動打包成 Vista+ 的 PNG-ICO。
"""

from __future__ import annotations

import struct
import sys
from pathlib import Path

# 與 make_icon.py 相同的 SVG（1024 viewBox；圓角方塊留 10% 邊距）
_SVG = """<svg xmlns="http://www.w3.org/2000/svg" width="{px}" height="{px}" viewBox="0 0 1024 1024">
  <defs>
    <linearGradient id="bg" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0" stop-color="#87CEEB"/>
      <stop offset="1" stop-color="#0C7095"/>
    </linearGradient>
  </defs>
  <rect x="100" y="100" width="824" height="824" rx="185" fill="url(#bg)"/>
  <g fill="none" stroke="#FFFFFF" stroke-width="44" stroke-linecap="round">
    <rect x="268" y="248" width="488" height="360" rx="48"/>
    <line x1="388" y1="268" x2="388" y2="588"/>
    <line x1="636" y1="268" x2="636" y2="588"/>
    <line x1="288" y1="428" x2="736" y2="428"/>
  </g>
  <g fill="#FFFFFF">
    <rect x="268" y="672" width="488" height="52" rx="26"/>
    <rect x="356" y="764" width="312" height="52" rx="26"/>
  </g>
</svg>"""

# Windows .ico 慣用尺寸
_SIZES = [16, 24, 32, 48, 64, 128, 256]


def _render_png_bytes(px: int) -> bytes:
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice
    from PySide6.QtGui import QPixmap

    pm = QPixmap()
    ok = pm.loadFromData(QByteArray(_SVG.format(px=px).encode("utf-8")), "SVG")
    assert ok and not pm.isNull(), f"SVG render 失敗（{px}px）"
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    pm.save(buf, "PNG")
    return bytes(buf.data())


def _build_ico(images: list[tuple[int, bytes]]) -> bytes:
    """把 (size, png_bytes) 打包成 ICO（每個 entry 存 PNG，Vista+ 支援）。"""
    count = len(images)
    header = struct.pack("<HHH", 0, 1, count)  # reserved, type=1(icon), count
    entries = b""
    offset = 6 + count * 16
    payload = b""
    for size, data in images:
        w = 0 if size >= 256 else size  # 256 以 0 表示（ICO 規範）
        h = w
        entries += struct.pack(
            "<BBBBHHII",
            w, h, 0, 0,          # width, height, colors, reserved
            1, 32,               # planes, bit depth
            len(data), offset,   # size, offset
        )
        payload += data
        offset += len(data)
    return header + entries + payload


def main() -> int:
    from PySide6.QtGui import QGuiApplication

    app = QGuiApplication.instance() or QGuiApplication([])  # noqa: F841 - QPixmap 需要

    project_root = Path(__file__).resolve().parent.parent
    out_ico = project_root / "packaging" / "VideoTranslate.ico"

    images = [(px, _render_png_bytes(px)) for px in _SIZES]
    out_ico.write_bytes(_build_ico(images))
    print(f"OK {out_ico}（{out_ico.stat().st_size // 1024} KB，{len(images)} 尺寸）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
