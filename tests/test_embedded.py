"""內置引擎測試：以假 llama_cpp 模組驗證推論流程，不載入真模型。"""

from __future__ import annotations

import sys
import types

import pytest

from video_translate.core import model_store
from video_translate.core.translator import create_engine
from video_translate.core.translator.base import TranslationError
from video_translate.core.translator.embedded import EmbeddedEngine
from video_translate.core.types import EngineSettings


class _FakeLlama:
    """記錄收到的 prompt，依預設回應序列回覆。"""

    instances: list["_FakeLlama"] = []
    replies: list[str] = []

    def __init__(self, **kwargs) -> None:
        self.kwargs = kwargs
        self.prompts: list[str] = []
        _FakeLlama.instances.append(self)

    def create_chat_completion(self, messages, **kwargs):
        self.prompts.append(messages[0]["content"])
        reply = _FakeLlama.replies.pop(0) if _FakeLlama.replies else ""
        return {"choices": [{"message": {"content": reply}}]}


@pytest.fixture
def fake_llama(monkeypatch, tmp_path):
    """注入假 llama_cpp 模組並備妥假模型檔。"""
    _FakeLlama.instances = []
    _FakeLlama.replies = []
    module = types.ModuleType("llama_cpp")
    module.Llama = _FakeLlama
    monkeypatch.setitem(sys.modules, "llama_cpp", module)
    monkeypatch.setattr(model_store, "gguf_dir", lambda: tmp_path)
    settings = EngineSettings(embedded_filename="fake.gguf")
    (tmp_path / "fake.gguf").write_bytes(b"gguf")
    return settings


class TestTranslateChunk:
    def test_translates_line_by_line(self, fake_llama):
        _FakeLlama.replies = ["你好", "謝謝"]
        engine = EmbeddedEngine(fake_llama)
        out = engine.translate_chunk(["こんにちは", "ありがとう"], source_lang="ja")
        assert out == ["你好", "謝謝"]
        # 單一模型實例、逐行各一個 prompt，且 prompt 含原文
        assert len(_FakeLlama.instances) == 1
        llama = _FakeLlama.instances[0]
        assert len(llama.prompts) == 2
        assert "こんにちは" in llama.prompts[0]

    def test_cleans_response_prefix_and_quotes(self, fake_llama):
        _FakeLlama.replies = ["翻譯：「你好」"]
        engine = EmbeddedEngine(fake_llama)
        assert engine.translate_chunk(["hello"], source_lang="en") == ["你好"]

    def test_empty_reply_falls_back_to_source(self, fake_llama):
        _FakeLlama.replies = ["   "]
        engine = EmbeddedEngine(fake_llama)
        assert engine.translate_chunk(["hello"], source_lang="en") == ["hello"]

    def test_model_loaded_with_gpu_offload(self, fake_llama):
        _FakeLlama.replies = ["嗨"]
        EmbeddedEngine(fake_llama).translate_chunk(["hi"], source_lang="en")
        kwargs = _FakeLlama.instances[0].kwargs
        assert kwargs["n_gpu_layers"] == -1
        assert kwargs["model_path"].endswith("fake.gguf")

    def test_inference_error_wrapped(self, fake_llama):
        engine = EmbeddedEngine(fake_llama)
        engine._llama = _FakeLlama()
        engine._llama.create_chat_completion = lambda *a, **k: (_ for _ in ()).throw(
            RuntimeError("boom")
        )
        with pytest.raises(TranslationError):
            engine.translate_chunk(["hi"], source_lang="en")


class TestHealthCheck:
    def test_missing_llama_cpp(self, monkeypatch):
        monkeypatch.setitem(sys.modules, "llama_cpp", None)  # import 會炸
        ok, msg = EmbeddedEngine(EngineSettings()).health_check()
        assert ok is False
        assert "llama-cpp-python" in msg

    def test_missing_model_file(self, fake_llama, monkeypatch, tmp_path):
        monkeypatch.setattr(model_store, "gguf_dir", lambda: tmp_path / "empty")
        ok, msg = EmbeddedEngine(fake_llama).health_check()
        assert ok is False
        assert "尚未下載" in msg

    def test_ready(self, fake_llama):
        ok, msg = EmbeddedEngine(fake_llama).health_check()
        assert ok is True
        assert "fake.gguf" in msg


class TestFactory:
    def test_create_embedded(self):
        engine = create_engine("embedded", EngineSettings())
        assert isinstance(engine, EmbeddedEngine)

    def test_claude_fallback_prefers_embedded_when_model_present(
        self, fake_llama, monkeypatch
    ):
        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
        engine = create_engine("claude", fake_llama)
        assert isinstance(engine._secondary, EmbeddedEngine)

    def test_claude_fallback_uses_local_without_model(self, monkeypatch, tmp_path):
        from video_translate.core.translator.local import LocalEngine

        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
        monkeypatch.setattr(model_store, "gguf_dir", lambda: tmp_path / "empty")
        engine = create_engine("claude", EngineSettings())
        assert isinstance(engine._secondary, LocalEngine)
