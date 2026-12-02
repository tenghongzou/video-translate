"""GPU 加速元件（官方 llama.cpp CUDA 版 llama-server）的偵測與下載。

Windows 64 位元且偵測到 NVIDIA GPU 驅動（nvcuda.dll）時，可下載官方
CUDA 版 llama-server 與 CUDA runtime DLL 到使用者資料目錄；下載過程
重用 model_store 的檔案鎖與斷點續傳，完成 sha256 驗證後解壓至同層
暫存目錄並原子性替換為正式目錄，寫入 .complete 標記後刪除 zip。
"""

from __future__ import annotations

import functools
import hashlib
import platform
import shutil
import sys
import uuid
import zipfile
from collections.abc import Callable
from pathlib import Path, PurePosixPath

import httpx

from . import model_store

RUNTIME_BUILD = "b12921"
_BASE = f"https://github.com/ggml-org/llama.cpp/releases/download/{RUNTIME_BUILD}"
# (檔名, URL, bytes, sha256)
ASSETS: tuple[tuple[str, str, int, str], ...] = (
    (
        f"llama-{RUNTIME_BUILD}-bin-win-cuda-12.4-x64.zip",
        f"{_BASE}/llama-{RUNTIME_BUILD}-bin-win-cuda-12.4-x64.zip",
        375_052_563,
        "add56ee19675cf7622dfcbe246a8ce2fbb25f8c3a09794f13c07a1eb67af670a",
    ),
    (
        "cudart-llama-bin-win-cuda-12.4-x64.zip",
        f"{_BASE}/cudart-llama-bin-win-cuda-12.4-x64.zip",
        391_443_627,
        "8c79a9b226de4b3cacfd1f83d24f962d0773be79f1e7b75c6af4ded7e32ae1d6",
    ),
)
RUNTIME_SIZE_ESTIMATE = sum(a[2] for a in ASSETS)

_HASH_CHUNK_SIZE = 1 << 20  # 1 MB


def is_supported_platform() -> bool:
    """目前平台是否支援官方 Windows 64 位元 CUDA 版 llama-server。"""
    return sys.platform == "win32" and platform.machine().lower() in ("amd64", "x86_64")


@functools.lru_cache(maxsize=1)
def has_nvidia_gpu() -> bool:
    """是否偵測到 NVIDIA GPU 驅動（Windows 上能載入 nvcuda.dll）。"""
    if sys.platform != "win32":
        return False
    try:
        import ctypes

        ctypes.WinDLL("nvcuda.dll")
        return True
    except Exception:  # noqa: BLE001 - 任何載入錯誤（含無驅動／非 64 位元）皆視為不可用
        return False


def runtime_dir() -> Path:
    """GPU 加速元件的存放目錄。"""
    from platformdirs import user_data_dir

    return Path(user_data_dir("VideoTranslate")) / "runtime" / f"llama-cpp-{RUNTIME_BUILD}-cuda"


def server_exe() -> Path:
    """llama-server 執行檔路徑。"""
    return runtime_dir() / "llama-server.exe"


def has_runtime() -> bool:
    """GPU 加速元件是否已下載並解壓完成（同時檢查執行檔與 .complete 標記）。"""
    return server_exe().is_file() and (runtime_dir() / ".complete").is_file()


def gpu_available() -> bool:
    """平台、NVIDIA GPU 驅動與 GPU 加速元件皆已就緒。"""
    return is_supported_platform() and has_nvidia_gpu() and has_runtime()


def runtime_needed() -> bool:
    """平台與 NVIDIA GPU 驅動皆符合，但尚未下載 GPU 加速元件。"""
    return is_supported_platform() and has_nvidia_gpu() and not has_runtime()


def _sha256_file(path: Path) -> str:
    """以串流方式計算檔案的 SHA-256 雜湊值（不整檔讀入記憶體）。"""
    digest = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(_HASH_CHUNK_SIZE):
            digest.update(chunk)
    return digest.hexdigest()


def _safe_extract_zip(
    zip_path: Path,
    dest_dir: Path,
    should_cancel: Callable[[], bool] | None = None,
) -> None:
    """將 zip 安全解壓至 dest_dir，防範路徑穿越（zip slip）與符號連結逃逸。"""
    root = dest_dir.resolve()
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            for info in zf.infolist():
                if should_cancel is not None and should_cancel():
                    raise model_store.DownloadCancelled()
                member = info.filename
                normalized = member.replace("\\", "/")
                parts = PurePosixPath(normalized).parts
                if (
                    normalized.startswith("/")
                    or any(p == ".." for p in parts)
                    or any(":" in p for p in parts)
                ):
                    raise model_store.DownloadError(
                        f"壓縮檔 {zip_path.name} 包含不安全的路徑：{member}"
                    )
                if not parts:
                    continue
                out_path = (root / Path(*parts)).resolve()
                if out_path != root and not out_path.is_relative_to(root):
                    raise model_store.DownloadError(
                        f"壓縮檔 {zip_path.name} 包含不安全的路徑：{member}"
                    )
                # 擋掉 Unix 符號連結（0o120000），避免藉符號連結寫出目標目錄外
                if (info.external_attr >> 16) & 0o170000 == 0o120000:
                    raise model_store.DownloadError(
                        f"壓縮檔 {zip_path.name} 包含不支援的符號連結：{member}"
                    )
                if info.is_dir():
                    out_path.mkdir(parents=True, exist_ok=True)
                    continue
                out_path.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info, "r") as src, out_path.open("wb") as dst:
                    shutil.copyfileobj(src, dst)
    except zipfile.BadZipFile as exc:
        raise model_store.DownloadError(f"解壓縮 GPU 元件 {zip_path.name} 失敗：{exc}") from exc


