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
    # factory 會包一層本地備援，主引擎必須是 claude-cli
    assert isinstance(engine._primary, ClaudeCliEngine)
    assert engine._primary.name == "claude-cli"


def test_translate_forces_utf8_decoding(monkeypatch):
    """subprocess 必須明確指定 UTF-8——Windows 預設 locale 編碼（cp950）會炸。"""
    from video_translate.core.translator import claude_cli

    captured: dict = {}

    class FakeResult:
        returncode = 0
        stdout = "1. 你好\n"
        stderr = ""

    def fake_run(cmd, **kwargs):
        captured.update(kwargs)
        return FakeResult()

    monkeypatch.setattr(claude_cli.shutil, "which", lambda _: "C:/fake/claude.cmd")
    monkeypatch.setattr(claude_cli.subprocess, "run", fake_run)
    engine = ClaudeCliEngine(EngineSettings())
    assert engine.translate_chunk(["hello"], source_lang="en") == ["你好"]
    assert captured["encoding"] == "utf-8"
    assert captured["errors"] == "replace"


def test_translate_uses_resolved_path_and_stdin(monkeypatch):
    """執行必須用 which 的完整路徑（Windows .cmd shim），prompt 走 stdin 不進 argv。"""
    from video_translate.core.translator import claude_cli

    captured: dict = {}

    class FakeResult:
        returncode = 0
        stdout = "1. 你好\n"
        stderr = ""

    def fake_run(cmd, **kwargs):
        captured["cmd"] = cmd
        captured.update(kwargs)
        return FakeResult()

    monkeypatch.setattr(claude_cli.shutil, "which", lambda _: "C:/fake/claude.cmd")
    monkeypatch.setattr(claude_cli.subprocess, "run", fake_run)
    engine = ClaudeCliEngine(EngineSettings())
    engine.translate_chunk(["hello"], source_lang="en")

    assert captured["cmd"][0] == "C:/fake/claude.cmd"
    assert "hello" not in captured["cmd"]  # prompt 不得出現在命令列
    assert "hello" in captured["input"]  # 而是由 stdin 傳入


def test_translate_raises_when_cli_missing(monkeypatch):
    """which 找不到 claude 時要給人話錯誤，不能讓 FileNotFoundError 裸奔。"""
    import pytest

    from video_translate.core.translator import claude_cli
    from video_translate.core.translator.base import TranslationError

    monkeypatch.setattr(claude_cli.shutil, "which", lambda _: None)
    engine = ClaudeCliEngine(EngineSettings())
    with pytest.raises(TranslationError, match="找不到 claude CLI"):
        engine.translate_chunk(["hello"], source_lang="en")
