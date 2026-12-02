"""core.gpu_runtime：GPU 元件偵測與下載（MockTransport，不碰網路）。"""

from __future__ import annotations

import hashlib
import io
import zipfile
from pathlib import Path

import httpx
import pytest

from video_translate.core import gpu_runtime, model_store


def _make_zip(entries: dict[str, bytes]) -> bytes:
    """在記憶體中打包一個 zip 檔，回傳位元組內容。"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _make_zip_with_info(items: list[tuple[zipfile.ZipInfo, bytes]]) -> bytes:
    """使用自訂 ZipInfo 建立 zip（用於測試路徑穿越／符號連結）。"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for info, data in items:
            zf.writestr(info, data)
    return buf.getvalue()


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@pytest.fixture(autouse=True)
def _isolate_env(tmp_path, monkeypatch):
    """將 platformdirs 資料目錄隔離到 tmp_path，並清除 has_nvidia_gpu 快取。"""
    monkeypatch.setattr("platformdirs.user_data_dir", lambda appname: str(tmp_path / appname))
    orig_has_gpu = gpu_runtime.has_nvidia_gpu
    orig_has_gpu.cache_clear()
    yield
    orig_has_gpu.cache_clear()


class TestDetection:
    def test_is_supported_platform_win64(self, monkeypatch):
        monkeypatch.setattr(gpu_runtime.sys, "platform", "win32")
        monkeypatch.setattr(gpu_runtime.platform, "machine", lambda: "AMD64")
        assert gpu_runtime.is_supported_platform() is True

    @pytest.mark.parametrize(
        ("plat", "arch"),
        [
            ("darwin", "arm64"),
            ("linux", "x86_64"),
            ("win32", "x86"),
            ("win32", "ARM64"),
        ],
    )
    def test_is_supported_platform_unsupported(self, monkeypatch, plat, arch):
        monkeypatch.setattr(gpu_runtime.sys, "platform", plat)
        monkeypatch.setattr(gpu_runtime.platform, "machine", lambda: arch)
        assert gpu_runtime.is_supported_platform() is False

    def test_has_nvidia_gpu_non_windows_false(self, monkeypatch):
        monkeypatch.setattr(gpu_runtime.sys, "platform", "linux")
        assert gpu_runtime.has_nvidia_gpu() is False

    def test_has_nvidia_gpu_loads_nvcuda_and_caches(self, monkeypatch):
        import ctypes

        calls: list[str] = []

        def fake_windll(name: str):
            calls.append(name)
            return object()

        monkeypatch.setattr(gpu_runtime.sys, "platform", "win32")
        monkeypatch.setattr(ctypes, "WinDLL", fake_windll, raising=False)

        assert gpu_runtime.has_nvidia_gpu() is True
        assert gpu_runtime.has_nvidia_gpu() is True
        assert calls == ["nvcuda.dll"]  # lru_cache 確保只嘗試載入一次

    def test_has_nvidia_gpu_handles_dll_error(self, monkeypatch):
        import ctypes

        def failing_windll(name: str):
            raise OSError("nvcuda.dll not found")

        monkeypatch.setattr(gpu_runtime.sys, "platform", "win32")
        monkeypatch.setattr(ctypes, "WinDLL", failing_windll, raising=False)

        assert gpu_runtime.has_nvidia_gpu() is False

    def test_paths_and_has_runtime(self, tmp_path):
        expected_dir = (
            tmp_path / "VideoTranslate" / "runtime" / f"llama-cpp-{gpu_runtime.RUNTIME_BUILD}-cuda"
        )
        assert gpu_runtime.runtime_dir() == expected_dir
        assert gpu_runtime.server_exe() == expected_dir / "llama-server.exe"
        assert gpu_runtime.has_runtime() is False

        # 只有執行檔但缺少 .complete 不算完成
        expected_dir.mkdir(parents=True)
        (expected_dir / "llama-server.exe").write_bytes(b"exe")
        assert gpu_runtime.has_runtime() is False

        # 兩者都存在才算完成
        (expected_dir / ".complete").touch()
        assert gpu_runtime.has_runtime() is True

        # 只有 .complete 但執行檔遺失也不算完成
        (expected_dir / "llama-server.exe").unlink()
        assert gpu_runtime.has_runtime() is False

    def test_gpu_available_and_runtime_needed(self, monkeypatch):
        monkeypatch.setattr(gpu_runtime, "is_supported_platform", lambda: True)
        monkeypatch.setattr(gpu_runtime, "has_nvidia_gpu", lambda: True)
        monkeypatch.setattr(gpu_runtime, "has_runtime", lambda: False)
        assert gpu_runtime.gpu_available() is False
        assert gpu_runtime.runtime_needed() is True

        monkeypatch.setattr(gpu_runtime, "has_runtime", lambda: True)
        assert gpu_runtime.gpu_available() is True
        assert gpu_runtime.runtime_needed() is False

        monkeypatch.setattr(gpu_runtime, "has_nvidia_gpu", lambda: False)
        assert gpu_runtime.gpu_available() is False
        assert gpu_runtime.runtime_needed() is False


