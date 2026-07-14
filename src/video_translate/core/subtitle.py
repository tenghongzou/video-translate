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


def _preview_clock(seconds: float) -> str:
    s = max(int(seconds), 0)
    hours, rest = divmod(s, 3600)
    minutes, secs = divmod(rest, 60)
    if hours > 0:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def preview_cues(path: Path, limit: int = 10) -> list[tuple[str, str]]:
    """讀字幕檔前 limit 句，回傳 [(起始時間字串, 文字), …]。

    完成後的品質預覽用——使用者不必開播放器就能確認翻得像不像話。
    支援本 App 輸出的 .srt 與 .vtt；解析不出任何句子丟 ValueError。
    """
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".vtt":
        cues = _parse_vtt(text, limit)
    else:
        cues = [
            (_preview_clock(sub.start.total_seconds()), sub.content.strip())
            for sub in srt.parse(text)
        ][:limit]
    if not cues:
        raise ValueError(f"{path.name} 解析不出任何字幕句")
    return cues


def _parse_vtt(text: str, limit: int) -> list[tuple[str, str]]:
    """輕量 WebVTT 解析（僅支援本 App 輸出的簡單結構）。"""
    cues: list[tuple[str, str]] = []
    for block in text.split("\n\n"):
        lines = [line for line in block.strip().splitlines() if line.strip()]
        for i, line in enumerate(lines):
            if "-->" not in line:
                continue
            start_raw = line.split("-->")[0].strip()  # HH:MM:SS.mmm
            hh, mm, ss = start_raw.split(":")
            seconds = int(hh) * 3600 + int(mm) * 60 + float(ss)
            content = "\n".join(lines[i + 1 :]).strip()
            if content:
                cues.append((_preview_clock(seconds), content))
            break
        if len(cues) >= limit:
            break
    return cues
