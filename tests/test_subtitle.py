"""SRT / VTT 輸出測試。"""

import srt

from video_translate.core.subtitle import write_srt, write_vtt
from video_translate.core.types import Segment


def _segments() -> list[Segment]:
    return [
        Segment(0.0, 1.5, "こんにちは", "你好"),
        Segment(2.0, 4.0, "ありがとう", "謝謝"),
    ]


def test_write_srt_translation_only(tmp_path):
    path = tmp_path / "out.srt"
    write_srt(_segments(), path)

    subs = list(srt.parse(path.read_text(encoding="utf-8")))
    assert len(subs) == 2
    assert subs[0].content == "你好"
    assert subs[1].content == "謝謝"
    assert subs[0].index == 1
    assert subs[0].start.total_seconds() == 0.0
    assert subs[0].end.total_seconds() == 1.5


def test_write_srt_bilingual(tmp_path):
    path = tmp_path / "out.srt"
    write_srt(_segments(), path, bilingual=True)

    subs = list(srt.parse(path.read_text(encoding="utf-8")))
    assert subs[0].content == "你好\nこんにちは"
    assert subs[1].content == "謝謝\nありがとう"


def test_write_srt_bilingual_skips_identical_lines(tmp_path):
    """中文影片譯文＝原文時，bilingual 不重複輸出兩行相同內容。"""
    path = tmp_path / "out.srt"
    write_srt([Segment(0.0, 1.0, "早安台北", "早安台北")], path, bilingual=True)

    subs = list(srt.parse(path.read_text(encoding="utf-8")))
    assert subs[0].content == "早安台北"


def test_write_srt_fallback_to_source_text(tmp_path):
    path = tmp_path / "out.srt"
    write_srt([Segment(0.0, 1.0, "raw text", None)], path, bilingual=True)

    subs = list(srt.parse(path.read_text(encoding="utf-8")))
    assert subs[0].content == "raw text"


def test_write_srt_timestamps_format(tmp_path):
    path = tmp_path / "out.srt"
    write_srt(_segments(), path)

    content = path.read_text(encoding="utf-8")
    assert "00:00:00,000 --> 00:00:01,500" in content
    assert "00:00:02,000 --> 00:00:04,000" in content


def test_write_vtt_header_and_timestamps(tmp_path):
    path = tmp_path / "out.vtt"
    write_vtt(_segments(), path)

    content = path.read_text(encoding="utf-8")
    assert content.startswith("WEBVTT\n")
    assert "00:00:00.000 --> 00:00:01.500" in content
    assert "00:00:02.000 --> 00:00:04.000" in content
    assert "你好" in content
    assert "謝謝" in content


def test_write_vtt_hour_timestamp(tmp_path):
    path = tmp_path / "out.vtt"
    write_vtt([Segment(3661.25, 3662.5, "hi", "嗨")], path)

    content = path.read_text(encoding="utf-8")
    assert "01:01:01.250 --> 01:01:02.500" in content


def test_write_vtt_bilingual(tmp_path):
    path = tmp_path / "out.vtt"
    write_vtt(_segments(), path, bilingual=True)

    content = path.read_text(encoding="utf-8")
    assert "你好\nこんにちは" in content
    assert "謝謝\nありがとう" in content


def test_write_vtt_fallback_to_source_text(tmp_path):
    path = tmp_path / "out.vtt"
    write_vtt([Segment(0.0, 1.0, "raw text", None)], path, bilingual=True)

    content = path.read_text(encoding="utf-8")
    assert "raw text" in content
