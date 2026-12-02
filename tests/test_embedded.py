"""內置引擎測試：以假 llama_cpp 與 mock GPU 介面驗證雙後端推論流程，不載入真模型。"""

from __future__ import annotations

import json
import logging
import sys
import types
from types import SimpleNamespace

import httpx
import pytest

from video_translate.core import gpu_runtime, llama_server, model_store
from video_translate.core.translator import create_engine
from video_translate.core.translator import embedded as embedded_mod
from video_translate.core.translator.base import TranslationError
from video_translate.core.translator.embedded import EmbeddedEngine
from video_translate.core.translator.local import LocalEngine
from video_translate.core.types import EngineSettings


@pytest.fixture(autouse=True)
def _isolate_gpu_state(monkeypatch):
    """每支測試隔離模組級降級旗標，並預設為無 GPU 環境，避免依賴實機或未實作骨架。"""
    monkeypatch.setattr(embedded_mod, "_gpu_disabled_after_failure", False)
    monkeypatch.setattr(gpu_runtime, "gpu_available", lambda: False)
    monkeypatch.setattr(gpu_runtime, "runtime_needed", lambda: False)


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
        assert engine.backend is None
        out = engine.translate_chunk(["こんにちは", "ありがとう"], source_lang="ja")
        assert out == ["你好", "謝謝"]
        assert engine.backend == "cpu"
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


