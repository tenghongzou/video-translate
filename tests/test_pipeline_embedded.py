"""pipeline 於翻譯前確保 embedded 模型與 GPU 加速元件就緒，以及 fail-fast 檢查。"""

from __future__ import annotations

import logging
import sys

import pytest

from video_translate.core import gpu_runtime, model_store, pipeline
from video_translate.core.pipeline import (
    _ensure_embedded_gpu_runtime,
    _ensure_embedded_model,
    _fail_fast,
)
from video_translate.core.translator.base import TranslationError
from video_translate.core.types import EngineSettings, Job, JobCancelled


@pytest.fixture
def settings() -> EngineSettings:
    return EngineSettings(embedded_repo="org/repo", embedded_filename="model.gguf")


def test_skips_when_model_present(settings, monkeypatch):
    """模型已在本機：不下載、不發任何進度。"""
    monkeypatch.setattr(model_store, "has_gguf", lambda filename: True)
    monkeypatch.setattr(
        model_store,
        "download_gguf",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("不該呼叫下載")),
    )
    progress: list[tuple] = []
    _ensure_embedded_model(settings, lambda *args: progress.append(args), None)
    assert progress == []


def test_downloads_with_deduped_percent_progress(settings, monkeypatch):
    """模型缺失：先發首次使用文案，回呼以整數百分比去重後 emit。"""
    monkeypatch.setattr(model_store, "has_gguf", lambda filename: False)
    captured: dict = {}

    def fake_download(repo, filename, on_progress=None, should_cancel=None):
        captured["repo"] = repo
        captured["filename"] = filename
        captured["should_cancel"] = should_cancel
        # 模擬密集回呼：10%、10%（重複）、10%（重複）、20%、total 未知
        for done, total in [(100, 1000), (105, 1000), (109, 1000), (200, 1000), (500, None)]:
            on_progress(done, total)

    monkeypatch.setattr(model_store, "download_gguf", fake_download)
    progress: list[tuple] = []
    cancel = lambda: False  # noqa: E731
    _ensure_embedded_model(settings, lambda *args: progress.append(args), cancel)

    assert captured["repo"] == "org/repo"
    assert captured["filename"] == "model.gguf"
    assert captured["should_cancel"] is cancel
    details = [detail for _, _, _, detail in progress]
    assert details == [
        "下載翻譯模型（4.3 GB，首次使用）…",
        "下載翻譯模型 10%…",
        "下載翻譯模型 20%…",
        "下載翻譯模型…",
    ]
    assert all(stage == "translate" for stage, _, _, _ in progress)


def test_download_cancelled_becomes_job_cancelled(settings, monkeypatch):
    monkeypatch.setattr(model_store, "has_gguf", lambda filename: False)
    monkeypatch.setattr(
        model_store,
        "download_gguf",
        lambda *a, **k: (_ for _ in ()).throw(model_store.DownloadCancelled()),
    )
    with pytest.raises(JobCancelled):
        _ensure_embedded_model(settings, lambda *args: None, lambda: True)


def test_download_error_propagates(settings, monkeypatch):
    """DownloadError 不攔截，往上冒由 worker 顯示。"""
    monkeypatch.setattr(model_store, "has_gguf", lambda filename: False)
    monkeypatch.setattr(
        model_store,
        "download_gguf",
        lambda *a, **k: (_ for _ in ()).throw(model_store.DownloadError("網路爛掉")),
    )
    with pytest.raises(model_store.DownloadError):
        _ensure_embedded_model(settings, lambda *args: None, None)


# ---- GPU 加速元件自動下載 ----


def test_gpu_runtime_skips_when_not_needed(settings, monkeypatch):
    monkeypatch.setattr(gpu_runtime, "runtime_needed", lambda: False)
    monkeypatch.setattr(
        gpu_runtime,
        "download_runtime",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("不該呼叫下載")),
    )
    progress: list[tuple] = []
    _ensure_embedded_gpu_runtime(settings, lambda *args: progress.append(args), None)
    assert progress == []


