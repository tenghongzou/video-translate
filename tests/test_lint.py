"""譯文校驗規則測試（純函式，不碰引擎與網路）。"""

from __future__ import annotations

from video_translate.core.lint import display_width, find_issues, looks_untranslated

# ---- looks_untranslated ----


def test_kana_means_untranslated():
    assert looks_untranslated("こんにちは、元気ですか")


def test_english_sentence_means_untranslated():
    assert looks_untranslated("Thank you very much")


def test_short_line_is_legitimate():
    assert not looks_untranslated("OK")
    assert not looks_untranslated("嗯")


def test_digits_and_symbols_are_legitimate():
    assert not looks_untranslated("2024!")


def test_kanji_only_is_legitimate():
    # 漢字借用（如日文漢字詞）原文即合法譯文
    assert not looks_untranslated("全員集合")


# ---- display_width ----


def test_display_width_fullwidth_counts_one():
    assert display_width("你好") == 2.0


def test_display_width_halfwidth_counts_half():
    assert display_width("ab") == 1.0


# ---- find_issues ----


def test_clean_translation_passes():
    assert find_issues("Hello there my friend", "你好，我的朋友") == []


def test_untranslated_english_flagged():
    assert find_issues("Thank you very much", "Thank you very much") == ["untranslated"]


def test_untranslated_kana_flagged():
    assert find_issues("こんにちは、元気？", "こんにちは、元気？") == ["untranslated"]


def test_equal_but_legitimate_not_flagged():
    assert find_issues("123", "123") == []


def test_simplified_flagged():
    assert find_issues("software memory", "软件内存") == ["simplified"]


def test_overlong_flagged():
    assert find_issues("some source", "這句譯文實在是太長了" * 4) == ["overlong"]


def test_duplicate_flagged_when_sources_differ():
    issues = find_issues(
        "A totally different line", "重複的譯文內容", prev=("Previous line", "重複的譯文內容")
    )
    assert issues == ["duplicate"]


def test_duplicate_allowed_when_source_repeats():
    # 影片本來就重複喊同一句 → 譯文相同屬正常
    issues = find_issues(
        "Same line again", "重複的譯文內容", prev=("Same line again", "重複的譯文內容")
    )
    assert issues == []


def test_glossary_violation_flagged():
    issues = find_issues(
        "Naruto appears here", "鳴門在這裡出現", glossary={"Naruto": "鳴人"}
    )
    assert issues == ["glossary"]


def test_glossary_respected_passes():
    issues = find_issues(
        "Naruto appears here", "鳴人在這裡出現", glossary={"Naruto": "鳴人"}
    )
    assert issues == []


def test_glossary_ignored_when_term_absent_from_source():
    issues = find_issues("Nothing relevant", "無關的句子", glossary={"Naruto": "鳴人"})
    assert issues == []
