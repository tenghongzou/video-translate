"""管線總指揮：transcribe → segment → translate → verify → write。

音訊解碼由 faster-whisper 內建的 PyAV 直接處理（影片檔進、16kHz 波形出），
不需要外部 ffmpeg；只有燒錄字幕（burn.py）需要系統 ffmpeg。
"""

from __future__ import annotations

from pathlib import Path

from . import asr, asr_cache, model_store, segmenter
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
    from .translator.base import TranslationError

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
        # base.py 的契約：行數必須相等。違約的引擎不能靜默截斷成錯位字幕
        if len(translations) != len(chunk):
            raise TranslationError(
                f"翻譯引擎回傳 {len(translations)} 行，與輸入 {len(chunk)} 行不符"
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
    from .translator.base import TranslationError
    from .zh_tw import contains_simplified, to_zh_tw

    total = len(segments)
    for i, seg in enumerate(segments, start=1):
        _check_cancel(should_cancel)
        text = to_zh_tw(seg.translation or seg.text)
        if contains_simplified(text):
            # 殘留簡體：單句重翻一次，最後仍以 to_zh_tw 結果落盤
            try:
                retry = engine.translate_chunk(
                    [seg.text], source_lang=source_lang, glossary=glossary
                )
                text = to_zh_tw(retry[0])
            except TranslationError:
                # 校驗是品質加分項：此時整批翻譯已完成，重翻的暫時性失敗
                # （API 斷線、額度）不能賠掉全部成果，降級保留機械轉換結果
                pass
        seg.translation = text
        on_progress("verify", i, total, text)


def _fail_fast(job: Job, settings: EngineSettings) -> None:
    """開工前的快速檢查：避免數十分鐘的辨識跑完才發現必然失敗。

    中文影片不需要翻譯引擎；auto 也先驗引擎——引擎壞掉時「辨識完才爆」的
    代價，遠大於「中文影片＋引擎沒設好」這種罕見組合被誤擋的代價。
    """
    from .translator import create_engine
    from .translator.base import TranslationError

    if not job.video_path.is_file():
        raise FileNotFoundError(f"找不到影片檔：{job.video_path}")
    if is_chinese(job.source_lang):
        return
    if job.engine == "embedded" and not model_store.has_gguf(settings.embedded_filename):
        # 模型缺失由管線自動下載，不算失敗（health_check 此時必然報缺模型），
        # 但 llama-cpp 不可用時要先擋，別讓使用者白下載 4.3 GB
        from .translator.embedded import _llama_cpp_available

        if not _llama_cpp_available():
            raise TranslationError("內置引擎不可用：llama-cpp-python 未安裝")
        return
    engine = create_engine(job.engine, settings)
    try:
        ok, message = engine.health_check()
    finally:
        engine.close()
    if not ok:
        raise TranslationError(message)


def _ensure_embedded_model(
    settings: EngineSettings,
    on_progress: ProgressCallback,
    should_cancel: CancelCheck | None,
) -> None:
    """內置引擎模型缺失時先帶進度下載，避免翻譯階段無聲卡在引擎內部。

    download_gguf 的 on_progress 回呼很密（每個 chunk 一次），
    此處以訊息去重（整數百分比）後才 emit，避免灌爆 UI 事件佇列。
    """
    if model_store.has_gguf(settings.embedded_filename):
        return
    on_progress("translate", 0, 0, "下載翻譯模型（4.3 GB，首次使用）…")
    last = ""

    def _report(done: int, total: int | None) -> None:
        nonlocal last
        msg = f"下載翻譯模型 {done * 100 // total}%…" if total else "下載翻譯模型…"
        if msg != last:
            last = msg
            on_progress("translate", 0, 0, msg)

    try:
        model_store.download_gguf(
            settings.embedded_repo,
            settings.embedded_filename,
            on_progress=_report,
            should_cancel=should_cancel,
        )
    except model_store.DownloadCancelled as exc:
        raise JobCancelled() from exc
    # DownloadError 不攔：讓它往上冒，worker 會顯示錯誤訊息


def run(
    job: Job,
    settings: EngineSettings,
    on_progress: ProgressCallback,
    should_cancel: CancelCheck | None = None,
) -> Path:
    """執行完整管線，回傳輸出字幕路徑。"""
    from .translator import create_engine

    _fail_fast(job, settings)

    # ⓪ 術語表（可選）
    glossary = load_glossary(job.glossary_path) if job.glossary_path is not None else None
    if glossary and job.engine in ("embedded", "local"):
        # 逐段翻譯模型（Hunyuan-MT）不吃術語表：明講而不是無聲失效
        on_progress("transcribe", 0, 0, "注意：內置／自訂引擎不使用術語表，術語表將被忽略")

    # ① 語音辨識（PyAV 直接解碼影片，不經 wav 中繼檔）。
    # 辨識結果有快取：翻譯失敗重試時直接續跑翻譯，不重付數十分鐘的辨識
    cached = asr_cache.load(job.video_path, settings.whisper_model, job.source_lang)
    if cached is not None:
        segments, detected_lang = cached
        on_progress("transcribe", 1, 1, "使用先前的辨識結果，直接從翻譯階段續跑")
    else:
        detail = (
            "載入模型…"
            if asr.is_whisper_cached(settings.whisper_model)
            else "首次使用需下載語音辨識模型（可能需要數分鐘）…"
        )
        on_progress("transcribe", 0, 0, detail)
        segments, detected_lang = asr.transcribe(
            job.video_path, job.source_lang, settings, on_progress, should_cancel
        )
        asr_cache.save(
            job.video_path, settings.whisper_model, job.source_lang, segments, detected_lang
        )

    # ② 分段整理
    segments = segmenter.prepare(segments)

    # ③④ 翻譯＋繁中保證（中文影片免翻譯，直接轉台灣繁體）
    source_lang = detected_lang if job.source_lang == "auto" else job.source_lang
    if is_chinese(source_lang):
        on_progress("translate", len(segments), len(segments), "中文影片，略過翻譯")
        on_progress("verify", 0, len(segments), "")
        _passthrough_zh(segments, on_progress, should_cancel)
    else:
        if job.engine == "embedded":
            _ensure_embedded_model(settings, on_progress, should_cancel)
        engine = create_engine(job.engine, settings)
        try:
            on_progress("translate", 0, len(segments), "準備翻譯…")
            _translate(segments, source_lang, engine, on_progress, should_cancel, glossary)

            on_progress("verify", 0, len(segments), "")
            _verify(segments, source_lang, engine, on_progress, should_cancel, glossary)
        finally:
            engine.close()

    # ⑤ 輸出字幕（依副檔名選擇 writer）
    out = job.resolved_output_path()
    writer = write_vtt if out.suffix == ".vtt" else write_srt
    on_progress("write", 0, 1, str(out))
    writer(segments, out, bilingual=job.bilingual)
    on_progress("write", 1, 1, str(out))

    # ⑥ 燒錄字幕（可選；此步需要系統 ffmpeg）
    if job.burn_in:
        reason = burn_skip_reason(out)
        if reason is not None:
            on_progress("burn", 1, 1, reason)
        else:
            _check_cancel(should_cancel)
            burned = job.video_path.with_name(job.video_path.stem + ".zh-TW.mp4")
            on_progress("burn", 0, 1, str(burned))
            burn_subtitles(job.video_path, out, burned, on_progress, should_cancel)
            on_progress("burn", 1, 1, str(burned))
    return out
