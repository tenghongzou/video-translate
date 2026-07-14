"""模型檔管理：GGUF 與 whisper 模型從 Hugging Face 下載、存於本機資料目錄。

下載寫到 .part 暫存檔並支援 HTTP Range 續傳，完成後才 rename 成
正式檔名——中途取消或斷線不會留下半套的正式檔。

大檔下載中途斷線是常態（實測 CDN 會 reset 連線），因此網路類
錯誤自動從 .part 斷點續傳重試；只有「連續多次毫無進度」才放棄。

每個目標檔下載全程持有檔案鎖（filelock）：GUI 背景下載與 pipeline
的最後防線可能同時呼叫，若不串行化，兩條執行緒會同時 Range 續傳
寫同一個 .part 檔造成資料毀損。等待鎖的一方以輪詢方式取鎖，
期間回報對方 .part 的大小，讓 UI 看得到「別人正在下載」的進展。

whisper 模型（多檔 repo）下載到自管目錄 models/whisper/{name}/，
全部檔案完成後寫 .complete 標記；faster-whisper 以本機路徑載入。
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
_LOCK_POLL_SECONDS = 1.0  # 等待檔案鎖的輪詢間隔（期間檢查取消、回報進度）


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

    全程持有檔案鎖：多方（GUI 背景下載、引擎最後防線）同時呼叫
    只會有一方實際下載；等待方輪詢取鎖，期間回報對方 .part 的
    大小（total 為 None），取得鎖後若已下載完成則直接回傳。
    """
    dest = gguf_path(filename)
    url = f"https://huggingface.co/{repo}/resolve/main/{filename}"
    _download_file_with_lock(
        url,
        dest,
        already_done=lambda: has_gguf(filename),
        error_label=f"模型 {filename}",
        on_progress=on_progress,
        should_cancel=should_cancel,
        transport=transport,
    )
    return dest


def _download_file_with_lock(
    url: str,
    dest: Path,
    already_done: Callable[[], bool],
    error_label: str,
    on_progress: Callable[[int, int | None], None] | None,
    should_cancel: Callable[[], bool] | None,
    transport: httpx.BaseTransport | None,
) -> None:
    """單一目標檔的加鎖下載（.part 續傳；see module docstring）。"""
    if already_done():
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(dest.suffix + ".part")

    from filelock import FileLock, Timeout

    lock = FileLock(str(dest) + ".lock")
    # 輪詢 + 短 timeout 取鎖：不無限期硬等，等待期間仍可取消、回報進度
    while True:
        if should_cancel is not None and should_cancel():
            raise DownloadCancelled()
        try:
            lock.acquire(timeout=_LOCK_POLL_SECONDS)
            break
        except Timeout:
            # 另一方持鎖下載中：回報其 .part 大小，讓等待方看得到進展
            if on_progress is not None:
                try:
                    on_progress(part.stat().st_size, None)
                except OSError:
                    pass  # .part 尚未建立或對方剛 rename 成正式檔
    try:
        if already_done():
            return  # 等待期間另一方已下載完成
        _download_locked(url, dest, part, error_label, on_progress, should_cancel, transport)
    finally:
        lock.release()


def _download_locked(
    url: str,
    dest: Path,
    part: Path,
    error_label: str,
    on_progress: Callable[[int, int | None], None] | None,
    should_cancel: Callable[[], bool] | None,
    transport: httpx.BaseTransport | None,
) -> Path:
    """實際下載（呼叫端已持有檔案鎖）：斷點續傳直到完成或放棄。"""
    stalled = 0
    while True:
        offset = part.stat().st_size if part.is_file() else 0
        try:
            _stream_to_part(url, part, offset, on_progress, should_cancel, transport)
        except httpx.HTTPStatusError as exc:
            # 4xx/5xx（如檔名打錯的 404）重試無意義，直接失敗
            raise DownloadError(f"下載{error_label} 失敗：{exc}") from exc
        except httpx.HTTPError as exc:
            # 連線中斷／逾時等網路錯誤：有進度就繼續從斷點重試
            new_offset = part.stat().st_size if part.is_file() else 0
            stalled = 0 if new_offset > offset else stalled + 1
            if stalled > _MAX_STALLED_RETRIES:
                raise DownloadError(f"下載{error_label} 失敗：{exc}") from exc
            if stalled:  # 有進度就立即重連，原地踏步才退避
                time.sleep(min(2**stalled, 30))
            continue
        part.replace(dest)
        return dest


