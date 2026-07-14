"""pipeline 於翻譯前確保 embedded 模型就緒（帶進度、去重、可取消）。"""

from __future__ import annotations

import pytest

from video_translate.core import model_store
from video_translate.core.pipeline import _ensure_embedded_model
from video_translate.core.types import EngineSettings, JobCancelled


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