class TestDownloadRuntime:
    def _setup_two_zips(
        self,
        monkeypatch,
        zip1_bytes: bytes,
        zip2_bytes: bytes,
        *,
        sha1: str | None = None,
        sha2: str | None = None,
    ) -> httpx.MockTransport:
        url1 = "https://example.test/llama.zip"
        url2 = "https://example.test/cudart.zip"
        monkeypatch.setattr(
            gpu_runtime,
            "ASSETS",
            (
                ("llama.zip", url1, len(zip1_bytes), sha1 or _sha256(zip1_bytes)),
                ("cudart.zip", url2, len(zip2_bytes), sha2 or _sha256(zip2_bytes)),
            ),
        )
        files = {url1: zip1_bytes, url2: zip2_bytes}

        def handler(request: httpx.Request) -> httpx.Response:
            body = files.get(str(request.url))
            if body is None:
                return httpx.Response(404)
            return httpx.Response(200, content=body, headers={"Content-Length": str(len(body))})

        return httpx.MockTransport(handler)

    def test_download_success_extracts_marks_complete_and_cleans_zips(self, monkeypatch):
        zip1 = _make_zip({"llama-server.exe": b"fake-server", "ggml.dll": b"ggml-bin"})
        zip2 = _make_zip({"cudart64_12.dll": b"cuda-rt", "sub/info.txt": b"ok"})
        transport = self._setup_two_zips(monkeypatch, zip1, zip2)

        progress: list[tuple[int, int | None]] = []
        result = gpu_runtime.download_runtime(
            on_progress=lambda d, t: progress.append((d, t)),
            transport=transport,
        )

        assert result == gpu_runtime.runtime_dir()
        assert gpu_runtime.has_runtime() is True
        assert (result / "llama-server.exe").read_bytes() == b"fake-server"
        assert (result / "ggml.dll").read_bytes() == b"ggml-bin"
        assert (result / "cudart64_12.dll").read_bytes() == b"cuda-rt"
        assert (result / "sub" / "info.txt").read_bytes() == b"ok"
        assert (result / ".complete").is_file()

        # zip 檔安裝後應刪除
        downloads_dir = result.parent / "downloads"
        assert not (downloads_dir / "llama.zip").exists()
        assert not (downloads_dir / "cudart.zip").exists()

        # 累計進度應以兩檔總 bytes 回報並單調遞增到 100%
        total = len(zip1) + len(zip2)
        assert progress
        assert all(t == total for _, t in progress)
        done_values = [d for d, _ in progress]
        assert done_values == sorted(done_values)
        assert progress[-1] == (total, total)

    def test_existing_runtime_skips_download(self):
        target = gpu_runtime.runtime_dir()
        target.mkdir(parents=True)
        (target / "llama-server.exe").write_bytes(b"existing")
        (target / ".complete").touch()

        def handler(request: httpx.Request) -> httpx.Response:
            raise AssertionError("已安裝不應發出任何網路請求")

        result = gpu_runtime.download_runtime(transport=httpx.MockTransport(handler))
        assert result == target
        assert (target / "llama-server.exe").read_bytes() == b"existing"

    def test_sha256_mismatch_deletes_bad_zip_and_raises(self, monkeypatch):
        zip1 = _make_zip({"llama-server.exe": b"fake-server"})
        zip2 = _make_zip({"cudart64_12.dll": b"cuda-rt"})
        transport = self._setup_two_zips(monkeypatch, zip1, zip2, sha2="0" * 64)

        with pytest.raises(model_store.DownloadError, match="雜湊驗證失敗"):
            gpu_runtime.download_runtime(transport=transport)

        downloads_dir = gpu_runtime.runtime_dir().parent / "downloads"
        # 驗證失敗的第二個 zip 必須被刪除，不得留下壞檔
        assert not (downloads_dir / "cudart.zip").exists()
        assert gpu_runtime.has_runtime() is False
        assert not gpu_runtime.runtime_dir().exists()

    def test_cancel_raises_and_does_not_mark_complete(self, monkeypatch):
        zip1 = _make_zip({"llama-server.exe": b"fake-server"})
        zip2 = _make_zip({"cudart64_12.dll": b"cuda-rt"})
        transport = self._setup_two_zips(monkeypatch, zip1, zip2)

        with pytest.raises(model_store.DownloadCancelled):
            gpu_runtime.download_runtime(should_cancel=lambda: True, transport=transport)

        assert gpu_runtime.has_runtime() is False
        assert not (gpu_runtime.runtime_dir() / ".complete").exists()

    @pytest.mark.parametrize(
        "evil_member",
        [
            "../../evil.txt",
            "..\\..\\evil.txt",
            "sub/../../../evil.txt",
            "/etc/evil.txt",
            "C:\\Windows\\evil.dll",
        ],
    )
    def test_zip_slip_blocked(self, monkeypatch, evil_member):
        evil_zip = _make_zip({evil_member: b"pwned"})
        ok_zip = _make_zip({"cudart64_12.dll": b"cuda-rt"})
        transport = self._setup_two_zips(monkeypatch, evil_zip, ok_zip)

        with pytest.raises(model_store.DownloadError, match="不安全的路徑"):
            gpu_runtime.download_runtime(transport=transport)

        assert gpu_runtime.has_runtime() is False
        assert not gpu_runtime.runtime_dir().exists()
        # 確認沒有殘留暫存 staging 目錄
        runtime_parent = gpu_runtime.runtime_dir().parent
        assert not list(runtime_parent.glob("*.staging-*"))

    def test_zip_symlink_blocked(self, monkeypatch):
        info = zipfile.ZipInfo("link.dll")
        info.external_attr = (0o120777 << 16)
        evil_zip = _make_zip_with_info([(info, b"/outside/target")])
        ok_zip = _make_zip({"cudart64_12.dll": b"cuda-rt"})
        transport = self._setup_two_zips(monkeypatch, evil_zip, ok_zip)

        with pytest.raises(model_store.DownloadError, match="符號連結"):
            gpu_runtime.download_runtime(transport=transport)

        assert gpu_runtime.has_runtime() is False

    def test_replaces_incomplete_runtime_dir_atomically(self, monkeypatch):
        # 模擬上次異常留下的半套目錄（沒有 .complete）
        stale = gpu_runtime.runtime_dir()
        stale.mkdir(parents=True)
        (stale / "stale.txt").write_bytes(b"old")

        zip1 = _make_zip({"llama-server.exe": b"fresh-server"})
        zip2 = _make_zip({"cudart64_12.dll": b"fresh-cuda"})
        transport = self._setup_two_zips(monkeypatch, zip1, zip2)

        result = gpu_runtime.download_runtime(transport=transport)
        assert result == stale
        assert gpu_runtime.has_runtime() is True
        assert not (result / "stale.txt").exists()
        assert (result / "llama-server.exe").read_bytes() == b"fresh-server"