def download_runtime(
    on_progress: Callable[[int, int | None], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
    transport: httpx.BaseTransport | None = None,
) -> Path:
    """下載並安裝 GPU 加速元件，回傳 runtime_dir()；已安裝則直接回傳。

    依序下載 ASSETS 中的壓縮檔（重用 model_store 的檔案鎖與斷點續傳），
    以串流 SHA-256 驗證每個壓縮檔後解壓到同層暫存目錄，寫入 .complete
    標記再原子性 rename 為 runtime_dir()，最後清理下載的 zip。
    on_progress(累計 bytes, 總 bytes)。
    """
    target_dir = runtime_dir()
    if has_runtime():
        return target_dir

    # 整段安裝加鎖：GUI 預下載與管線最後防線可能同時呼叫。若不鎖，後到的一方
    # 會在解壓後 rmtree 先到者已安裝（且可能正被 llama-server 載入）的目錄，
    # Windows 下 DLL 被占用而丟 OSError，讓整個翻譯工作失敗
    from filelock import FileLock, Timeout

    target_dir.parent.mkdir(parents=True, exist_ok=True)
    lock = FileLock(str(target_dir.parent / ".install.lock"))
    while True:
        if should_cancel is not None and should_cancel():
            raise model_store.DownloadCancelled()
        try:
            lock.acquire(timeout=model_store._LOCK_POLL_SECONDS)
            break
        except Timeout:
            if on_progress is not None:
                on_progress(0, None)  # 另一方安裝中：回報不確定進度
    try:
        if has_runtime():
            return target_dir  # 等待期間另一方已安裝完成
        try:
            return _download_and_install(target_dir, on_progress, should_cancel, transport)
        except OSError as exc:
            # 磁碟滿、權限、檔案被占用等：統一轉成 DownloadError，讓呼叫端走「降級 CPU」路徑
            raise model_store.DownloadError(f"安裝 GPU 加速元件失敗：{exc}") from exc
    finally:
        lock.release()


def _download_and_install(
    target_dir: Path,
    on_progress: Callable[[int, int | None], None] | None,
    should_cancel: Callable[[], bool] | None,
    transport: httpx.BaseTransport | None,
) -> Path:
    """download_runtime 的本體（呼叫端已持有安裝鎖）。"""
    downloads_dir = target_dir.parent / "downloads"
    total_bytes = sum(size for _, _, size, _ in ASSETS)
    completed_bytes = 0
    downloaded_zips: list[Path] = []

    for filename, url, size, expected_sha256 in ASSETS:
        if should_cancel is not None and should_cancel():
            raise model_store.DownloadCancelled()

        dest = downloads_dir / filename
        base_offset = completed_bytes

        def file_progress(done: int, _file_total: int | None, _base: int = base_offset) -> None:
            if on_progress is not None:
                on_progress(_base + done, total_bytes)

        model_store._download_file_with_lock(
            url,
            dest,
            already_done=lambda d=dest: d.is_file() and d.stat().st_size > 0,
            error_label=f"GPU 元件 {filename}",
            on_progress=file_progress,
            should_cancel=should_cancel,
            transport=transport,
        )

        if should_cancel is not None and should_cancel():
            raise model_store.DownloadCancelled()

        actual_sha256 = _sha256_file(dest)
        if actual_sha256.lower() != expected_sha256.lower():
            dest.unlink(missing_ok=True)
            raise model_store.DownloadError(
                f"GPU 元件 {filename} 雜湊驗證失敗（預期 {expected_sha256}，實際 {actual_sha256}）"
            )

        completed_bytes += size
        if on_progress is not None:
            on_progress(completed_bytes, total_bytes)
        downloaded_zips.append(dest)

    # 解壓至同層暫存目錄，寫入完成標記後再 rename 為正式目錄，確保結果原子性
    staging_dir = target_dir.parent / f".{target_dir.name}.staging-{uuid.uuid4().hex[:8]}"
    staging_dir.mkdir(parents=True, exist_ok=True)
    try:
        for zip_path in downloaded_zips:
            _safe_extract_zip(zip_path, staging_dir, should_cancel=should_cancel)
        (staging_dir / ".complete").touch()
        if target_dir.exists():
            shutil.rmtree(target_dir)
        staging_dir.rename(target_dir)
    except Exception:
        shutil.rmtree(staging_dir, ignore_errors=True)
        raise

    # 安裝完成後刪除 zip 檔以節省磁碟空間
    for zip_path in downloaded_zips:
        zip_path.unlink(missing_ok=True)

    return target_dir
