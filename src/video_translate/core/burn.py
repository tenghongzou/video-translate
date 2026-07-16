"""ffmpeg 燒錄字幕：subtitles filter（libass）重新編碼視訊、音訊直接複製。"""

from __future__ import annotations

import shutil
import subprocess
import sys
import threading
from collections import deque
from pathlib import Path

from .audio import FfmpegNotFoundError, find_ffmpeg
from .types import CancelCheck, JobCancelled, ProgressCallback

# ffmpeg 兩層跳脫：先 filter 選項值層（\ ' :），再 filtergraph 層（\ ' [ ] , ;）
_OPTION_SPECIALS = ("\\", "'", ":")
_GRAPH_SPECIALS = set("\\'[],;")

# Homebrew 新版把含 libass 的完整版拆到 keg-only 的 ffmpeg-full，不在 PATH 上
_FFMPEG_FULL_CANDIDATES = (
    "/opt/homebrew/opt/ffmpeg-full/bin/ffmpeg",
    "/usr/local/opt/ffmpeg-full/bin/ffmpeg",
)

_burn_ffmpeg_cache: str | None = None


def _supports_subtitles(binary: str) -> bool:
    """該 ffmpeg 是否具備 subtitles filter（需 libass）。"""
    try:
        result = subprocess.run(
            [binary, "-hide_banner", "-filters"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return " subtitles " in result.stdout


def find_burn_ffmpeg() -> str:
    """找出支援燒錄的 ffmpeg；PATH 上的精簡版沒有 libass 時退而找 ffmpeg-full。"""
    global _burn_ffmpeg_cache
    if _burn_ffmpeg_cache is not None:
        return _burn_ffmpeg_cache
    candidates: list[str] = []
    path_ffmpeg = find_ffmpeg()
    if path_ffmpeg is not None:
        candidates.append(path_ffmpeg)
    candidates.extend(c for c in _FFMPEG_FULL_CANDIDATES if Path(c).exists())
    for candidate in candidates:
        if _supports_subtitles(candidate):
            _burn_ffmpeg_cache = candidate
            return candidate
    if path_ffmpeg is None:
        raise FfmpegNotFoundError()
    raise FfmpegNotFoundError(
        "燒錄需要含 libass 的 ffmpeg（目前的 ffmpeg 沒有 subtitles filter）。\n"
        "macOS：brew install ffmpeg-full；Linux：安裝發行版完整版 ffmpeg；"
        "Windows：使用 gyan.dev 的 full build。"
    )


def _escape_filter_path(path: str) -> str:
    """跳脫 subtitles filter 的檔案路徑（依 ffmpeg filtergraph escaping 規則）。"""
    for ch in _OPTION_SPECIALS:
        path = path.replace(ch, "\\" + ch)
    return "".join("\\" + c if c in _GRAPH_SPECIALS else c for c in path)


def _subtitles_filter(subtitle: Path) -> str:
    """組出 -vf 的 subtitles filter 字串。"""
    vf = f"subtitles={_escape_filter_path(str(subtitle))}"
    if sys.platform == "darwin":
        # macOS 用內建 CJK 字型；其他平台交給 fontconfig 挑字型
        vf += ":force_style='FontName=PingFang TC'"
    return vf


def burn_skip_reason(subtitle: Path) -> str | None:
    """不支援燒錄時回傳原因；可燒錄回傳 None（僅支援 .srt）。"""
    if subtitle.suffix.lower() != ".srt":
        return f"{subtitle.suffix} 字幕不支援燒錄（僅支援 .srt），已略過"
    return None


def _probe_duration(video: Path) -> float:
    """ffprobe 取得影片秒數；失敗回傳 0（僅影響進度顯示，不影響燒錄）。"""
    ffprobe = shutil.which("ffprobe")
    if ffprobe is None:
        return 0.0
    try:
        result = subprocess.run(
            [
                ffprobe,
                "-v", "error",
                "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1",
                str(video),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=True,
            timeout=30,
        )
        return float(result.stdout.strip())
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError, ValueError):
        return 0.0


def burn_subtitles(
    video: Path,
    subtitle: Path,
    out: Path,
    on_progress: ProgressCallback | None = None,
    should_cancel: CancelCheck | None = None,
) -> Path:
    """把字幕燒錄進影片，回傳輸出路徑。

    進度由 `-progress pipe:1` 的 out_time_us 換算秒數回報；
    解析失敗只影響進度顯示，不影響燒錄結果。
    取消檢查在每個進度事件執行；取消時終止 ffmpeg 並移除半成品輸出。
    """
    ffmpeg = find_burn_ffmpeg()

    total = int(_probe_duration(video))
    cmd = [
        ffmpeg,
        "-y",
        "-v", "error",
        "-i", str(video),
        "-vf", _subtitles_filter(subtitle),
        "-c:a", "copy",
        "-progress", "pipe:1",
        str(out),
    ]
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert proc.stdout is not None

    # stderr 必須與 stdout 同步消化：等 stdout EOF 才讀會在 ffmpeg
    # 大量噴錯塞滿管道緩衝時互等死鎖，故用背景執行緒邊跑邊收（只留尾段供報錯）
    stderr_tail: deque[str] = deque(maxlen=50)

    def _drain_stderr() -> None:
        if proc.stderr is not None:
            for err_line in proc.stderr:
                stderr_tail.append(err_line)

    drainer = threading.Thread(target=_drain_stderr, daemon=True)
    drainer.start()

    cancelled = False
    for line in proc.stdout:
        if should_cancel is not None and should_cancel():
            cancelled = True
            proc.terminate()
            break
        if on_progress is None or total <= 0 or not line.startswith("out_time_us="):
            continue
        try:
            done = int(line.strip().split("=", 1)[1]) // 1_000_000
        except ValueError:
            continue  # 如 out_time_us=N/A
        on_progress("burn", min(done, total), total, "")

    code = proc.wait()
    drainer.join(timeout=5)

    if cancelled:
        try:
            out.unlink(missing_ok=True)  # 半成品影片沒有保留價值
        except OSError:
            pass
        raise JobCancelled()
    if code != 0:
        stderr = "".join(stderr_tail)
        raise RuntimeError(f"ffmpeg 燒錄失敗：{stderr.strip()[-500:]}")
    return out
