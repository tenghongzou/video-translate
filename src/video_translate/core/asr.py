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
# whisper 解碼視窗僅 30 秒，正常 segment 不可能更長；超過即為 VAD 時間戳崩潰
# （VAD 漏抓大片語音時，還原時間戳會把 segment 拉到跨數分鐘）
_MAX_SANE_SEGMENT_SECONDS = 60.0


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


# 依相依順序預載（cublas 依賴 cublasLt）；保留 handle，DLL 才不會被卸載
_CUDA_PRELOAD = ("cudart64_12.dll", "cublasLt64_12.dll", "cublas64_12.dll")
_cuda_dlls: list | None = None


def _register_cuda_dlls() -> None:
    """讓 ctranslate2 能使用 GPU 加速元件附帶的 cuBLAS。

    ctranslate2 的 Windows wheel 只附 cuDNN、不附 cuBLAS，執行期以裸檔名
    LoadLibrary 載入 cublas64_12.dll。只有裝了 CUDA Toolkit 的開發機找得到；
    一般使用者有 NVIDIA 驅動卻沒 Toolkit 時，device="auto" 會選 CUDA，第一次
    推論才炸「cublas64_12.dll is not found」。GPU 加速元件（llama.cpp 官方
    cudart 包，CUDA 12.4）正好附了這些 DLL，同屬 CUDA 12 次版本相容範圍。

    ctranslate2 的裸檔名載入不搜尋 os.add_dll_directory 登記的目錄（實測），
    因此改以完整路徑預載：同名模組已在行程內時，LoadLibrary 直接回傳既有
    handle。系統本身就找得到（如已裝 Toolkit）時不預載，維持原行為。
    """
    global _cuda_dlls
    if _cuda_dlls is not None:
        return
    _cuda_dlls = []
    import sys

    if sys.platform != "win32":
        return
    import ctypes

    from . import gpu_runtime

    # 檔名一律經由 _CUDA_PRELOAD 取用、不寫字面常數：PyInstaller 會掃描
    # ctypes.WinDLL("字面檔名") 並把建置機上的同名 DLL（Toolkit 的 cuBLAS，
    # 約 600 MB）打進安裝包
    try:
        ctypes.WinDLL(_CUDA_PRELOAD[-1])  # 系統已可解析（裝了 Toolkit 等）：不介入
        return
    except OSError:
        pass
    try:
        if not gpu_runtime.has_runtime():
            return
        base = gpu_runtime.runtime_dir()
        for name in _CUDA_PRELOAD:
            path = base / name
            if path.is_file():
                _cuda_dlls.append(ctypes.WinDLL(str(path)))
    except OSError:
        pass  # 載入失敗就維持原狀，交給 load_whisper_model 的 CPU 退路


def _is_cuda_runtime_error(exc: Exception) -> bool:
    text = str(exc).lower()
    return any(k in text for k in ("cublas", "cudnn", "cuda", "cudart"))


def load_whisper_model(model_ref: str, on_progress: ProgressCallback | None = None):  # noqa: ANN201
    """建立 WhisperModel：優先 GPU，CUDA 函式庫不可用時自動退回 CPU。

    CUDA DLL 缺失不會在建構時報錯，而是在第一次推論時才丟 RuntimeError，
    所以先用一秒靜音試跑；失敗就以 CPU（int8）重建，整個工作不必失敗。
    """
    import numpy as np
    from faster_whisper import WhisperModel

    _register_cuda_dlls()
    model = WhisperModel(
        model_ref, device="auto", compute_type="auto", download_root=_model_dir()
    )
    if model.model.device != "cuda":
        return model
    try:
        segments, _ = model.transcribe(
            np.zeros(_SAMPLE_RATE, dtype=np.float32), language="en", vad_filter=False
        )
        list(segments)  # generator：真正跑推論才會觸發 DLL 載入
    except RuntimeError as exc:
        if not _is_cuda_runtime_error(exc):
            raise
        import logging

        logging.getLogger(__name__).warning("GPU 語音辨識不可用，改用 CPU：%s", exc)
        if on_progress is not None:
            on_progress("transcribe", 0, 0, "GPU 語音辨識不可用，改用 CPU（速度較慢）…")
        del model
        model = WhisperModel(
            model_ref, device="cpu", compute_type="int8", download_root=_model_dir()
        )
    return model


def chunk_offsets(total_samples: int, chunk_seconds: int = _CHUNK_SECONDS) -> list[int]:
    """回傳每塊起點的 sample index（最後不足一塊也算一塊）。"""
    chunk = chunk_seconds * _SAMPLE_RATE
    if total_samples <= 0:
        return []
    return list(range(0, total_samples, chunk))


def _decode_via_ffmpeg(media: Path, ffmpeg: str):
    """用 ffmpeg CLI 解碼為 16kHz mono float32 波形。

    PyAV 對部分損傷檔案會中途放棄且不報錯（實測 89 分鐘的片只回 4 分鐘），
    ffmpeg 卻能解到底；此為 decode_audio 結果過短時的後援路徑。
    """
    import subprocess

    import numpy as np

    result = subprocess.run(
        [ffmpeg, "-v", "error", "-i", str(media), "-vn",
         "-f", "s16le", "-ac", "1", "-ar", str(_SAMPLE_RATE), "-"],
        capture_output=True,
    )
    if result.returncode != 0 or not result.stdout:
        stderr = result.stderr.decode("utf-8", "replace").strip()
        raise RuntimeError(f"ffmpeg 解碼失敗：{stderr or f'exit {result.returncode}'}")
    return np.frombuffer(result.stdout, dtype=np.int16).astype(np.float32) / 32768.0


