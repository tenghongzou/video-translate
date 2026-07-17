"""ASR 結果快取：語音辨識動輒數十分鐘，翻譯失敗重試不該重付這筆成本。

以 (影片絕對路徑, 檔案大小, mtime, whisper 模型, 指定語言) 雜湊為鍵——
影片內容變了或換了模型/語言就自然失效。存 user cache 目錄的 JSON，
只在辨識「完整成功」後寫入；壞檔一律視為未命中（快取是加分項，
任何失敗都不能擋 pipeline）。保留最近 _MAX_ENTRIES 份，舊的淘汰。
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from .types import Segment

_MAX_ENTRIES = 20
# v2：asr 加入 VAD 崩潰重跑與解碼截斷後援——v1 的結果可能大片掉句，
# 版本升級讓舊快取自然失效、重新辨識
_FORMAT_VERSION = 2


def cache_dir() -> Path:
    """快取目錄（測試可 monkeypatch 此函式）。"""
    from platformdirs import user_cache_dir

    return Path(user_cache_dir("VideoTranslate")) / "asr"


def _cache_path(video: Path, whisper_model: str, source_lang: str) -> Path | None:
    """組出快取檔路徑；影片不存在（無從取 stat）回 None。"""
    try:
        stat = video.stat()
    except OSError:
        return None
    raw = f"{video.resolve()}|{stat.st_size}|{stat.st_mtime_ns}|{whisper_model}|{source_lang}"
    return cache_dir() / (hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32] + ".json")


def load(
    video: Path, whisper_model: str, source_lang: str
) -> tuple[list[Segment], str] | None:
    """讀快取；未命中／壞檔回 None。回傳 (segments, detected_lang)。"""
    path = _cache_path(video, whisper_model, source_lang)
    if path is None:
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if payload.get("version") != _FORMAT_VERSION:
            return None  # 舊/未來版本格式：視為未命中，重新辨識
        segments = [
            Segment(start=float(s["start"]), end=float(s["end"]), text=str(s["text"]))
            for s in payload["segments"]
        ]
        detected = str(payload["detected_lang"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return segments, detected


def save(
    video: Path,
    whisper_model: str,
    source_lang: str,
    segments: list[Segment],
    detected_lang: str,
) -> None:
    """寫入快取並淘汰最舊的多餘項目；任何失敗靜默放棄。"""
    path = _cache_path(video, whisper_model, source_lang)
    if path is None:
        return
    payload = {
        "version": _FORMAT_VERSION,
        "detected_lang": detected_lang,
        "segments": [
            {"start": seg.start, "end": seg.end, "text": seg.text} for seg in segments
        ],
    }
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        _prune()
    except OSError:
        pass


def clear() -> int:
    """清空全部辨識快取，回傳刪除的檔案數。

    逐字稿以明文留存於快取目錄（重試免重付辨識成本的代價），
    處理私密影片的使用者需要一個明確的清除出口。
    """
    removed = 0
    try:
        entries = list(cache_dir().glob("*.json"))
    except OSError:
        return 0
    for path in entries:
        try:
            path.unlink()
            removed += 1
        except OSError:
            pass
    return removed


def _prune() -> None:
    """只留最近使用的 _MAX_ENTRIES 份（以 mtime 排序）。"""
    entries = sorted(
        cache_dir().glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True
    )
    for stale in entries[_MAX_ENTRIES:]:
        try:
            stale.unlink()
        except OSError:
            pass
