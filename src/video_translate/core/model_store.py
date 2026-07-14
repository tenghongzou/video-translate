"""GGUF 模型檔管理：從 Hugging Face 下載、存於本機資料目錄。

內置引擎（embedded）的模型來源。下載寫到 .part 暫存檔並支援
HTTP Range 續傳，完成後才 rename 成正式檔名——中途取消或斷線
不會留下半套的正式檔。

大檔下載中途斷線是常態（實測 CDN 會 reset 連線），因此網路類
錯誤自動從 .part 斷點續傳重試；只有「連續多次毫無進度」才放棄。
"""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path

import httpx

_CONNECT_TIMEOUT = 10.0
_READ_TIMEOUT = 600.0  # 串流兩個 chunk 之間的逾時
_CHUNK_SIZE = 1 << 20  # 1 MB
_MAX_STALLED_RETRIES = 5  # 連續無進度的重試上限（有進度就歸零）


class DownloadError(RuntimeError):
    """模型下載失敗。"""


class DownloadCancelled(Exception):
    """模型下載被取消（.part 保留供續傳）。"""


def gguf_dir() -> Path:
    """GGUF 模型存放目錄（與 whisper 模型同層的 models/ 下）。"""
    from platformdirs import user_data_dir

    return Path(user_data_dir("VideoTranslate")) / "models" / "gguf"


def gguf_path(filename: str) -> Path:
    return gguf_dir() / filename


def has_gguf(filename: str) -> bool:
    """模型檔是否已下載完成（.part 不算）。"""
    path = gguf_path(filename)
    return path.is_file() and path.stat().st_size > 0


def format_size(n: int) -> str:
    if n >= 1 << 30:
        return f"{n / (1 << 30):.1f} GB"
    return f"{n / (1 << 20):.0f} MB"


def download_gguf(
    repo: str,
    filename: str,
    on_progress: Callable[[int, int | None], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
    transport: httpx.BaseTransport | None = None,
) -> Path:
    """從 Hugging Face 下載 GGUF，回傳本機路徑；已存在則直接回傳。

    on_progress(已下載 bytes, 總 bytes 或 None)；失敗丟 DownloadError，
    should_cancel 回 True 時丟 DownloadCancelled。網路類錯誤自動從
    斷點續傳重試，連續 _MAX_STALLED_RETRIES 次毫無進度才放棄。
    """
    dest = gguf_path(filename)
    if has_gguf(filename):
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(dest.suffix + ".part")
    url = f"https://huggingface.co/{repo}/resolve/main/{filename}"

    stalled = 0
    while True:
        offset = part.stat().st_size if part.is_file() else 0
        try:
            _stream_to_part(url, part, offset, on_progress, should_cancel, transport)
        except httpx.HTTPStatusError as exc:
            # 4xx/5xx（如檔名打錯的 404）重試無意義，直接失敗
            raise DownloadError(f"下載模型 {filename} 失敗：{exc}") from exc
        except httpx.HTTPError as exc:
            # 連線中斷／逾時等網路錯誤：有進度就繼續從斷點重試
            new_offset = part.stat().st_size if part.is_file() else 0
            stalled = 0 if new_offset > offset else stalled + 1
            if stalled > _MAX_STALLED_RETRIES:
                raise DownloadError(f"下載模型 {filename} 失敗：{exc}") from exc
            if stalled:  # 有進度就立即重連，原地踏步才退避
                time.sleep(min(2**stalled, 30))
            continue
        part.replace(dest)
        return dest


def _stream_to_part(
    url: str,
    part: Path,
    offset: int,
    on_progress: Callable[[int, int | None], None] | None,
    should_cancel: Callable[[], bool] | None,
    transport: httpx.BaseTransport | None,
) -> None:
    """單次串流下載到 .part（自 offset 續傳）；網路錯誤原樣拋給呼叫端重試。"""
    headers = {"Range": f"bytes={offset}-"} if offset else {}
    timeout = httpx.Timeout(_CONNECT_TIMEOUT, read=_READ_TIMEOUT)
    with httpx.Client(timeout=timeout, follow_redirects=True, transport=transport) as client:
        with client.stream("GET", url, headers=headers) as resp:
            resp.raise_for_status()
            if resp.status_code != 206:
                offset = 0  # 伺服器不支援 Range：重頭下載
            content_length = resp.headers.get("Content-Length")
            total = int(content_length) + offset if content_length else None
            done = offset
            mode = "ab" if offset else "wb"
            with part.open(mode) as f:
                for chunk in resp.iter_bytes(_CHUNK_SIZE):
                    if should_cancel is not None and should_cancel():
                        raise DownloadCancelled()
                    f.write(chunk)
                    done += len(chunk)
                    if on_progress is not None:
                        on_progress(done, total)
