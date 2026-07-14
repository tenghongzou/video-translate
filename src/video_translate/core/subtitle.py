"""SRT / VTT 字幕輸出。"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import srt

from .types import Segment


def _content(seg: Segment, bilingual: bool) -> str:
    """譯文為主；bilingual=True 時為「譯文\\n原文」；translation 為 None 時 fallback 原文。"""
    if seg.translation is None:
        return seg.text
    if bilingual and seg.translation != seg.text:
        return f"{seg.translation}\n{seg.text}"
    return seg.translation


def write_srt(segments: list[Segment], path: Path, bilingual: bool = False) -> None:
    """輸出 SRT。譯文為主；bilingual=True 時為「譯文\\n原文」兩行。

    translation 為 None 時 fallback 原文。
    """
    subs = [
        srt.Subtitle(
            index=i,
            start=timedelta(seconds=seg.start),
            end=timedelta(seconds=seg.end),
            content=_content(seg, bilingual),
        )
        for i, seg in enumerate(segments, start=1)
    ]
    path.write_text(srt.compose(subs), encoding="utf-8")


def _vtt_timestamp(seconds: float) -> str:
    ms = round(seconds * 1000)
    hours, ms = divmod(ms, 3_600_000)
    minutes, ms = divmod(ms, 60_000)
    secs, ms = divmod(ms, 1_000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}.{ms:03d}"


def write_vtt(segments: list[Segment], path: Path, bilingual: bool = False) -> None:
    """輸出 WebVTT，內容規則與 write_srt 一致。"""
    lines = ["WEBVTT", ""]
    for seg in segments:
        lines.append(f"{_vtt_timestamp(seg.start)} --> {_vtt_timestamp(seg.end)}")
        lines.append(_content(seg, bilingual))
        lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")
