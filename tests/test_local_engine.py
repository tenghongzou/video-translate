"""LocalEngine 的 HTTP 路徑：重試/退避、錯誤包裝、health_check（MockTransport，不碰網路）。"""

from __future__ import annotations

import json

import httpx
import pytest

from video_translate.core.translator.base import TranslationError
from video_translate.core.translator.local import LocalEngine
from video_translate.core.types import EngineSettings


def _chat_response(content: str) -> httpx.Response:
    return httpx.Response(
        200, json={"choices": [{"message": {"content": content}}]}
    )


def _engine(handler) -> LocalEngine:
    return LocalEngine(EngineSettings(), transport=httpx.MockTransport(handler))


def test_translate_line_success() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        assert payload["model"] == EngineSettings().local_model
        assert "こんにちは" in payload["messages"][0]["content"]
        return _chat_response("你好")

    assert _engine(handler).translate_chunk(["こんにちは"], source_lang="ja") == ["你好"]


def test_retry_with_backoff_then_success(monkeypatch) -> None:
    """前兩次失敗（連線錯誤、500）→ 退避 1s、2s 後第三次成功。"""
    from video_translate.core.translator import local as local_mod

    sleeps: list[float] = []
    monkeypatch.setattr(local_mod.time, "sleep", lambda s: sleeps.append(s))

    attempts: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(1)
        if len(attempts) == 1:
            raise httpx.ConnectError("connection refused")
        if len(attempts) == 2:
            return httpx.Response(500)
        return _chat_response("你好")

    assert _engine(handler).translate_chunk(["hello"], source_lang="en") == ["你好"]
    assert len(attempts) == 3
    assert sleeps == [1, 2]


def test_all_retries_fail_raises_translation_error(monkeypatch) -> None:
    from video_translate.core.translator import local as local_mod

    monkeypatch.setattr(local_mod.time, "sleep", lambda s: None)

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    with pytest.raises(TranslationError, match="自訂引擎翻譯失敗"):
        _engine(handler).translate_chunk(["hello"], source_lang="en")


def test_malformed_response_retries(monkeypatch) -> None:
    """回應缺 choices 也算失敗（KeyError），會走同一條重試路徑。"""
    from video_translate.core.translator import local as local_mod

    monkeypatch.setattr(local_mod.time, "sleep", lambda s: None)
    attempts: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(1)
        if len(attempts) < 3:
            return httpx.Response(200, json={"unexpected": True})
        return _chat_response("你好")

    assert _engine(handler).translate_chunk(["hello"], source_lang="en") == ["你好"]
    assert len(attempts) == 3


def test_translate_chunk_parallel_preserves_order() -> None:
    """批內並發送出（執行緒池）仍須依輸入順序回傳譯文。"""

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        # prompt 尾端是原文行（build_prompt 的 {text}）
        source = payload["messages"][0]["content"].rsplit("\n\n", 1)[1]
        return _chat_response(f"譯{source}")

    lines = [f"第{i}句原文內容" for i in range(10)]
    out = _engine(handler).translate_chunk(lines, source_lang="ja")
    assert out == [f"譯{line}" for line in lines]
    model = EngineSettings().local_model

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/models")
        return httpx.Response(200, json={"data": [{"id": model}]})

    ok, message = _engine(handler).health_check()
    assert ok
    assert model in message


def test_health_check_connection_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    ok, message = _engine(handler).health_check()
    assert not ok
    assert "無法連線" in message


def test_health_check_model_missing() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"id": "other-model"}]})

    ok, message = _engine(handler).health_check()
    assert not ok
    assert "找不到模型" in message


def test_health_check_rejects_substring_false_positive() -> None:
    """短模型名只是別的 id 的子字串 → 不得誤判為存在（舊子字串比對的迴歸）。"""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"id": "my-llama-model:latest"}]})

    engine = LocalEngine(
        EngineSettings(local_model="llama"), transport=httpx.MockTransport(handler)
    )
    ok, _ = engine.health_check()
    assert not ok


def test_health_check_accepts_tagged_variant() -> None:
    """設定 llama3、伺服器列出 llama3:latest → 視為存在。"""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"id": "llama3:latest"}]})

    engine = LocalEngine(
        EngineSettings(local_model="llama3"), transport=httpx.MockTransport(handler)
    )
    ok, _ = engine.health_check()
    assert ok
