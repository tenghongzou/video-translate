"""產生 Windows App icon：SVG（膠框＋字幕條語彙）→ 多尺寸 .ico。

用法：.venv\\Scripts\\python.exe scripts\\make_icon_win.py
產出：packaging/VideoTranslate.ico（供 PyInstaller EXE(icon=…)）

圖形與 macOS 版共用 video_translate.app.icons.app_icon_pixmap()：
白色膠框圖形＋底部兩條字幕條。macOS 用 iconutil 產 .icns，Windows 無
iconutil，這裡把各尺寸 PNG（PySide6 render）手動打包成 Vista+ 的 PNG-ICO。
"""

from __future__ import annotations

import struct
import sys
from pathlib import Path


# Windows .ico 慣用尺寸
_SIZES = [16, 24, 32, 48, 64, 128, 256]


def _render_png_bytes(px: int) -> bytes:
    from PySide6.QtCore import QBuffer, QIODevice

    from video_translate.app import icons

    pm = icons.app_icon_pixmap(px)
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
