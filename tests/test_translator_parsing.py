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

    def test_claude(self):
        engine = create_engine("claude", EngineSettings(claude_api_key="sk-test"))
        assert isinstance(engine, ClaudeEngine)
        assert isinstance(engine, TranslationEngine)
        assert engine.name == "claude"

    def test_unknown_raises(self):
        with pytest.raises(ValueError):
            create_engine("hunyuan-cloud", EngineSettings())

    def test_claude_client_is_lazy(self):
        # 建構時不得建立 anthropic client（避免無 key 環境直接爆炸）
        engine = create_engine("claude", EngineSettings())
        assert engine._client is None
