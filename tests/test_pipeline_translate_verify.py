"""pipeline 翻譯/校驗核心路徑與 fail-fast（假引擎，不碰網路與模型）。"""

from __future__ import annotations

from pathlib import Path

import pytest

from video_translate.core import pipeline
from video_translate.core.translator.base import TranslationEngine, TranslationError
from video_translate.core.types import EngineSettings, Job, Segment


def _segments(n: int) -> list[Segment]:
    return [Segment(start=float(i), end=float(i) + 1.0, text=f"line{i}") for i in range(n)]


class _RecordingEngine(TranslationEngine):
    """記錄每次呼叫的 (lines, context)，逐行回傳「譯<原文>」。"""

    name = "fake"

    def __init__(self) -> None:
        self.calls: list[tuple[list[str], str]] = []

    def translate_chunk(self, lines, *, source_lang, context="", glossary=None):
        self.calls.append((list(lines), context))
        return [f"譯{line}" for line in lines]


# ---- _translate：chunk 切分、context 傳遞、行數契約 ----


def test_translate_chunks_and_context() -> None:
    """85 句 → 40/40/5 三批；後批的 context 是前批最後 5 行譯文。"""
    segments = _segments(85)
    engine = _RecordingEngine()
    pipeline._translate(segments, "ja", engine, lambda *a: None, None)

    assert [len(lines) for lines, _ in engine.calls] == [40, 40, 5]
    assert engine.calls[0][1] == ""  # 第一批沒有前文
    first_batch = engine.calls[0][0]
    expected_context = "\n".join(f"譯{line}" for line in first_batch[-5:])
    assert engine.calls[1][1] == expected_context
    assert all(seg.translation == f"譯{seg.text}" for seg in segments)


def test_translate_rejects_line_count_violation() -> None:
    """引擎違約（行數不符）必須明確報錯，不得靜默截斷成錯位字幕。"""

    class _ShortEngine(TranslationEngine):
        name = "short"

        def translate_chunk(self, lines, *, source_lang, context="", glossary=None):
            return ["只有一行"]  # 少於輸入行數

    with pytest.raises(TranslationError, match="不符"):
        pipeline._translate(_segments(3), "ja", _ShortEngine(), lambda *a: None, None)


# ---- _verify：殘留簡體重翻與降級 ----


def test_verify_retranslates_residual_simplified(monkeypatch) -> None:
    from video_translate.core import zh_tw

    # 假繁中層：標記 BAD 的字串視為殘留簡體，轉換為恆等
    monkeypatch.setattr(zh_tw, "to_zh_tw", lambda t: t)
    monkeypatch.setattr(zh_tw, "contains_simplified", lambda t: "BAD" in t)

    segments = _segments(2)
    segments[0].translation = "BAD 译文"
    segments[1].translation = "正常譯文"
    engine = _RecordingEngine()
    pipeline._verify(segments, "ja", engine, lambda *a: None, None)

    assert engine.calls == [(["line0"], "")]  # 只重翻殘留簡體那句（用原文）
    assert segments[0].translation == "譯line0"
    assert segments[1].translation == "正常譯文"


def test_verify_degrades_when_retry_fails(monkeypatch) -> None:
    """重翻失敗不能賠掉整批成果：降級保留機械轉換結果、不拋例外。"""
    from video_translate.core import zh_tw

    monkeypatch.setattr(zh_tw, "to_zh_tw", lambda t: t.replace("坏", "壞"))
    monkeypatch.setattr(zh_tw, "contains_simplified", lambda t: "壞" in t)

    class _BrokenEngine(TranslationEngine):
        name = "broken"

        def translate_chunk(self, lines, *, source_lang, context="", glossary=None):
            raise TranslationError("API 斷線")

    segments = _segments(1)
    segments[0].translation = "坏字"
    progress: list[tuple] = []
    pipeline._verify(
        segments, "ja", _BrokenEngine(), lambda *a: progress.append(a), None
    )

    assert segments[0].translation == "壞字"  # to_zh_tw 的結果照樣落盤
    assert progress  # 校驗流程走完，進度照報


# ---- _fail_fast：開工前的快速檢查 ----


def test_run_fails_fast_on_missing_video(tmp_path, monkeypatch) -> None:
    """影片不存在：不載模型、不建引擎，直接報找不到檔案。"""
    from video_translate.core import asr

    monkeypatch.setattr(
        asr, "transcribe", lambda *a, **k: pytest.fail("不應執行 ASR")
    )
    job = Job(video_path=tmp_path / "nope.mp4", source_lang="ja", engine="claude")
    with pytest.raises(FileNotFoundError, match="找不到影片檔"):
        pipeline.run(job, EngineSettings(), lambda *a: None)


def test_run_fails_fast_on_unhealthy_engine(tmp_path, monkeypatch) -> None:
    """引擎健檢失敗（如沒 API key）：昂貴的 ASR 開跑前就要爆。"""
    from video_translate.core import asr

    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(
        asr, "transcribe", lambda *a, **k: pytest.fail("不應執行 ASR")
    )
    video = tmp_path / "a.mp4"
    video.write_bytes(b"x")
    job = Job(video_path=video, source_lang="ja", engine="claude")
    with pytest.raises(TranslationError, match="API key"):
        pipeline.run(job, EngineSettings(claude_api_key=None), lambda *a: None)


def test_fail_fast_skips_engine_for_chinese_source(tmp_path) -> None:
    """中文影片不需要翻譯引擎：引擎沒設好也不得擋。"""
    video = tmp_path / "a.mp4"
    video.write_bytes(b"x")
    job = Job(video_path=video, source_lang="zh", engine="claude")
    pipeline._fail_fast(job, EngineSettings(claude_api_key=None))  # 不拋例外即通過


def test_fail_fast_allows_embedded_pending_download(tmp_path, monkeypatch) -> None:
    """embedded 模型缺失屬可自動補救：不算健檢失敗（管線會帶進度下載）。"""
    from video_translate.core import model_store

    monkeypatch.setattr(model_store, "has_gguf", lambda filename: False)
    video = tmp_path / "a.mp4"
    video.write_bytes(b"x")
    job = Job(video_path=video, source_lang="ja", engine="embedded")
    pipeline._fail_fast(job, EngineSettings())  # 不拋例外即通過
