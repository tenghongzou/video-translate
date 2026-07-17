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
from video_translate.core.translator.local import (
    LocalEngine,
    build_prompt,
    clean_response,
    sanitize_translation,
)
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


class TestSanitizeTranslation:
    def test_normal_translation_kept(self):
        assert sanitize_translation("翻譯：「你好」", "hello") == "你好"

    def test_empty_falls_back_to_source(self):
        assert sanitize_translation("   ", "hello") == "hello"

    def test_newlines_collapsed_to_single_line(self):
        # 字幕必須單行，多行輸出會破壞 SRT 結構
        assert sanitize_translation("你好\n世界", "hello world") == "你好 世界"

    def test_runaway_output_falls_back_to_source(self):
        # 逐段模型拿到句尾碎片會離題寫解釋長文（實測 e2e 抓到）
        essay = "這段文字似乎是混合文本，可以嘗試以下修正方法：" * 30
        assert sanitize_translation(essay, "translation.") == "translation."

    def test_reasonable_growth_allowed(self):
        # 短原文的合理譯文不受倍數限制誤殺（min 門檻 80 字）
        assert sanitize_translation("你好，今天過得如何？", "Hi") == "你好，今天過得如何？"


class TestFactory:
    def test_local(self):
        engine = create_engine("local", EngineSettings())
        assert isinstance(engine, LocalEngine)
        assert isinstance(engine, TranslationEngine)
        assert engine.name == "local"

    def test_claude_wrapped_with_local_fallback(self, monkeypatch, tmp_path):
        # 固定為「內置模型未下載」情境，備援才會是 LocalEngine
        # （已下載時的 EmbeddedEngine 分支見 test_embedded.py）
        from video_translate.core import model_store

        monkeypatch.setattr(model_store, "gguf_dir", lambda: tmp_path / "empty")
        engine = create_engine("claude", EngineSettings(claude_api_key="sk-test"))
        assert isinstance(engine, FallbackEngine)
        assert isinstance(engine, TranslationEngine)
        assert isinstance(engine._primary, ClaudeEngine)
        assert isinstance(engine._secondary, LocalEngine)

    def test_claude_cli_wrapped_with_local_fallback(self):
        engine = create_engine("claude-cli", EngineSettings())
        assert isinstance(engine, FallbackEngine)

    def test_fallback_inherits_primary_chunk_concurrency(self):
        # pipeline 依此決定平行度：包了備援不能弄丟主引擎的並發宣告
        class _Fast(LocalEngine):
            chunk_concurrency = 4

        engine = FallbackEngine(_Fast(EngineSettings()), LocalEngine(EngineSettings()))
        assert engine.chunk_concurrency == 4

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


