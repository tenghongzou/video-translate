"""GPU 加速整合層的補強：安裝鎖、閒置釋放、Job Object 綁定。"""

from __future__ import annotations

import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from video_translate.core import gpu_runtime, llama_server, model_store


@pytest.fixture(autouse=True)
def _isolate(tmp_path, monkeypatch):
    monkeypatch.setattr("platformdirs.user_data_dir", lambda appname: str(tmp_path / appname))
    llama_server.shutdown_server()
    yield
    llama_server.shutdown_server()


class TestInstallLock:
    def test_returns_early_when_other_party_installed_while_waiting(self, monkeypatch):
        """等鎖期間另一方已裝好 → 取得鎖後直接回傳，不重複下載與解壓。"""
        calls: list[int] = []
        state = {"installed": False}
        monkeypatch.setattr(gpu_runtime, "has_runtime", lambda: state["installed"])

        def fake_install(*_args, **_kwargs):
            calls.append(1)
            return gpu_runtime.runtime_dir()

        monkeypatch.setattr(gpu_runtime, "_download_and_install", fake_install)
        from filelock import FileLock

        lock_path = gpu_runtime.runtime_dir().parent / ".install.lock"
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        holder = FileLock(str(lock_path))
        holder.acquire()
        monkeypatch.setattr(model_store, "_LOCK_POLL_SECONDS", 0.05)

        result: list[Path] = []
        t = threading.Thread(target=lambda: result.append(gpu_runtime.download_runtime()))
        t.start()
        time.sleep(0.2)
        state["installed"] = True  # 持鎖方「裝好了」
        holder.release()
        t.join(5)
        assert result == [gpu_runtime.runtime_dir()]
        assert calls == []

    def test_cancel_while_waiting_for_install_lock(self, monkeypatch):
        monkeypatch.setattr(gpu_runtime, "has_runtime", lambda: False)
        monkeypatch.setattr(model_store, "_LOCK_POLL_SECONDS", 0.05)
        from filelock import FileLock

        lock_path = gpu_runtime.runtime_dir().parent / ".install.lock"
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        holder = FileLock(str(lock_path))
        holder.acquire()
        try:
            with pytest.raises(model_store.DownloadCancelled):
                gpu_runtime.download_runtime(should_cancel=lambda: True)
        finally:
            holder.release()

    def test_oserror_during_install_becomes_download_error(self, monkeypatch):
        """磁碟滿／檔案被占用等 OSError 統一轉 DownloadError，呼叫端才會降級 CPU。"""
        monkeypatch.setattr(gpu_runtime, "has_runtime", lambda: False)

        def boom(*_args, **_kwargs):
            raise PermissionError("檔案被占用")

        monkeypatch.setattr(gpu_runtime, "_download_and_install", boom)
        with pytest.raises(model_store.DownloadError, match="檔案被占用"):
            gpu_runtime.download_runtime()


class _FakeServer:
    def __init__(self, exe: Path, model_path: Path) -> None:
        self.running = False
        self.stopped = 0

    def start(self) -> None:
        self.running = True

    def is_running(self) -> bool:
        return self.running

    def stop(self) -> None:
        self.stopped += 1
        self.running = False

    @property
    def base_url(self) -> str:
        return "http://127.0.0.1:9999/v1"


class TestIdleRelease:
    @pytest.fixture(autouse=True)
    def _fake_server(self, tmp_path, monkeypatch):
        monkeypatch.setattr(gpu_runtime, "server_exe", lambda: tmp_path / "llama-server.exe")
        monkeypatch.setattr(llama_server, "LlamaServer", _FakeServer)
        monkeypatch.setattr(llama_server, "IDLE_TIMEOUT", 0.1)

    def test_stops_after_idle_timeout_when_last_user_releases(self, tmp_path):
        srv = llama_server.get_server(tmp_path / "m.gguf")
        llama_server.release_server()
        time.sleep(0.4)
        assert srv.stopped == 1
        assert llama_server._server is None

    def test_still_in_use_is_not_stopped(self, tmp_path):
        srv = llama_server.get_server(tmp_path / "m.gguf")
        llama_server.get_server(tmp_path / "m.gguf")  # 第二個使用者
        llama_server.release_server()
        time.sleep(0.4)
        assert srv.stopped == 0

    def test_reacquire_before_timeout_cancels_shutdown_and_reuses(self, tmp_path):
        srv = llama_server.get_server(tmp_path / "m.gguf")
        llama_server.release_server()
        again = llama_server.get_server(tmp_path / "m.gguf")
        time.sleep(0.4)
        assert again is srv
        assert srv.stopped == 0


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Job Object")
def test_child_bound_to_job_dies_with_job_handle():
    """真實子行程放進 kill-on-close Job：關閉 Job handle 即結束子行程。

    測試用獨立 Job（不動模組層級那個，否則會殺掉測試行程內其他綁定的子行程）。
    """
    import ctypes
    from ctypes import wintypes

    saved = llama_server._job_handle
    llama_server._job_handle = None
    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    try:
        llama_server._bind_to_parent_lifetime(proc)
        job = llama_server._job_handle
        assert job is not None
        k32 = ctypes.WinDLL("kernel32")
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle(job)
        proc.wait(timeout=5)
        assert proc.returncode is not None
    finally:
        if proc.poll() is None:
            proc.kill()
        llama_server._job_handle = saved
