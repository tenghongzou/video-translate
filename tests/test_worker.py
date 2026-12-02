"""worker 層：錯誤人話化（humanize_error）與防休眠（_SleepInhibitor）。"""

from __future__ import annotations

import os
import subprocess
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")

from video_translate.app.worker import _SleepInhibitor, humanize_error  # noqa: E402


# ---- humanize_error ----


def test_humanize_httpx_connection_errors() -> None:
    httpx = pytest.importorskip("httpx")

    expected = "無法連上翻譯服務，請檢查網路後重試"
    assert humanize_error(httpx.ConnectError("[Errno 61] Connection refused")) == expected
    assert humanize_error(httpx.ConnectTimeout("timed out")) == expected
    assert humanize_error(httpx.ReadTimeout("timed out")) == expected


def test_humanize_anthropic_auth_error_by_class_name() -> None:
    # 用類名比對，不 import anthropic → 用假類模擬即可
    class AuthenticationError(Exception):
        pass

    assert (
        humanize_error(AuthenticationError("Error code: 401"))
        == "Claude API Key 無效或未設定，請到設定填入"
    )


def test_humanize_chinese_message_passthrough() -> None:
    # 訊息已是中文 → 原樣回傳，不再包裝
    assert humanize_error(RuntimeError("模型下載失敗，請重試")) == "模型下載失敗，請重試"
    # 日文也算 CJK
    assert humanize_error(RuntimeError("モデルがありません")) == "モデルがありません"


def test_humanize_generic_error_keeps_original() -> None:
    assert humanize_error(ValueError("bad value")) == "處理失敗：bad value"


def test_humanize_common_os_errors() -> None:
    import errno

    # 磁碟滿（burn-in / 模型下載常見）
    assert "磁碟空間不足" in humanize_error(OSError(errno.ENOSPC, "No space left on device"))
    # 權限與找不到檔案
    assert "權限" in humanize_error(PermissionError(13, "Permission denied"))
    missing = FileNotFoundError(2, "No such file or directory")
    missing.filename = "/tmp/a.mp4"
    assert humanize_error(missing) == "找不到檔案：/tmp/a.mp4"


def test_humanize_httpx_status_error() -> None:
    import httpx

    request = httpx.Request("GET", "http://x")
    exc = httpx.HTTPStatusError(
        "Server error '503'", request=request, response=httpx.Response(503, request=request)
    )
    assert humanize_error(exc) == "翻譯服務暫時無法使用，請稍後重試"


def test_worker_emits_humanized_error(monkeypatch) -> None:
    """PipelineWorker.run 失敗時 emit 的是人話訊息。"""
    import time
    from pathlib import Path

    from PySide6.QtWidgets import QApplication

    from video_translate.app import worker as worker_mod
    from video_translate.core.types import EngineSettings, Job

    app = QApplication.instance() or QApplication([])

    def boom(job, settings, on_progress, should_cancel=None):  # noqa: ANN001, ANN202
        raise ValueError("bad value")

    monkeypatch.setattr(worker_mod.pipeline, "run", boom)
    worker = worker_mod.PipelineWorker()
    failed: list[tuple[int, str]] = []
    worker.jobFailed.connect(lambda job_id, msg: failed.append((job_id, msg)))
    worker.enqueue(1, Job(video_path=Path("a.mp4")), EngineSettings())
    worker.start()
    try:
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and not failed:
            app.processEvents()
            time.sleep(0.01)
    finally:
        worker.stop()
        worker.wait(3000)
    app.processEvents()

    assert failed == [(1, "處理失敗：bad value")]


# ---- _SleepInhibitor ----


