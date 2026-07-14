"""管線總指揮：extract → transcribe → segment → translate → verify → write。"""

from __future__ import annotations

import tempfile
from pathlib import Path

from . import asr, segmenter
from .audio import extract_audio
from .burn import burn_skip_reason, burn_subtitles
from .glossary import load_glossary
from .subtitle import write_srt, write_vtt
from .types import CancelCheck, EngineSettings, Job, JobCancelled, ProgressCallback, Segment

CHUNK_SIZE = 40
CONTEXT_LINES = 5


def is_chinese(lang: str) -> bool:
    """來源語言是否為中文（whisper 可能回 zh / yue，帶區域碼一律視為中文）。"""
    return lang.startswith("zh") or lang == "yue"


def _check_cancel(should_cancel: CancelCheck | None) -> None:
    if should_cancel is not None and should_cancel():
        raise JobCancelled()


def _translate(
    segments: list[Segment],
    source_lang: str,
    engine,
    on_progress: ProgressCallback,
    should_cancel: CancelCheck | None,
    glossary: dict[str, str] | None = None,
) -> None:
    total = len(segments)
    context = ""
    for offset in range(0, total, CHUNK_SIZE):
        _check_cancel(should_cancel)
        chunk = segments[offset : offset + CHUNK_SIZE]
        translations = engine.translate_chunk(
            [seg.text for seg in chunk],
            source_lang=source_lang,
            context=context,
            glossary=glossary,
        )
        for seg, translation in zip(chunk, translations):
            seg.translation = translation
        context = "\n".join(translations[-CONTEXT_LINES:])
        done = min(offset + CHUNK_SIZE, total)
        on_progress("translate", done, total, translations[-1] if translations else "")


def _passthrough_zh(
    segments: list[Segment],
    on_progress: ProgressCallback,
    should_cancel: CancelCheck | None,
) -> None:
    """中文影片免翻譯：原文轉台灣繁體後直接作為字幕內容。"""
    from .zh_tw import to_zh_tw

    total = len(segments)
    for i, seg in enumerate(segments, start=1):
        _check_cancel(should_cancel)
        seg.translation = to_zh_tw(seg.text)
        on_progress("verify", i, total, seg.translation)


def _verify(
    segments: list[Segment],
    source_lang: str,
    engine,
    on_progress: ProgressCallback,
    should_cancel: CancelCheck | None,
    glossary: dict[str, str] | None = None,
) -> None:
    from .zh_tw import contains_simplified, to_zh_tw

    total = len(segments)
    for i, seg in enumerate(segments, start=1):
        _check_cancel(should_cancel)
        text = to_zh_tw(seg.translation or seg.text)
        if contains_simplified(text):
            # 殘留簡體：單句重翻一次，最後仍以 to_zh_tw 結果落盤
            retry = engine.translate_chunk(
                [seg.text], source_lang=source_lang, glossary=glossary
            )
            text = to_zh_tw(retry[0])
        seg.translation = text
        on_progress("verify", i, total, text)


def run(
    job: Job,
    settings: EngineSettings,
    on_progress: ProgressCallback,
    should_cancel: CancelCheck | None = None,
) -> Path:
    """執行完整管線，回傳輸出字幕路徑。"""
    from .translator import create_engine

    # ⓪ 術語表（可選）
    glossary = load_glossary(job.glossary_path) if job.glossary_path is not None else None

    # ① 抽取音訊
    with tempfile.TemporaryDirectory(prefix="video-translate-") as tmp:
        wav = Path(tmp) / "audio.wav"
        on_progress("extract", 0, 1, job.video_path.name)
        extract_audio(job.video_path, wav)
        on_progress("extract", 1, 1, str(wav))
        _check_cancel(should_cancel)

        # ② 語音辨識
        on_progress("transcribe", 0, 0, "載入模型…")
        segments, detected_lang = asr.transcribe(
            wav, job.source_lang, settings, on_progress, should_cancel
        )

    # ③ 分段整理
    segments = segmenter.prepare(segments)

    # ④⑤ 翻譯＋繁中保證（中文影片免翻譯，直接轉台灣繁體）
    source_lang = detected_lang if job.source_lang == "auto" else job.source_lang
    if is_chinese(source_lang):
        on_progress("translate", len(segments), len(segments), "中文影片，略過翻譯")
        on_progress("verify", 0, len(segments), "")
        _passthrough_zh(segments, on_progress, should_cancel)
    else:
        engine = create_engine(job.engine, settings)
        on_progress("translate", 0, len(segments), f"engine={job.engine}")
        _translate(segments, source_lang, engine, on_progress, should_cancel, glossary)

        on_progress("verify", 0, len(segments), "")
        _verify(segments, source_lang, engine, on_progress, should_cancel, glossary)

    # ⑥ 輸出字幕（依副檔名選擇 writer）
    out = job.resolved_output_path()
    writer = write_vtt if out.suffix == ".vtt" else write_srt
    on_progress("write", 0, 1, str(out))
    writer(segments, out, bilingual=job.bilingual)
    on_progress("write", 1, 1, str(out))

    # ⑦ 燒錄字幕（可選；回傳值維持字幕路徑）
    if job.burn_in:
        reason = burn_skip_reason(out)
        if reason is not None:
            on_progress("burn", 1, 1, reason)
        else:
            _check_cancel(should_cancel)
            burned = job.video_path.with_name(job.video_path.stem + ".zh-TW.mp4")
            on_progress("burn", 0, 1, str(burned))
            burn_subtitles(job.video_path, out, burned, on_progress)
            on_progress("burn", 1, 1, str(burned))
    return out
