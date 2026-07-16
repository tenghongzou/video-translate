"""segmenter 純函式單元測試。"""

from video_translate.core.segmenter import (
    clamp_duration,
    merge_short,
    normalize,
    prepare,
    split_long,
)
from video_translate.core.types import Segment


class TestClampDuration:
    def test_clamps_absurdly_long_segment(self):
        segs = clamp_duration([Segment(740.5, 7698.4, "行ってきます")], max_seconds=10.0)
        assert segs[0].start == 740.5
        assert segs[0].end == 750.5

    def test_normal_segment_unchanged(self):
        segs = clamp_duration([Segment(0.0, 3.2, "こんにちは")], max_seconds=10.0)
        assert segs[0].end == 3.2

    def test_prepare_applies_clamp(self):
        segs = prepare([Segment(0.0, 5000.0, "行ってきます")])
        assert segs[0].end <= 10.0


class TestSplitLongTranslation:
    def test_translated_segment_not_split(self):
        """已帶譯文的過長句不切分：譯文無法對應切分片段，不得靜默丟棄。"""
        seg = Segment(0.0, 20.0, "很長的句子，" * 10, translation="已翻譯")
        out = split_long([seg], max_chars=10)
        assert out == [seg]
        assert out[0].translation == "已翻譯"

    def test_untranslated_segment_still_split(self):
        seg = Segment(0.0, 20.0, "很長的句子，" * 10)
        out = split_long([seg], max_chars=10)
        assert len(out) > 1


class TestNormalize:
    def test_strips_whitespace(self):
        segs = normalize([Segment(0.0, 1.0, "  hello  ")])
        assert segs[0].text == "hello"

    def test_drops_empty_segments(self):
        segs = normalize([Segment(0.0, 1.0, "   "), Segment(1.0, 2.0, "ok")])
        assert len(segs) == 1
        assert segs[0].text == "ok"

    def test_fixes_reversed_times(self):
        segs = normalize([Segment(2.0, 1.0, "x")])
        assert segs[0].start == 1.0
        assert segs[0].end == 2.0


class TestMergeShort:
    def test_merges_short_with_small_gap(self):
        segs = merge_short(
            [Segment(0.0, 1.0, "こんにちは皆さん"), Segment(1.1, 1.5, "ね")],
            min_chars=4,
            max_gap=0.3,
        )
        assert len(segs) == 1
        assert segs[0].text == "こんにちは皆さん ね"
        assert segs[0].end == 1.5

    def test_keeps_short_with_large_gap(self):
        segs = merge_short(
            [Segment(0.0, 1.0, "こんにちは皆さん"), Segment(2.0, 2.5, "ね")],
            min_chars=4,
            max_gap=0.3,
        )
        assert len(segs) == 2

    def test_keeps_first_short_segment(self):
        segs = merge_short([Segment(0.0, 0.5, "は"), Segment(0.6, 2.0, "長い文章です")])
        assert len(segs) == 2

    def test_does_not_mutate_input(self):
        original = [Segment(0.0, 1.0, "こんにちは皆さん"), Segment(1.1, 1.5, "ね")]
        merge_short(original)
        assert original[0].text == "こんにちは皆さん"
        assert original[0].end == 1.0


class TestSplitLong:
    def test_short_segment_untouched(self):
        seg = Segment(0.0, 1.0, "短い")
        assert split_long([seg]) == [seg]

    def test_splits_on_punctuation(self):
        text = "今日はいい天気ですね。散歩に行きましょう。公園でお弁当を食べて、写真も撮りたいです。"
        segs = split_long([Segment(0.0, 10.0, text)], max_chars=20)
        assert len(segs) > 1
        assert all(len(s.text) <= 20 for s in segs)
        assert "".join(s.text for s in segs) == text

    def test_time_allocated_by_char_ratio(self):
        # 兩部分各 10 字 → 各半時間
        text = "一二三四五六七八九。" + "甲乙丙丁戊己庚辛壬。"
        segs = split_long([Segment(0.0, 10.0, text)], max_chars=10)
        assert len(segs) == 2
        assert segs[0].start == 0.0
        assert abs(segs[0].end - 5.0) < 1e-9
        assert segs[1].start == segs[0].end
        assert segs[1].end == 10.0

    def test_no_punctuation_left_intact(self):
        text = "あ" * 50
        segs = split_long([Segment(0.0, 5.0, text)], max_chars=42)
        assert len(segs) == 1
        assert segs[0].text == text

    def test_times_are_contiguous(self):
        text = "Hello there, how are you today? I am fine, thanks a lot for asking me."
        segs = split_long([Segment(0.0, 6.0, text)], max_chars=20)
        for a, b in zip(segs, segs[1:]):
            assert a.end == b.start
        assert segs[0].start == 0.0
        assert segs[-1].end == 6.0


class TestPrepare:
    def test_full_flow(self):
        raw = [
            Segment(0.0, 1.0, "  こんにちは、皆さん今日はとてもいい天気なので散歩に行きましょう。 "),
            Segment(1.05, 1.3, "ね"),
            Segment(2.0, 1.9, "   "),
        ]
        segs = prepare(raw)
        assert segs  # 有輸出
        assert all(s.text.strip() == s.text and s.text for s in segs)
        assert all(s.start <= s.end for s in segs)
