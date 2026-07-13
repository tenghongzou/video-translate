"""繁體中文保證層測試（簡體攔截是本專案的硬性要求）。"""

from video_translate.core.zh_tw import contains_simplified, fix_line, to_zh_tw


class TestToZhTw:
    def test_simplified_to_traditional(self):
        assert to_zh_tw("这是简体中文") == "這是簡體中文"

    def test_taiwan_terms(self):
        # s2twp 除簡→繁外也轉台灣用語
        assert to_zh_tw("软件") == "軟體"
        assert to_zh_tw("信息") == "資訊"
        assert to_zh_tw("网络") == "網路"

    def test_traditional_unchanged(self):
        text = "這是一段繁體中文字幕"
        assert to_zh_tw(text) == text

    def test_english_unchanged(self):
        text = "Hello, world! 123"
        assert to_zh_tw(text) == text


class TestContainsSimplified:
    def test_detects_simplified(self):
        assert contains_simplified("这是简体")
        assert contains_simplified("软件")
        assert contains_simplified("看视频学习")

    def test_detects_mixed(self):
        assert contains_simplified("這句話混了一個简體字")

    def test_traditional_is_clean(self):
        assert not contains_simplified("這是純繁體中文的字幕內容")
        assert not contains_simplified("影片、軟體、資訊、透過")

    def test_japanese_kanji_not_false_positive(self):
        # 日文新字體不可誤判為簡體（ASR 原文可能是日文）
        assert not contains_simplified("変換")
        assert not contains_simplified("気持ち")
        assert not contains_simplified("今日はいい天気ですね")

    def test_english_is_clean(self):
        assert not contains_simplified("Hello, world!")
        assert not contains_simplified("")


class TestFixLine:
    def test_alias_of_to_zh_tw(self):
        assert fix_line("软件") == "軟體"
        assert fix_line("繁體不變") == "繁體不變"
