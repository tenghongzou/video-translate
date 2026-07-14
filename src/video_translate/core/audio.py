"""ffmpeg 偵測（僅燒錄字幕功能需要）。

核心字幕流程的音訊解碼走 faster-whisper 內建的 PyAV，
不需要外部 ffmpeg；此模組只服務 burn.py 的燒錄功能。
"""

from __future__ import annotations

import shutil

_INSTALL_HINT = """燒錄字幕需要 ffmpeg，請先安裝：
  macOS:   brew install ffmpeg
  Windows: winget install ffmpeg
  Linux:   sudo apt install ffmpeg"""


class FfmpegNotFoundError(RuntimeError):
    """系統 PATH 找不到 ffmpeg（或缺少所需能力）。"""

    def __init__(self, message: str | None = None) -> None:
        super().__init__(message or _INSTALL_HINT)


def find_ffmpeg() -> str | None:
    """回傳 ffmpeg 執行檔路徑，找不到回傳 None。"""
    return shutil.which("ffmpeg")