def is_vad_collapsed(segments) -> bool:
    """該塊的 VAD 是否時間戳崩潰（存在長得不可能的 segment）。

    實測（start-257 40–50 分鐘段）：VAD 漏抓大片語音時只回 5 句，
    其中單句跨 318 秒；同段關 VAD 可得 29 句正常字幕。以「超過
    _MAX_SANE_SEGMENT_SECONDS 的 segment」為崩潰訊號——真無語音的
    安靜塊（0 句）不會誤中，不用白付重跑的代價。
    """
    return any(
        seg.end - seg.start > _MAX_SANE_SEGMENT_SECONDS for seg in segments
    )


def decode_media(media: Path, on_progress: ProgressCallback | None = None):
    """解碼影音檔為 16kHz mono 波形；錯誤一律轉成含檔名的人話訊息。

    沒有音軌的影片（如未開麥克風的螢幕錄影）在 decode_audio 內
    會炸出隱晦的 IndexError（tuple index out of range），先驗再解。
    解完比對容器宣告的時長：明顯過短（PyAV 靜默截斷）就改用 ffmpeg
    重解，兩者取較長者；沒有 ffmpeg 時如實警告，不讓字幕無聲缺一大段。
    """
    import av
    from faster_whisper.audio import decode_audio

    try:
        with av.open(str(media), metadata_errors="ignore") as container:
            has_audio = bool(container.streams.audio)
            expected = (
                container.duration / 1_000_000 if container.duration else None
            )
    except Exception as exc:  # noqa: BLE001 - av 例外型別繁雜
        raise RuntimeError(f"無法開啟影音檔 {media.name}：{exc}") from exc
    if not has_audio:
        raise RuntimeError(f"{media.name} 沒有音軌，無法辨識語音")
    try:
        audio = decode_audio(str(media), sampling_rate=_SAMPLE_RATE)
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"解碼 {media.name} 音訊失敗：{exc}") from exc

    decoded = len(audio) / _SAMPLE_RATE
    if expected is None or decoded >= expected * 0.95 or expected - decoded < 5:
        return audio

    from .audio import find_ffmpeg

    ffmpeg = find_ffmpeg()
    if ffmpeg is None:
        if on_progress is not None:
            on_progress(
                "transcribe", 0, 0,
                f"警告：音訊只解出 {decoded / 60:.0f} 分鐘（全長 "
                f"{expected / 60:.0f} 分鐘），字幕將不完整；安裝 ffmpeg 可修復",
            )
        return audio
    if on_progress is not None:
        on_progress("transcribe", 0, 0, "音訊解碼不完整，改用 ffmpeg 重新解碼…")
    try:
        fixed = _decode_via_ffmpeg(media, ffmpeg)
    except (OSError, RuntimeError):
        return audio  # 後援也失敗：退回原結果，至少保住已解出的部分
    return fixed if len(fixed) > len(audio) else audio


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
    def _check_cancel() -> None:
        if should_cancel is not None and should_cancel():
            raise JobCancelled()

    # 模型載入（GPU 初始化可達十數秒）與解碼本身無法中斷，
    # 在各階段邊界檢查取消：已取消就別再開始下一段昂貴工作
    _check_cancel()
    model_ref = _resolve_model(settings.whisper_model, on_progress, should_cancel)
    _check_cancel()
    model = load_whisper_model(model_ref, on_progress)
    _check_cancel()
    language = None if source_lang == "auto" else source_lang

    on_progress("transcribe", 0, 0, "解碼音訊…")
    audio = decode_media(media, on_progress)
    _check_cancel()
    duration = int(len(audio) / _SAMPLE_RATE)

    def transcribe_chunk(chunk, lang, vad: bool):
        raw_segments, info = model.transcribe(
            chunk,
            language=lang,
            vad_filter=vad,
            # 長段非語音會讓解碼器以幻覺文字為前文而連鎖崩潰
            condition_on_previous_text=False,
        )
        collected = []
        for seg in raw_segments:
            _check_cancel()
            collected.append(seg)
        return collected, info

    segments: list[Segment] = []
    detected: str | None = language
    for start_sample in chunk_offsets(len(audio)):
        _check_cancel()
        offset = start_sample / _SAMPLE_RATE
        chunk = audio[start_sample : start_sample + _CHUNK_SECONDS * _SAMPLE_RATE]
        chunk_segments, info = transcribe_chunk(chunk, detected, vad=True)
        if is_vad_collapsed(chunk_segments):
            # VAD 漏抓大片語音（氣音、吵雜背景實測會全漏），該塊改關
            # VAD 重跑；句數更多才採用——關 VAD 在真無語音處可能產生幻覺句
            on_progress(
                "transcribe", int(offset), duration, "語音偵測異常，此段重新辨識…"
            )
            retry_segments, retry_info = transcribe_chunk(chunk, detected, vad=False)
            if len(retry_segments) > len(chunk_segments):
                chunk_segments, info = retry_segments, retry_info
        for seg in chunk_segments:
            segments.append(
                Segment(start=offset + seg.start, end=offset + seg.end, text=seg.text)
            )
            on_progress("transcribe", int(offset + seg.end), duration, seg.text)
        if detected is None and chunk_segments:
            detected = info.language  # 鎖定第一個有語音的塊偵測到的語言
        # 無語音的塊也要推進進度，避免進度條長時間卡住
        on_progress(
            "transcribe",
            min(int(offset) + _CHUNK_SECONDS, duration),
            duration,
            "",
        )
    return segments, detected or "unknown"
