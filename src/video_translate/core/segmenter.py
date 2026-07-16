"""字幕分段整理 — 純函式，無外部依賴。"""

from __future__ import annotations

from .types import Segment

# 切分用標點（含空白，標點附著於前一片段）
_SPLIT_CHARS = "。！？、，,.!? "


def normalize(segments: list[Segment]) -> list[Segment]:
    """去除前後空白、移除空 segment、修正 start > end。"""
    result: list[Segment] = []
    for seg in segments:
        text = seg.text.strip()
        if not text:
            continue
        start, end = seg.start, seg.end
        if start > end:
            start, end = end, start
        result.append(Segment(start=start, end=end, text=text, translation=seg.translation))
    return result


def merge_short(
    segments: list[Segment], min_chars: int = 4, max_gap: float = 0.3
) -> list[Segment]:
    """過短句與前句間隔小於 max_gap 時併入前句。"""
    result: list[Segment] = []
    for seg in segments:
        if (
            result
            and len(seg.text) < min_chars
            and seg.start - result[-1].end < max_gap
        ):
            prev = result[-1]
            prev.text = f"{prev.text} {seg.text}"
            prev.end = seg.end
        else:
            result.append(Segment(seg.start, seg.end, seg.text, seg.translation))
    return result


def _split_pieces(text: str) -> list[str]:
    """依標點切成片段，標點跟著前一片段。"""
    pieces: list[str] = []
    buf = ""
    for ch in text:
        buf += ch
        if ch in _SPLIT_CHARS:
            pieces.append(buf)
            buf = ""
    if buf:
        pieces.append(buf)
    return pieces


def split_long(segments: list[Segment], max_chars: int = 42) -> list[Segment]:
    """過長 segment 依標點切分，時間按字數比例分配。"""
    result: list[Segment] = []
    for seg in segments:
        if len(seg.text) <= max_chars:
            result.append(seg)
            continue

        # 貪婪合併片段，每部分不超過 max_chars
        parts: list[str] = []
        current = ""
        for piece in _split_pieces(seg.text):
            if current and len(current) + len(piece) > max_chars:
                parts.append(current)
                current = piece
            else:
                current += piece
        if current:
            parts.append(current)
        parts = [p.strip() for p in parts if p.strip()]

        if len(parts) <= 1:
            result.append(seg)  # 無標點可切
            continue

        if seg.translation is not None:
            # 譯文無法對應切分後的片段：已翻譯的句子保持原樣，
            # 避免未來調整管線順序時譯文被靜默丟棄
            result.append(seg)
            continue

        total_chars = sum(len(p) for p in parts)
        duration = seg.end - seg.start
        cursor = seg.start
        for i, part in enumerate(parts):
            if i == len(parts) - 1:
                end = seg.end  # 避免浮點誤差
            else:
                end = cursor + duration * len(part) / total_chars
            result.append(Segment(start=cursor, end=end, text=part))
            cursor = end
    return result


def clamp_duration(segments: list[Segment], max_seconds: float = 10.0) -> list[Segment]:
    """限制單句最長顯示時間。

    ASR 在長段非語音（音樂等）崩潰時會給出跨數十分鐘的時間戳，
    字幕掛在畫面上不動；一律截到 max_seconds。
    """
    return [
        Segment(
            start=seg.start,
            end=min(seg.end, seg.start + max_seconds),
            text=seg.text,
            translation=seg.translation,
        )
        for seg in segments
    ]


def prepare(segments: list[Segment]) -> list[Segment]:
    """normalize → merge_short → split_long → clamp_duration 的組合入口。"""
    return clamp_duration(split_long(merge_short(normalize(segments))))
