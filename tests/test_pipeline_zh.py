"""中文影片免翻譯直通路徑測試。"""

import pytest

from video_translate.core.pipeline import _passthrough_zh, is_chinese
from video_translate.core.types import JobCancelled, Segment


@pytest.mark.parametrize("lang", ["zh", "zh-TW", "zh-CN", "yue"])
def test_is_chinese_true(lang):
    assert is_chinese(lang)


@pytest.mark.parametrize("lang", ["ja", "en", "ko", "unknown", "auto"])
def test_is_chinese_false(lang):
    assert not is_chinese(lang)


def test_passthrough_converts_to_zh_tw():
    segments = [
        Segment(0.0, 1.0, "这是简体字幕"),
        Segment(1.0, 2.0, "已經是繁體的維持不變"),
    ]
    progress: list[tuple] = []
    _passthrough_zh(segments, lambda *args: progress.append(args), None)

    assert segments[0].translation == "這是簡體字幕"
    assert segments[1].translation == "已經是繁體的維持不變"
    # 進度以 verify 階段回報，最後一筆 done == total
    assert progress[-1][:3] == ("verify", 2, 2)


def test_passthrough_respects_cancel():
    segments = [Segment(0.0, 1.0, "取消測試")]
    with pytest.raises(JobCancelled):
        _passthrough_zh(segments, lambda *args: None, lambda: True)