def test_sleep_inhibitor_noop_on_non_darwin(monkeypatch) -> None:
    """非 darwin 一律 no-op：不啟動任何子行程。"""
    from video_translate.app import worker as worker_mod

    monkeypatch.setattr(worker_mod.sys, "platform", "linux")

    def fail_popen(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        raise AssertionError("非 darwin 不應啟動 caffeinate")

    monkeypatch.setattr(worker_mod.subprocess, "Popen", fail_popen)
    inhibitor = _SleepInhibitor()
    inhibitor.start()
    inhibitor.stop()
    assert inhibitor._proc is None


@pytest.mark.skipif(sys.platform != "darwin", reason="darwin 限定")
def test_sleep_inhibitor_start_stop_on_darwin() -> None:
    """darwin 上 start/stop 不拋例外、冪等（不斷言 caffeinate 一定存在）。"""
    inhibitor = _SleepInhibitor()
    inhibitor.start()
    inhibitor.start()  # 冪等：重複 start 不會多開行程
    inhibitor.stop()
    inhibitor.stop()  # 冪等：重複 stop 無害
    assert inhibitor._proc is None


def test_sleep_inhibitor_tolerates_popen_failure(monkeypatch) -> None:
    """caffeinate 不存在（Popen 丟 OSError）→ 靜默放棄，不拋例外。"""
    from video_translate.app import worker as worker_mod

    monkeypatch.setattr(worker_mod.sys, "platform", "darwin")

    def raise_oserror(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        raise FileNotFoundError("caffeinate not found")

    monkeypatch.setattr(worker_mod.subprocess, "Popen", raise_oserror)
    inhibitor = _SleepInhibitor()
    inhibitor.start()
    inhibitor.stop()
    assert inhibitor._proc is None


def test_sleep_inhibitor_windows_sets_and_clears_execution_state(monkeypatch) -> None:
    """Windows：start 設定 ES_SYSTEM_REQUIRED、stop（同執行緒）解除，皆冪等。"""
    from video_translate.app import worker as worker_mod

    monkeypatch.setattr(worker_mod.sys, "platform", "win32")
    calls: list[int] = []
    monkeypatch.setattr(
        worker_mod, "_set_execution_state", lambda flags: (calls.append(flags), True)[1]
    )

    inhibitor = _SleepInhibitor()
    inhibitor.start()
    inhibitor.start()  # 冪等：不重複呼叫 API
    assert calls == [worker_mod._ES_CONTINUOUS | worker_mod._ES_SYSTEM_REQUIRED]
    inhibitor.stop()
    inhibitor.stop()  # 冪等
    assert calls == [
        worker_mod._ES_CONTINUOUS | worker_mod._ES_SYSTEM_REQUIRED,
        worker_mod._ES_CONTINUOUS,
    ]
    assert inhibitor._es_thread_id is None


def test_sleep_inhibitor_windows_stop_from_other_thread_is_noop(monkeypatch) -> None:
    """Windows 執行狀態綁定執行緒：別的執行緒 stop() 不得呼叫解除 API。"""
    import threading

    from video_translate.app import worker as worker_mod

    monkeypatch.setattr(worker_mod.sys, "platform", "win32")
    calls: list[int] = []
    monkeypatch.setattr(
        worker_mod, "_set_execution_state", lambda flags: (calls.append(flags), True)[1]
    )

    inhibitor = _SleepInhibitor()
    worker_thread = threading.Thread(target=inhibitor.start)
    worker_thread.start()
    worker_thread.join()
    assert len(calls) == 1

    inhibitor.stop()  # 主執行緒：非設定者 → no-op，交給 worker 收尾
    assert len(calls) == 1
    assert inhibitor._es_thread_id is not None


def test_sleep_inhibitor_restarts_dead_process(monkeypatch) -> None:
    """caffeinate 自己死掉 → 下次 start 重新啟動。"""
    from video_translate.app import worker as worker_mod

    monkeypatch.setattr(worker_mod.sys, "platform", "darwin")

    class FakeProc:
        def __init__(self) -> None:
            self.alive = True
            self.terminated = False

        def poll(self):  # noqa: ANN202
            return None if self.alive else 1

        def terminate(self) -> None:
            self.terminated = True
            self.alive = False

        def wait(self, timeout=None):  # noqa: ANN001, ANN202
            return 0

    created: list[FakeProc] = []

    def fake_popen(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        proc = FakeProc()
        created.append(proc)
        return proc

    monkeypatch.setattr(worker_mod.subprocess, "Popen", fake_popen)
    inhibitor = _SleepInhibitor()
    inhibitor.start()
    assert len(created) == 1
    inhibitor.start()  # 還活著 → 冪等，不多開
    assert len(created) == 1
    created[0].alive = False  # 模擬 caffeinate 被殺
    inhibitor.start()  # 死掉 → 重啟
    assert len(created) == 2
    inhibitor.stop()
    assert created[1].terminated
    assert inhibitor._proc is None


# ---- GpuRuntimeDownloadWorker ----


def _run_gpu_worker(qapp, worker) -> tuple[list[tuple[int, str]], list[tuple[bool, str]]]:  # noqa: ANN001
    import time

    progress_events: list[tuple[int, str]] = []
    done_events: list[tuple[bool, str]] = []
    worker.progress.connect(lambda pct, text: progress_events.append((pct, text)))
    worker.done.connect(lambda ok, msg: done_events.append((ok, msg)))
    worker.start()
    try:
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and not done_events:
            qapp.processEvents()
            time.sleep(0.01)
    finally:
        worker.wait(3000)
    qapp.processEvents()
    return progress_events, done_events


def test_gpu_runtime_download_worker_success_and_throttle(qapp, monkeypatch, tmp_path) -> None:
    """下載成功：回報進度（相同百分比去重節流）並發射 done(True, ...)。"""
    from video_translate.app import worker as worker_mod

    monkeypatch.setattr(worker_mod.gpu_runtime, "has_runtime", lambda: False)

    def fake_download(on_progress=None, should_cancel=None, transport=None):  # noqa: ANN001, ANN202
        if on_progress is not None:
            on_progress(50 * (1 << 20), 100 * (1 << 20))  # 50%
            on_progress(50 * (1 << 20) + 1024, 100 * (1 << 20))  # 仍是 50% → 去重略過
            on_progress(100 * (1 << 20), 100 * (1 << 20))  # 100%
        return tmp_path / "runtime"

    monkeypatch.setattr(worker_mod.gpu_runtime, "download_runtime", fake_download)
    worker = worker_mod.GpuRuntimeDownloadWorker()
    progress_events, done_events = _run_gpu_worker(qapp, worker)

    assert [pct for pct, _ in progress_events] == [-1, 50, 100]
    assert "50%" in progress_events[1][1]
    assert done_events == [(True, "GPU 加速元件下載完成")]


def test_gpu_runtime_download_worker_cancelled(qapp, monkeypatch) -> None:
    """取消下載：should_cancel 變 True 丟 DownloadCancelled → done(False, '')。"""
    import threading

    from video_translate.app import worker as worker_mod
    from video_translate.core import model_store

    monkeypatch.setattr(worker_mod.gpu_runtime, "has_runtime", lambda: False)
    started = threading.Event()

    def fake_download(on_progress=None, should_cancel=None, transport=None):  # noqa: ANN001, ANN202
        started.set()
        while should_cancel is None or not should_cancel():
            threading.Event().wait(0.01)
        raise model_store.DownloadCancelled()

    monkeypatch.setattr(worker_mod.gpu_runtime, "download_runtime", fake_download)
    worker = worker_mod.GpuRuntimeDownloadWorker()
    done_events: list[tuple[bool, str]] = []
    worker.done.connect(lambda ok, msg: done_events.append((ok, msg)))
    worker.start()
    try:
        assert started.wait(timeout=5.0)
        worker.cancel()
        import time

        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and not done_events:
            qapp.processEvents()
            time.sleep(0.01)
    finally:
        worker.wait(3000)
    qapp.processEvents()

    assert done_events == [(False, "")]


def test_gpu_runtime_download_worker_error(qapp, monkeypatch) -> None:
    """下載失敗：DownloadError 轉為 done(False, 錯誤訊息)。"""
    from video_translate.app import worker as worker_mod
    from video_translate.core import model_store

    monkeypatch.setattr(worker_mod.gpu_runtime, "has_runtime", lambda: False)

    def fake_download(on_progress=None, should_cancel=None, transport=None):  # noqa: ANN001, ANN202
        raise model_store.DownloadError("網路中斷")

    monkeypatch.setattr(worker_mod.gpu_runtime, "download_runtime", fake_download)
    worker = worker_mod.GpuRuntimeDownloadWorker()
    _, done_events = _run_gpu_worker(qapp, worker)

    assert done_events == [(False, "下載 GPU 加速元件失敗：網路中斷")]


def test_gpu_runtime_download_worker_skips_when_already_present(qapp, monkeypatch) -> None:
    """元件已存在：不呼叫 download_runtime，直接 done(False, '')。"""
    from video_translate.app import worker as worker_mod

    monkeypatch.setattr(worker_mod.gpu_runtime, "has_runtime", lambda: True)
    called = False

    def fail_download(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        nonlocal called
        called = True
        raise AssertionError("不應下載已存在的元件")

    monkeypatch.setattr(worker_mod.gpu_runtime, "download_runtime", fail_download)
    worker = worker_mod.GpuRuntimeDownloadWorker()
    _, done_events = _run_gpu_worker(qapp, worker)

    assert not called
    assert done_events == [(False, "")]
