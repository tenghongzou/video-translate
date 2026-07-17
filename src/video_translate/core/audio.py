"""ffmpeg 偵測（僅燒錄字幕功能需要）。

核心字幕流程的音訊解碼走 faster-whisper 內建的 PyAV，
不需要外部 ffmpeg；此模組只服務 burn.py 的燒錄功能。

打包產物隨附 ffmpeg（scripts/fetch_ffmpeg.py 下載、spec 的 binaries 收入），
凍結時優先用隨包版；從原始碼執行仍走 PATH 偵測。
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

_INSTALL_HINT = """燒錄字幕需要 ffmpeg，請先安裝：
  macOS:   brew install ffmpeg
  Windows: winget install ffmpeg
  Linux:   sudo apt install ffmpeg"""


class FfmpegNotFoundError(RuntimeError):
    """系統 PATH 找不到 ffmpeg（或缺少所需能力）。"""

    def __init__(self, message: str | None = None) -> None:
        super().__init__(message or _INSTALL_HINT)


def _bundled_ffmpeg() -> str | None:
    """PyInstaller 產物內隨包的 ffmpeg；非凍結或不存在回傳 None。

    定位一律用 sys._MEIPASS：onedir 指向 _internal，macOS .app（PyInstaller 6+）
    指向 Contents/Frameworks——後者與 Path(sys.executable).parent 不同，
    用 executable 的目錄在 macOS 上拿不到。
    """
    if not getattr(sys, "frozen", False):
        return None
    base = getattr(sys, "_MEIPASS", None)
    if base is None:
        return None
    candidate = Path(base) / ("ffmpeg.exe" if sys.platform == "win32" else "ffmpeg")
    return str(candidate) if candidate.exists() else None


def find_ffmpeg() -> str | None:
    """回傳 ffmpeg 執行檔路徑（隨包版優先，退 PATH），找不到回傳 None。"""
    return _bundled_ffmpeg() or shutil.which("ffmpeg")