class TestClaudeRetry:
    """translate_chunk 的行數不符重試（monkeypatch _call，不打 API）。"""

    def _engine_with_responses(self, monkeypatch, responses: list[str]):
        engine = ClaudeEngine(EngineSettings(claude_api_key="sk-test"))
        calls: list[str] = []
        queue = iter(responses)

        def fake_call(message: str) -> str:
            calls.append(message)
            return next(queue)

        monkeypatch.setattr(engine, "_call", fake_call)
        return engine, calls

    def test_retry_on_count_mismatch_then_success(self, monkeypatch):
        engine, calls = self._engine_with_responses(
            monkeypatch,
            [
                json.dumps({"translations": ["只有一行"]}),  # 行數不符
                json.dumps({"translations": ["一", "二"]}, ensure_ascii=False),
            ],
        )
        assert engine.translate_chunk(["a", "b"], source_lang="en") == ["一", "二"]
        assert len(calls) == 2
        assert "必須恰好為 2" in calls[1]  # 重試要帶明確的行數要求

    def test_second_mismatch_raises(self, monkeypatch):
        engine, calls = self._engine_with_responses(
            monkeypatch,
            [json.dumps({"translations": ["x"]}), json.dumps({"translations": ["y"]})],
        )
        with pytest.raises(TranslationError, match="行數不符"):
            engine.translate_chunk(["a", "b"], source_lang="en")
        assert len(calls) == 2  # 只重試一次，不無限重試

    def test_invalid_json_also_retries(self, monkeypatch):
        engine, calls = self._engine_with_responses(
            monkeypatch,
            ["not json", json.dumps({"translations": ["好"]}, ensure_ascii=False)],
        )
        assert engine.translate_chunk(["a"], source_lang="en") == ["好"]
        assert len(calls) == 2

    def test_api_error_not_retried(self, monkeypatch):
        """API 層錯誤（網路/額度/無效 key）直接外拋：帶行數要求重試無意義，
        永久性錯誤還會白付一次請求。"""
        engine = ClaudeEngine(EngineSettings(claude_api_key="sk-test"))
        calls: list[str] = []

        def fake_call(message: str) -> str:
            calls.append(message)
            raise TranslationError("Claude API 呼叫失敗：401 invalid api key")

        monkeypatch.setattr(engine, "_call", fake_call)
        with pytest.raises(TranslationError, match="API 呼叫失敗"):
            engine.translate_chunk(["a"], source_lang="en")
        assert len(calls) == 1  # 不重試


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
    # 含假名的行：譯文＝原文必然是「沒翻出來」，一定送備援
    _JA = ["ありがとう", "こんにちは", "さようなら"]

    def test_untranslated_lines_go_to_secondary(self):
        primary = _FakeEngine({self._JA[0]: "甲"})  # 後兩句翻不出來 → 原文回填
        secondary = _FakeEngine({self._JA[1]: "乙", self._JA[2]: "丙"})
        engine = FallbackEngine(primary, secondary)
        out = engine.translate_chunk(list(self._JA), source_lang="ja")
        assert out == ["甲", "乙", "丙"]
        assert secondary.calls == [self._JA[1:]]  # 只補翻沒翻的

    def test_all_translated_skips_secondary(self):
        primary = _FakeEngine({self._JA[0]: "甲"})
        secondary = _FakeEngine()
        engine = FallbackEngine(primary, secondary)
        engine.translate_chunk([self._JA[0]], source_lang="ja")
        assert secondary.calls == []

    def test_legit_identical_lines_not_retried(self):
        """純數字、OK、短句等「原文即譯文」不得送備援（誤判浪費推論）。"""
        primary = _FakeEngine()  # 全部原文回填
        secondary = _FakeEngine({"OK": "好"})
        engine = FallbackEngine(primary, secondary)
        out = engine.translate_chunk(["OK", "123", "DNA"], source_lang="en")
        assert out == ["OK", "123", "DNA"]
        assert secondary.calls == []

    def test_english_sentence_identical_is_retried(self):
        primary = _FakeEngine()
        secondary = _FakeEngine({"Nice to meet you": "幸會"})
        engine = FallbackEngine(primary, secondary)
        out = engine.translate_chunk(["Nice to meet you"], source_lang="en")
        assert out == ["幸會"]

    def test_unhealthy_secondary_keeps_primary_result(self):
        primary = _FakeEngine()
        secondary = _FakeEngine({self._JA[0]: "甲"}, healthy=False)
        engine = FallbackEngine(primary, secondary)
        assert engine.translate_chunk([self._JA[0]], source_lang="ja") == [self._JA[0]]
        assert secondary.calls == []

    def test_secondary_error_keeps_primary_result(self):
        primary = _FakeEngine()
        secondary = _FakeEngine(error=True)
        engine = FallbackEngine(primary, secondary)
        assert engine.translate_chunk([self._JA[0]], source_lang="ja") == [self._JA[0]]

    def test_health_check_only_once(self):
        primary = _FakeEngine()
        secondary = _FakeEngine({self._JA[0]: "甲"})
        engine = FallbackEngine(primary, secondary)
        engine.translate_chunk([self._JA[0]], source_lang="ja")
        engine.translate_chunk([self._JA[0]], source_lang="ja")
        assert engine._secondary_ok is True
