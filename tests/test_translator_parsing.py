"""翻譯引擎純函式與 factory 測試（不打真實網路）。"""

import json

import pytest

from video_translate.core.translator import (
    TranslationEngine,
    TranslationError,
    create_engine,
)
from video_translate.core.translator.claude import (
    ClaudeEngine,
    build_user_message,
    number_lines,
    parse_translations,
)
from video_translate.core.translator.fallback import FallbackEngine
from video_translate.core.translator.local import LocalEngine, build_prompt, clean_response
from video_translate.core.types import EngineSettings


class TestLocalBuildPrompt:
    def test_official_instruction(self):
        prompt = build_prompt("こんにちは")
        assert prompt == (
            "Translate the following segment into Traditional Chinese (Taiwan), "
            "without additional explanation.\n\nこんにちは"
        )


class TestLocalCleanResponse:
    def test_strips_whitespace(self):
        assert clean_response("  你好 \n") == "你好"

    def test_removes_wrapping_quotes(self):
        assert clean_response("「你好」") == "你好"
        assert clean_response("『你好』") == "你好"
        assert clean_response('"你好"') == "你好"

    def test_removes_translation_prefix(self):
        assert clean_response("翻譯：你好") == "你好"
        assert clean_response("译文: 你好") == "你好"

    def test_prefix_and_quotes(self):
        assert clean_response("翻譯：「你好」") == "你好"

    def test_plain_text_unchanged(self):
        assert clean_response("這是一句正常的譯文") == "這是一句正常的譯文"

    def test_inner_quotes_kept(self):
        # 只剝除整句包覆的引號，句中引號不動
        assert clean_response("他說「你好」然後離開") == "他說「你好」然後離開"

    def test_empty(self):
        assert clean_response("   ") == ""


class TestClaudeNumberLines:
    def test_numbering(self):
        assert number_lines(["a", "b", "c"]) == "1. a\n2. b\n3. c"

    def test_single_line(self):
        assert number_lines(["こんにちは"]) == "1. こんにちは"


class TestClaudeBuildUserMessage:
    def test_lines_only(self):
        msg = build_user_message(["hello", "world"])
        assert "1. hello\n2. world" in msg
        assert "前文脈絡" not in msg
        assert "術語表" not in msg

    def test_with_context(self):
        msg = build_user_message(["hello"], context="上一句譯文")
        assert "前文脈絡：\n上一句譯文" in msg
        assert msg.index("前文脈絡") < msg.index("1. hello")

    def test_with_glossary(self):
        msg = build_user_message(["hello"], glossary={"Naruto": "鳴人"})
        assert "術語表（必須遵守）" in msg
        assert "Naruto → 鳴人" in msg


class TestClaudeParseTranslations:
    def test_valid(self):
        text = json.dumps({"translations": ["你好", "世界"]}, ensure_ascii=False)
        assert parse_translations(text, 2) == ["你好", "世界"]

    def test_count_mismatch_raises(self):
        text = json.dumps({"translations": ["只有一句"]})
        with pytest.raises(TranslationError):
            parse_translations(text, 2)

    def test_invalid_json_raises(self):
        with pytest.raises(TranslationError):
            parse_translations("not json", 1)

    def test_missing_key_raises(self):
        with pytest.raises(TranslationError):
            parse_translations('{"other": []}', 1)


class TestFactory:
    def test_local(self):
        engine = create_engine("local", EngineSettings())
        assert isinstance(engine, LocalEngine)
        assert isinstance(engine, TranslationEngine)
        assert engine.name == "local"

    def test_claude_wrapped_with_local_fallback(self):
        engine = create_engine("claude", EngineSettings(claude_api_key="sk-test"))
        assert isinstance(engine, FallbackEngine)
        assert isinstance(engine, TranslationEngine)
        assert isinstance(engine._primary, ClaudeEngine)
        assert isinstance(engine._secondary, LocalEngine)

    def test_claude_cli_wrapped_with_local_fallback(self):
        engine = create_engine("claude-cli", EngineSettings())
        assert isinstance(engine, FallbackEngine)

    def test_local_not_wrapped(self):
        engine = create_engine("local", EngineSettings())
        assert isinstance(engine, LocalEngine)

    def test_unknown_raises(self):
        with pytest.raises(ValueError):
            create_engine("hunyuan-cloud", EngineSettings())

    def test_claude_client_is_lazy(self):
        # 建構時不得建立 anthropic client（避免無 key 環境直接爆炸）
        engine = create_engine("claude", EngineSettings())
        assert engine._primary._client is None


class _FakeEngine(TranslationEngine):
    """測試用假引擎：依對照表翻譯，可設定 health 與強制失敗。"""

    name = "fake"

    def __init__(self, mapping=None, healthy=True, error=False):
        self.mapping = mapping or {}
        self.healthy = healthy
        self.error = error
        self.calls: list[list[str]] = []

    def translate_chunk(self, lines, *, source_lang, context="", glossary=None):
        self.calls.append(list(lines))
        if self.error:
            raise TranslationError("boom")
        return [self.mapping.get(line, line) for line in lines]

    def health_check(self):
        return self.healthy, ""


class TestFallbackEngine:
    def test_untranslated_lines_go_to_secondary(self):
        primary = _FakeEngine({"a": "甲"})  # b、c 翻不出來 → 原文回填
        secondary = _FakeEngine({"b": "乙", "c": "丙"})
        engine = FallbackEngine(primary, secondary)
        out = engine.translate_chunk(["a", "b", "c"], source_lang="ja")
        assert out == ["甲", "乙", "丙"]
        assert secondary.calls == [["b", "c"]]  # 只補翻沒翻的

    def test_all_translated_skips_secondary(self):
        primary = _FakeEngine({"a": "甲"})
        secondary = _FakeEngine()
        engine = FallbackEngine(primary, secondary)
        engine.translate_chunk(["a"], source_lang="ja")
        assert secondary.calls == []

    def test_unhealthy_secondary_keeps_primary_result(self):
        primary = _FakeEngine()
        secondary = _FakeEngine({"a": "甲"}, healthy=False)
        engine = FallbackEngine(primary, secondary)
        assert engine.translate_chunk(["a"], source_lang="ja") == ["a"]
        assert secondary.calls == []

    def test_secondary_error_keeps_primary_result(self):
        primary = _FakeEngine()
        secondary = _FakeEngine(error=True)
        engine = FallbackEngine(primary, secondary)
        assert engine.translate_chunk(["a"], source_lang="ja") == ["a"]

    def test_health_check_only_once(self):
        primary = _FakeEngine()
        secondary = _FakeEngine({"a": "甲"})
        engine = FallbackEngine(primary, secondary)
        engine.translate_chunk(["a"], source_lang="ja")
        engine.translate_chunk(["a"], source_lang="ja")
        assert engine._secondary_ok is True
