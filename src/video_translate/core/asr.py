"""faster-whisper 語音辨識。

長音檔一律分塊辨識：Silero VAD 的內部狀態在長段非語音（音樂、環境音）後
會漂移，之後連真的語音都判成非語音（實測 2 小時影片只剩 5 句）；
分塊讓 VAD 狀態每塊重置，時間戳再平移回全片座標。
"""

from __future__ import annotations

from pathlib import Path

from .types import CancelCheck, EngineSettings, JobCancelled, ProgressCallback, Segment

_SAMPLE_RATE = 16000
_CHUNK_SECONDS = 600  # 10 分鐘一塊（20 分鐘以內實測無漂移）


def _model_dir() -> str:
    from platformdirs import user_data_dir

    return str(Path(user_data_dir("VideoTranslate")) / "models")


def _hf_cache_exists(model_name: str) -> bool:
    """舊版 HF 快取是否存在（faster-whisper 自行下載的 layout）。

    model_name 含 "/" 視為完整 repo id（org/name），否則為
    faster-whisper 的短名（如 "large-v3"），對應官方 repo
    Systran/faster-whisper-{model_name}。HF 快取目錄命名規則為
    models--{org}--{name}，目錄存在且非空即視為已快取。
    """
    repo_id = model_name if "/" in model_name else f"Systran/faster-whisper-{model_name}"
    repo_dir = Path(_model_dir()) / ("models--" + repo_id.replace("/", "--"))
    return repo_dir.is_dir() and any(repo_dir.iterdir())


def is_whisper_cached(model_name: str) -> bool:
    """whisper 模型是否已在本機（舊版 HF 快取或 model_store 自管目錄）。"""
    from . import model_store

    return _hf_cache_exists(model_name) or model_store.has_whisper(model_name)


def _resolve_model(
    model_name: str,
    on_progress: ProgressCallback,
    should_cancel: CancelCheck | None,
) -> str:
    """回傳可餵給 WhisperModel 的模型參照；必要時先下載。

    舊使用者的 HF 快取直接沿用；否則走 model_store 的可取消、可續傳
    下載器（含檔案鎖，與 GUI 背景預下載同時進行也只會有一方實際下載），
    以 bytes 進度誠實回報，取代過去「進度條卡 0% 的假死」。
    """
    from . import model_store

    if _hf_cache_exists(model_name):
        return model_name  # faster-whisper 自己會讀 HF 快取
    if model_store.has_whisper(model_name):
        return str(model_store.whisper_dir(model_name))

    on_progress("transcribe", 0, 0, f"下載語音辨識模型 {model_name}…")

    def download_progress(filename: str, done: int, total: int | None) -> None:
        on_progress("transcribe", done, total or 0, f"下載語音辨識模型（{filename}）")

    try:
        path = model_store.download_whisper(
            model_name, on_progress=download_progress, should_cancel=should_cancel
        )
    except model_store.DownloadCancelled as exc:
        raise JobCancelled() from exc
    except model_store.DownloadError as exc:
        raise RuntimeError(str(exc)) from exc
    return str(path)


def chunk_offsets(total_samples: int, chunk_seconds: int = _CHUNK_SECONDS) -> list[int]:
    """回傳每塊起點的 sample index（最後不足一塊也算一塊）。"""
    chunk = chunk_seconds * _SAMPLE_RATE
    if total_samples <= 0:
        return []
    return list(range(0, total_samples, chunk))


def decode_media(media: Path):
    """解碼影音檔為 16kHz mono 波形；錯誤一律轉成含檔名的人話訊息。

    沒有音軌的影片（如未開麥克風的螢幕錄影）在 decode_audio 內
    會炸出隱晦的 IndexError（tuple index out of range），先驗再解。
    """
    import av
    from faster_whisper.audio import decode_audio

    try:
        with av.open(str(media), metadata_errors="ignore") as container:
            has_audio = bool(container.streams.audio)
    except Exception as exc:  # noqa: BLE001 - av 例外型別繁雜
        raise RuntimeError(f"無法開啟影音檔 {media.name}：{exc}") from exc
    if not has_audio:
        raise RuntimeError(f"{media.name} 沒有音軌，無法辨識語音")
    try:
        return decode_audio(str(media), sampling_rate=_SAMPLE_RATE)
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"解碼 {media.name} 音訊失敗：{exc}") from exc


def transcribe(
    media: Path,
    source_lang: str,
    settings: EngineSettings,
    on_progress: ProgressCallback,
    should_cancel: CancelCheck | None = None,
) -> tuple[list[Segment], str]:
    """辨識影音檔，回傳 (segments, 偵測到的語言碼)。

    media 可以是影片或音檔——解碼走 faster-whisper 內建的 PyAV，
    不需要外部 ffmpeg。source_lang == "auto" 時交由 whisper 自動偵測
    （以第一個有內容的塊為準，之後鎖定該語言，避免無語音塊誤判）。
    """
    # lazy import：避免測試環境載入模型
    from faster_whisper import WhisperModel

    def _check_cancel() -> None:
        if should_cancel is not None and should_cancel():
            raise JobCancelled()

    # 模型載入（GPU 初始化可達十數秒）與解碼本身無法中斷，
    # 在各階段邊界檢查取消：已取消就別再開始下一段昂貴工作
    _check_cancel()
    model_ref = _resolve_model(settings.whisper_model, on_progress, should_cancel)
    _check_cancel()
    model = WhisperModel(
        model_ref,
        device="auto",
        compute_type="auto",
        download_root=_model_dir(),
    )
    _check_cancel()
    language = None if source_lang == "auto" else source_lang

    on_progress("transcribe", 0, 0, "解碼音訊…")
    audio = decode_media(media)
    _check_cancel()
    duration = int(len(audio) / _SAMPLE_RATE)

    segments: list[Segment] = []
    detected: str | None = language
    for start_sample in chunk_offsets(len(audio)):
        _check_cancel()
        offset = start_sample / _SAMPLE_RATE
        chunk = audio[start_sample : start_sample + _CHUNK_SECONDS * _SAMPLE_RATE]
        raw_segments, info = model.transcribe(
            chunk,
            language=detected,
            vad_filter=True,
            # 長段非語音會讓解碼器以幻覺文字為前文而連鎖崩潰
            condition_on_previous_text=False,
        )
        chunk_has_speech = False
        for seg in raw_segments:
            _check_cancel()
            chunk_has_speech = True
            segments.append(
                Segment(start=offset + seg.start, end=offset + seg.end, text=seg.text)
            )
            on_progress("transcribe", int(offset + seg.end), duration, seg.text)
        if detected is None and chunk_has_speech:
            detected = info.language  # 鎖定第一個有語音的塊偵測到的語言
        # 無語音的塊也要推進進度，避免進度條長時間卡住
        on_progress(
            "transcribe",
            min(int(offset) + _CHUNK_SECONDS, duration),
            duration,
            "",
        )
    return segments, detected or "unknown"
