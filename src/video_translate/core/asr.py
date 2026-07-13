"""faster-whisper 語音辨識。"""

from __future__ import annotations

from pathlib import Path

from .types import CancelCheck, EngineSettings, JobCancelled, ProgressCallback, Segment


def _model_dir() -> str:
    from platformdirs import user_data_dir

    return str(Path(user_data_dir("VideoTranslate")) / "models")


def transcribe(
    wav: Path,
    source_lang: str,
    settings: EngineSettings,
    on_progress: ProgressCallback,
    should_cancel: CancelCheck | None = None,
) -> tuple[list[Segment], str]:
    """辨識音檔，回傳 (segments, 偵測到的語言碼)。

    source_lang == "auto" 時交由 whisper 自動偵測。
    """
    # lazy import：避免測試環境載入模型
    from faster_whisper import WhisperModel

    model = WhisperModel(
        settings.whisper_model,
        device="auto",
        compute_type="auto",
        download_root=_model_dir(),
    )
    language = None if source_lang == "auto" else source_lang
    raw_segments, info = model.transcribe(str(wav), language=language, vad_filter=True)

    duration = int(info.duration)
    segments: list[Segment] = []
    for seg in raw_segments:
        if should_cancel is not None and should_cancel():
            raise JobCancelled()
        segments.append(Segment(start=seg.start, end=seg.end, text=seg.text))
        on_progress("transcribe", int(seg.end), duration, seg.text)
    return segments, info.language