# ---- whisper 模型（多檔 repo）----

# 首次設定的磁碟/流量預估（bytes，非精確值）
GGUF_SIZE_ESTIMATE = 4_600_000_000
WHISPER_SIZE_ESTIMATES: dict[str, int] = {
    "tiny": 75_000_000,
    "base": 145_000_000,
    "small": 484_000_000,
    "medium": 1_530_000_000,
    "large-v3": 3_100_000_000,
}


def whisper_repo(model_name: str) -> str:
    """短名（如 large-v3）對應官方 Systran repo；含 "/" 視為完整 repo id。"""
    return model_name if "/" in model_name else f"Systran/faster-whisper-{model_name}"


def whisper_dir(model_name: str) -> Path:
    from platformdirs import user_data_dir

    safe = model_name.replace("/", "--")
    return Path(user_data_dir("VideoTranslate")) / "models" / "whisper" / safe


def has_whisper(model_name: str) -> bool:
    """whisper 模型是否已由本模組下載完成（.complete 標記）。"""
    return (whisper_dir(model_name) / ".complete").is_file()


def download_whisper(
    model_name: str,
    on_progress: Callable[[str, int, int | None], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
    transport: httpx.BaseTransport | None = None,
) -> Path:
    """下載 whisper 模型整個 repo 到自管目錄，回傳目錄路徑（可直接餵
    WhisperModel）。已完成則直接回傳。

    on_progress(檔名, 已下載 bytes, 總 bytes 或 None)——model.bin 佔
    絕大多數流量，逐檔回報足以驅動百分比。續傳粒度：完成的檔案跳過、
    未完成的檔案從 .part 斷點續傳；全部完成才寫 .complete。
    """
    dest_dir = whisper_dir(model_name)
    if has_whisper(model_name):
        return dest_dir
    repo = whisper_repo(model_name)
    for filename in _list_whisper_files(repo, transport):
        dest = dest_dir / filename
        url = f"https://huggingface.co/{repo}/resolve/main/{filename}"

        def file_progress(done: int, total: int | None, _name: str = filename) -> None:
            if on_progress is not None:
                on_progress(_name, done, total)

        _download_file_with_lock(
            url,
            dest,
            already_done=lambda d=dest: d.is_file() and d.stat().st_size > 0,
            error_label=f"語音辨識模型 {model_name}（{filename}）",
            on_progress=file_progress,
            should_cancel=should_cancel,
            transport=transport,
        )
    (dest_dir / ".complete").touch()
    return dest_dir


def _list_whisper_files(repo: str, transport: httpx.BaseTransport | None) -> list[str]:
    """列出 repo 的模型檔清單（動態查 HF API，免硬編各版本的檔名差異）。

    model.bin 必在（faster-whisper/CTranslate2 的權重檔），排序讓小檔
    先下載——大檔失敗時小檔已就位，續傳只剩 model.bin。
    """
    url = f"https://huggingface.co/api/models/{repo}"
    timeout = httpx.Timeout(_CONNECT_TIMEOUT, read=30.0)
    try:
        with httpx.Client(timeout=timeout, follow_redirects=True, transport=transport) as client:
            resp = client.get(url)
            resp.raise_for_status()
            siblings = resp.json().get("siblings", [])
    except httpx.HTTPError as exc:
        raise DownloadError(f"查詢語音辨識模型 {repo} 檔案清單失敗：{exc}") from exc
    names = [
        s["rfilename"]
        for s in siblings
        if "/" not in s["rfilename"]
        and not s["rfilename"].startswith(".")
        and s["rfilename"] not in ("README.md",)
    ]
    if "model.bin" not in names:
        raise DownloadError(f"語音辨識模型 {repo} 缺少 model.bin，無法使用")
    return sorted(names, key=lambda n: (n == "model.bin", n))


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
