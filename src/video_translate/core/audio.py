"""ffmpeg 抽取音訊。"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

_INSTALL_HINT = """找不到 ffmpeg，請先安裝：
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


def extract_audio(video: Path, out_wav: Path) -> Path:
    """抽取影片音軌為 16kHz mono PCM wav（覆寫既有輸出）。"""
    ffmpeg = find_ffmpeg()
    if ffmpeg is None:
        raise FfmpegNotFoundError()
    subprocess.run(
        [
            ffmpeg,
            "-y",
            "-i",
            str(video),
            "-vn",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-f",
            "wav",
            str(out_wav),
        ],
        check=True,
        capture_output=True,
    )
    return out_wav