def test_gpu_runtime_skips_when_embedded_gpu_disabled(settings, monkeypatch):
    settings.embedded_gpu = False
    monkeypatch.setattr(gpu_runtime, "runtime_needed", lambda: True)
    monkeypatch.setattr(
        gpu_runtime,
        "download_runtime",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("embedded_gpu=False 不該下載")),
    )
    progress: list[tuple] = []
    _ensure_embedded_gpu_runtime(settings, lambda *args: progress.append(args), None)
    assert progress == []


def test_gpu_runtime_downloads_with_deduped_progress(settings, monkeypatch):
    """需要 GPU 元件時：帶大小預估文案並以整數百分比去重回報進度。"""
    monkeypatch.setattr(gpu_runtime, "runtime_needed", lambda: True)
    captured: dict = {}

    def fake_download(on_progress=None, should_cancel=None):
        captured["should_cancel"] = should_cancel
        for done, total in [(420, 1000), (425, 1000), (800, 1000), (900, None)]:
            on_progress(done, total)

    monkeypatch.setattr(gpu_runtime, "download_runtime", fake_download)
    progress: list[tuple] = []
    cancel = lambda: False  # noqa: E731
    _ensure_embedded_gpu_runtime(settings, lambda *args: progress.append(args), cancel)

    assert captured["should_cancel"] is cancel
    details = [detail for _, _, _, detail in progress]
    assert details == [
        "下載 GPU 加速元件（731 MB，首次使用）…",
        "下載 GPU 加速元件 42%…",
        "下載 GPU 加速元件 80%…",
        "下載 GPU 加速元件…",
    ]
    assert all(stage == "translate" for stage, _, _, _ in progress)


def test_gpu_runtime_cancelled_becomes_job_cancelled(settings, monkeypatch):
    monkeypatch.setattr(gpu_runtime, "runtime_needed", lambda: True)
    monkeypatch.setattr(
        gpu_runtime,
        "download_runtime",
        lambda *a, **k: (_ for _ in ()).throw(model_store.DownloadCancelled()),
    )
    with pytest.raises(JobCancelled):
        _ensure_embedded_gpu_runtime(settings, lambda *args: None, lambda: True)


def test_gpu_runtime_download_error_continues_with_cpu(settings, monkeypatch, caplog):
    """GPU 元件下載失敗不擋流程：記警告並用 on_progress 通知改以 CPU 繼續。"""
    monkeypatch.setattr(gpu_runtime, "runtime_needed", lambda: True)
    monkeypatch.setattr(
        gpu_runtime,
        "download_runtime",
        lambda *a, **k: (_ for _ in ()).throw(model_store.DownloadError("GitHub 連線逾時")),
    )
    progress: list[tuple] = []
    with caplog.at_level(logging.WARNING, logger=pipeline.__name__):
        _ensure_embedded_gpu_runtime(settings, lambda *args: progress.append(args), None)

    assert any("GitHub 連線逾時" in rec.message for rec in caplog.records)
    details = [detail for _, _, _, detail in progress]
    assert any("CPU" in d and "GitHub 連線逾時" in d for d in details)


# ---- _fail_fast：GPU 可用／待下載時不要求 llama-cpp-python ----


@pytest.mark.parametrize(
    ("gpu_avail", "rt_needed"),
    [(True, False), (False, True)],
)
def test_fail_fast_allows_missing_llama_cpp_when_gpu_possible(
    tmp_path, monkeypatch, gpu_avail, rt_needed
):
    video = tmp_path / "a.mp4"
    video.write_bytes(b"x")
    monkeypatch.setitem(sys.modules, "llama_cpp", None)
    monkeypatch.setattr(model_store, "has_gguf", lambda filename: False)
    monkeypatch.setattr(gpu_runtime, "gpu_available", lambda: gpu_avail)
    monkeypatch.setattr(gpu_runtime, "runtime_needed", lambda: rt_needed)

    job = Job(video_path=video, source_lang="ja", engine="embedded")
    _fail_fast(job, EngineSettings(embedded_gpu=True))


