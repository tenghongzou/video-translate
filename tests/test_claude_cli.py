"""claude-cli 引擎的純函式與 factory 測試（不執行真實 CLI）。"""

from video_translate.core.translator import create_engine
from video_translate.core.translator.claude_cli import (
    ClaudeCliEngine,
    build_prompt,
    parse_numbered,
)
from video_translate.core.types import EngineSettings


def test_build_prompt_contains_rules_and_lines():
    prompt = build_prompt(["こんにちは", "ありがとう"], "ja")
    assert "臺灣正體中文" in prompt
    assert "1. こんにちは" in prompt
    assert "2. ありがとう" in prompt
    assert "原文（ja）" in prompt


def test_build_prompt_with_context_and_glossary():
    prompt = build_prompt(["a"], "en", context="前一句譯文", glossary={"Claude": "Claude"})
    assert "前文脈絡" in prompt
    assert "術語表" in prompt
    assert "前一句譯文" in prompt


def test_parse_numbered_basic():
    out = "1. 你好\n2. 謝謝\n"
    assert parse_numbered(out, ["hello", "thanks"]) == ["你好", "謝謝"]


def test_parse_numbered_ignores_noise_and_falls_back():
    out = "以下是翻譯：\n1. 你好\n（第二句略）\n"
    assert parse_numbered(out, ["hello", "thanks"]) == ["你好", "thanks"]


def test_parse_numbered_fullwidth_separator():
    out = "1、你好"
    assert parse_numbered(out, ["hello"]) == ["你好"]


def test_factory_dispatch():
    engine = create_engine("claude-cli", EngineSettings())
    assert isinstance(engine, ClaudeCliEngine)
    assert engine.name == "claude-cli"
