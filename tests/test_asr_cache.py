"""core.asr_cache：ASR 結果快取（重試不重付數十分鐘的辨識成本）。"""

from __future__ import annotations

import os
import time

import pytest

from video_translate.core import asr_cache
from video_translate.core.types import Segment


@pytest.fixture(autouse=True)
def _tmp_cache_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(asr_cache, "cache_dir", lambda: tmp_path / "asr")
    return tmp_path / "asr"


@pytest.fixture()
def video(tmp_path):
    p = tmp_path / "a.mp4"
    p.write_bytes(b"video-bytes")
    return p


_SEGMENTS = [
    Segment(start=0.0, end=1.5, text="こんにちは"),
    Segment(start=2.0, end=3.0, text="世界"),
]


def test_roundtrip(video):
    assert asr_cache.load(video, "large-v3", "auto") is None
    asr_cache.save(video, "large-v3", "auto", _SEGMENTS, "ja")
    loaded = asr_cache.load(video, "large-v3", "auto")
    assert loaded is not None
    segments, detected = loaded
    assert detected == "ja"
    assert [(s.start, s.end, s.text) for s in segments] == [
        (0.0, 1.5, "こんにちは"),
        (2.0, 3.0, "世界"),
    ]
    # 每次 load 都是新物件：後續翻譯寫入 translation 不污染快取
    assert segments[0].translation is None


def test_miss_when_model_or_lang_differs(video):
    asr_cache.save(video, "large-v3", "auto", _SEGMENTS, "ja")
    assert asr_cache.load(video, "medium", "auto") is None
    assert asr_cache.load(video, "large-v3", "ja") is None


def test_miss_when_file_modified(video):
    asr_cache.save(video, "large-v3", "auto", _SEGMENTS, "ja")
    video.write_bytes(b"different-bytes!")  # 大小/mtime 變了 → 鍵不同
    assert asr_cache.load(video, "large-v3", "auto") is None


def test_missing_video_is_noop(tmp_path):
    gone = tmp_path / "gone.mp4"
    asr_cache.save(gone, "large-v3", "auto", _SEGMENTS, "ja")  # 不炸
    assert asr_cache.load(gone, "large-v3", "auto") is None


def test_clear_removes_all_and_reports_count(video, _tmp_cache_dir):
    asr_cache.save(video, "large-v3", "auto", _SEGMENTS, "ja")
    asr_cache.save(video, "large-v3", "ja", _SEGMENTS, "ja")
    assert asr_cache.clear() == 2
    assert asr_cache.load(video, "large-v3", "auto") is None
    assert asr_cache.clear() == 0  # 再清一次：沒東西可刪


def test_clear_tolerates_missing_dir(_tmp_cache_dir):
    assert asr_cache.clear() == 0  # 快取目錄從未建立


def test_old_version_cache_is_miss(video, _tmp_cache_dir, monkeypatch):
    """版本欄位不符（舊版/未來版格式）→ 視為未命中，重新辨識。"""
    asr_cache.save(video, "large-v3", "auto", _SEGMENTS, "ja")
    monkeypatch.setattr(asr_cache, "_FORMAT_VERSION", 999)
    assert asr_cache.load(video, "large-v3", "auto") is None


def test_corrupt_cache_is_miss(video, _tmp_cache_dir):
    asr_cache.save(video, "large-v3", "auto", _SEGMENTS, "ja")
    for f in _tmp_cache_dir.glob("*.json"):
        f.write_text("not json", encoding="utf-8")
    assert asr_cache.load(video, "large-v3", "auto") is None


def test_prune_keeps_recent(video, _tmp_cache_dir, monkeypatch):
    monkeypatch.setattr(asr_cache, "_MAX_ENTRIES", 3)
    for i in range(5):
        asr_cache.save(video, f"model-{i}", "auto", _SEGMENTS, "ja")
        # mtime 解析度保險
        now = time.time() + i
        for f in _tmp_cache_dir.glob("*.json"):
            pass
        os.utime(sorted(_tmp_cache_dir.glob("*.json"))[-1], (now, now))
    assert len(list(_tmp_cache_dir.glob("*.json"))) == 3


def test_pipeline_run_uses_cache(tmp_path, monkeypatch):
    """pipeline.run 第二次跑同支影片：不再呼叫 asr.transcribe。"""
    from video_translate.core import asr, pipeline
    from video_translate.core.types import EngineSettings, Job

    video = tmp_path / "b.mp4"
    video.write_bytes(b"v")
    calls: list[int] = []

    def fake_transcribe(media, lang, settings, on_progress, should_cancel=None):
        calls.append(1)
        return [Segment(start=0.0, end=1.0, text="简体字幕")], "zh"

    monkeypatch.setattr(asr, "transcribe", fake_transcribe)
    job = Job(video_path=video, source_lang="zh", output_path=tmp_path / "b.zh-TW.srt")
    progress: list[tuple] = []
    out1 = pipeline.run(job, EngineSettings(), lambda *a: progress.append(a))
    out2 = pipeline.run(job, EngineSettings(), lambda *a: progress.append(a))

    assert calls == [1]  # 第二次吃快取
    assert "簡體字幕" in out2.read_text(encoding="utf-8")
    assert any("先前的辨識結果" in str(p[3]) for p in progress if len(p) > 3)
    assert out1 == out2