def test_fail_fast_allows_missing_llama_cpp_when_gguf_present_and_runtime_needed(
    tmp_path, monkeypatch
):
    video = tmp_path / "a.mp4"
    video.write_bytes(b"x")
    monkeypatch.setitem(sys.modules, "llama_cpp", None)
    monkeypatch.setattr(model_store, "has_gguf", lambda filename: True)
    monkeypatch.setattr(gpu_runtime, "gpu_available", lambda: False)
    monkeypatch.setattr(gpu_runtime, "runtime_needed", lambda: True)

    job = Job(video_path=video, source_lang="ja", engine="embedded")
    _fail_fast(job, EngineSettings(embedded_gpu=True))


def test_fail_fast_blocks_missing_llama_cpp_when_gpu_disabled_or_absent(tmp_path, monkeypatch):
    video = tmp_path / "a.mp4"
    video.write_bytes(b"x")
    monkeypatch.setitem(sys.modules, "llama_cpp", None)
    monkeypatch.setattr(model_store, "has_gguf", lambda filename: False)
    monkeypatch.setattr(gpu_runtime, "gpu_available", lambda: True)
    monkeypatch.setattr(gpu_runtime, "runtime_needed", lambda: False)

    job = Job(video_path=video, source_lang="ja", engine="embedded")
    # embedded_gpu=False → 即使 GPU 存在也必須檢查 llama-cpp-python
    with pytest.raises(TranslationError, match="llama-cpp-python"):
        _fail_fast(job, EngineSettings(embedded_gpu=False))

    # 無 NVIDIA GPU → 同樣要檢查 llama-cpp-python
    monkeypatch.setattr(gpu_runtime, "gpu_available", lambda: False)
    with pytest.raises(TranslationError, match="llama-cpp-python"):
        _fail_fast(job, EngineSettings(embedded_gpu=True))


def test_run_triggers_gpu_runtime_download_and_continues_on_download_error(
    tmp_path, monkeypatch
):
    """pipeline.run 走 embedded 時會呼叫 GPU 元件下載，下載失敗不擋翻譯與輸出。"""
    from video_translate.core import asr_cache, segmenter, translator
    from video_translate.core.translator.base import TranslationEngine
    from video_translate.core.types import Segment

    video = tmp_path / "demo.mp4"
    video.write_bytes(b"mp4")

    monkeypatch.setattr(model_store, "has_gguf", lambda filename: True)
    monkeypatch.setattr(gpu_runtime, "gpu_available", lambda: False)
    monkeypatch.setattr(gpu_runtime, "runtime_needed", lambda: True)
    download_calls = 0

    def failing_download(on_progress=None, should_cancel=None):
        nonlocal download_calls
        download_calls += 1
        raise model_store.DownloadError("離線")

    monkeypatch.setattr(gpu_runtime, "download_runtime", failing_download)
    monkeypatch.setattr(
        asr_cache,
        "load",
        lambda *a, **k: ([Segment(0.0, 1.0, "hello")], "en"),
    )
    monkeypatch.setattr(segmenter, "prepare", lambda segs: segs)

    class _FakeEmbedded(TranslationEngine):
        name = "embedded"

        def translate_chunk(self, lines, *, source_lang, context="", glossary=None):
            return ["你好" for _ in lines]

    monkeypatch.setattr(translator, "create_engine", lambda name, s: _FakeEmbedded())

    progress: list[tuple] = []
    job = Job(video_path=video, source_lang="en", engine="embedded")
    out = pipeline.run(job, EngineSettings(embedded_gpu=True), lambda *a: progress.append(a))

    assert download_calls == 1
    assert out.is_file()
    assert "你好" in out.read_text(encoding="utf-8")
    assert any("CPU" in detail for _, _, _, detail in progress)