class TestGpuBackend:
    def test_selects_gpu_backend_and_delegates_to_local_engine(self, monkeypatch, tmp_path):
        """GPU 可用時透過 llama-server + LocalEngine 翻譯，請求確實送往 server.base_url。"""
        # 即使未安裝 llama-cpp-python，GPU 路徑仍應正常運作
        monkeypatch.setitem(sys.modules, "llama_cpp", None)
        monkeypatch.setattr(gpu_runtime, "gpu_available", lambda: True)
        monkeypatch.setattr(model_store, "gguf_dir", lambda: tmp_path)
        gguf = tmp_path / "fake.gguf"
        gguf.write_bytes(b"gguf")

        stop_called = False
        shutdown_called = False

        def fake_stop():
            nonlocal stop_called
            stop_called = True

        def fake_shutdown():
            nonlocal shutdown_called
            shutdown_called = True

        fake_server = SimpleNamespace(base_url="http://127.0.0.1:18765/v1", stop=fake_stop)
        get_server_calls: list = []

        def fake_get_server(model_path):
            get_server_calls.append(model_path)
            return fake_server

        monkeypatch.setattr(llama_server, "get_server", fake_get_server)
        monkeypatch.setattr(llama_server, "shutdown_server", fake_shutdown)
        release_calls: list[int] = []
        monkeypatch.setattr(llama_server, "release_server", lambda: release_calls.append(1))

        seen_requests: list[tuple[str, dict]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            seen_requests.append((str(request.url), body))
            text = body["messages"][0]["content"]
            reply = "翻譯：「你好」" if "hello" in text else "世界"
            return httpx.Response(200, json={"choices": [{"message": {"content": reply}}]})

        transport = httpx.MockTransport(handler)
        created_locals: list[LocalEngine] = []

        def make_local(settings: EngineSettings, **_kwargs) -> LocalEngine:
            inst = LocalEngine(settings, transport=transport)  # 改用 mock，不用正式碼傳入的 HTTPTransport
            created_locals.append(inst)
            return inst

        monkeypatch.setattr(embedded_mod, "LocalEngine", make_local)

        settings = EngineSettings(embedded_filename="fake.gguf", embedded_gpu=True)
        engine = EmbeddedEngine(settings)
        assert engine.backend is None

        out1 = engine.translate_chunk(["hello", "world"], source_lang="en")
        assert out1 == ["你好", "世界"]
        assert engine.backend == "gpu"
        assert get_server_calls == [gguf]

        # 第二次 translate_chunk 重用同一 LocalEngine，不重複呼叫 get_server
        out2 = engine.translate_chunk(["hello"], source_lang="en")
        assert out2 == ["你好"]
        assert len(get_server_calls) == 1
        assert len(created_locals) == 1

        # 驗證請求確實送往 server.base_url 且 model 為 hunyuan-mt
        assert len(seen_requests) == 3
        for url, body in seen_requests:
            assert url == "http://127.0.0.1:18765/v1/chat/completions"
            assert body["model"] == "hunyuan-mt"

        # close() 關閉內部 LocalEngine 的 httpx client，但不得停掉 llama-server
        engine.close()
        assert created_locals[0]._client.is_closed
        assert stop_called is False
        assert shutdown_called is False
        assert release_calls == [1]  # 登記的使用權釋放一次，交由閒置計時關閉
        # 重複 close() 安全無害，也不會重複釋放
        engine.close()
        assert release_calls == [1]

    def test_llama_server_error_falls_back_to_cpu_and_only_tries_once(
        self, fake_llama, monkeypatch, caplog
    ):
        """get_server 丟 LlamaServerError → 記警告、降級 CPU，後續新引擎也不再重試 GPU。"""
        monkeypatch.setattr(gpu_runtime, "gpu_available", lambda: True)
        attempts = 0

        def failing_get_server(model_path):
            nonlocal attempts
            attempts += 1
            raise llama_server.LlamaServerError("CUDA out of memory")

        monkeypatch.setattr(llama_server, "get_server", failing_get_server)

        _FakeLlama.replies = ["你好", "再見"]
        with caplog.at_level(logging.WARNING, logger=embedded_mod.__name__):
            engine1 = EmbeddedEngine(fake_llama)
            assert engine1.translate_chunk(["hello"], source_lang="en") == ["你好"]
            assert engine1.backend == "cpu"
            assert attempts == 1
            assert any("CUDA out of memory" in rec.message for rec in caplog.records)

            # 第二個工作建立新的 EmbeddedEngine：不應再嘗試呼叫 get_server
            engine2 = EmbeddedEngine(fake_llama)
            assert engine2.translate_chunk(["bye"], source_lang="en") == ["再見"]
            assert engine2.backend == "cpu"
            assert attempts == 1

    def test_embedded_gpu_false_always_uses_cpu(self, fake_llama, monkeypatch):
        """embedded_gpu=False 時即使 GPU 可用也絕不呼叫 llama-server，固定走 CPU。"""
        monkeypatch.setattr(gpu_runtime, "gpu_available", lambda: True)
        monkeypatch.setattr(
            llama_server,
            "get_server",
            lambda *a, **k: (_ for _ in ()).throw(AssertionError("embedded_gpu=False 不應啟動 GPU")),
        )
        fake_llama.embedded_gpu = False
        _FakeLlama.replies = ["你好"]

        engine = EmbeddedEngine(fake_llama)
        assert engine.translate_chunk(["hello"], source_lang="en") == ["你好"]
        assert engine.backend == "cpu"
        assert len(_FakeLlama.instances) == 1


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

    def test_ready_with_gpu_even_without_llama_cpp(self, monkeypatch, tmp_path):
        """GPU 可用時回 GPU 加速就緒訊息，且不要求安裝 llama-cpp-python。"""
        monkeypatch.setitem(sys.modules, "llama_cpp", None)
        monkeypatch.setattr(gpu_runtime, "gpu_available", lambda: True)
        monkeypatch.setattr(model_store, "gguf_dir", lambda: tmp_path)
        (tmp_path / "fake.gguf").write_bytes(b"gguf")

        ok, msg = EmbeddedEngine(EngineSettings(embedded_filename="fake.gguf")).health_check()
        assert ok is True
        assert msg == "內置引擎就緒（NVIDIA GPU 加速）"

    def test_gpu_ready_still_requires_gguf(self, monkeypatch, tmp_path):
        monkeypatch.setitem(sys.modules, "llama_cpp", None)
        monkeypatch.setattr(gpu_runtime, "gpu_available", lambda: True)
        monkeypatch.setattr(model_store, "gguf_dir", lambda: tmp_path / "empty")

        ok, msg = EmbeddedEngine(EngineSettings(embedded_filename="fake.gguf")).health_check()
        assert ok is False
        assert "尚未下載" in msg

    def test_runtime_needed_returns_ok_with_cpu_fallback_note(self, fake_llama, monkeypatch):
        """偵測到 NVIDIA GPU 但 GPU 元件未下載時回 True 並附註暫以 CPU 執行。"""
        monkeypatch.setattr(gpu_runtime, "gpu_available", lambda: False)
        monkeypatch.setattr(gpu_runtime, "runtime_needed", lambda: True)

        ok, msg = EmbeddedEngine(fake_llama).health_check()
        assert ok is True
        assert "偵測到 NVIDIA GPU，GPU 加速元件尚未下載，暫以 CPU 執行" in msg

    def test_embedded_gpu_false_ignores_gpu_and_checks_llama_cpp(self, monkeypatch):
        monkeypatch.setitem(sys.modules, "llama_cpp", None)
        monkeypatch.setattr(gpu_runtime, "gpu_available", lambda: True)
        monkeypatch.setattr(gpu_runtime, "runtime_needed", lambda: True)

        ok, msg = EmbeddedEngine(EngineSettings(embedded_gpu=False)).health_check()
        assert ok is False
        assert "llama-cpp-python" in msg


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
        from video_translate.core.translator.local import LocalEngine as _LocalEngine

        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
        monkeypatch.setattr(model_store, "gguf_dir", lambda: tmp_path / "empty")
        engine = create_engine("claude", EngineSettings())
        assert isinstance(engine._secondary, _LocalEngine)
