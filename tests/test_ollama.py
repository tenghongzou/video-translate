"""core.ollama：Ollama 偵測、模型查詢、自動 pull（httpx.MockTransport，不碰網路）。"""

from __future__ import annotations

import json

import httpx
import pytest

from video_translate.core import ollama


def _json_transport(routes: dict[str, httpx.Response]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        return routes.get(request.url.path, httpx.Response(404))

    return httpx.MockTransport(handler)


class TestApiRoot:
    def test_strips_v1(self):
        assert ollama.api_root("http://localhost:11434/v1") == "http://localhost:11434"

    def test_strips_trailing_slash(self):
        assert ollama.api_root("http://localhost:11434/v1/") == "http://localhost:11434"

    def test_no_v1_unchanged(self):
        assert ollama.api_root("http://localhost:11434") == "http://localhost:11434"


class TestIsOllama:
    def test_true_when_version_endpoint_responds(self):
        transport = _json_transport(
            {"/api/version": httpx.Response(200, json={"version": "0.9.0"})}
        )
        assert ollama.is_ollama("http://localhost:11434/v1", transport) is True

    def test_false_on_404(self):
        assert ollama.is_ollama("http://localhost:11434/v1", _json_transport({})) is False

    def test_false_on_connect_error(self):
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("refused")

        assert (
            ollama.is_ollama("http://localhost:11434/v1", httpx.MockTransport(handler)) is False
        )


class TestHasModel:
    def _transport(self, names: list[str]) -> httpx.MockTransport:
        payload = {"models": [{"name": n} for n in names]}
        return _json_transport({"/api/tags": httpx.Response(200, json=payload)})

    def test_bare_name_matches_latest_tag(self):
        transport = self._transport(["hunyuan-mt:latest"])
        assert ollama.has_model("http://localhost:11434/v1", "hunyuan-mt", transport) is True

    def test_exact_tag_match(self):
        transport = self._transport(["hunyuan-mt:q4"])
        assert ollama.has_model("http://localhost:11434/v1", "hunyuan-mt:q4", transport) is True

    def test_different_tag_not_matched(self):
        transport = self._transport(["hunyuan-mt:latest"])
        assert ollama.has_model("http://localhost:11434/v1", "hunyuan-mt:q4", transport) is False

    def test_missing_model(self):
        transport = self._transport(["llama3:latest"])
        assert ollama.has_model("http://localhost:11434/v1", "hunyuan-mt", transport) is False

    def test_false_when_server_down(self):
        assert ollama.has_model("http://localhost:11434/v1", "hunyuan-mt", _json_transport({})) is False


class TestFormatProgress:
    def test_percent_and_sizes(self):
        text = ollama.format_progress("pulling abc", 2 << 30, 4 << 30)
        assert "50%" in text and "2.0 GB" in text and "4.0 GB" in text

    def test_status_only_when_no_total(self):
        assert ollama.format_progress("pulling manifest", None, None) == "pulling manifest"


def _pull_transport(events: list[dict]) -> httpx.MockTransport:
    body = "\n".join(json.dumps(e) for e in events).encode()

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/pull"
        assert json.loads(request.read())["model"] == "hunyuan-mt"
        return httpx.Response(200, content=body)

    return httpx.MockTransport(handler)


class TestPullModel:
    def test_success_reports_progress(self):
        events = [
            {"status": "pulling manifest"},
            {"status": "pulling abc", "completed": 1, "total": 2},
            {"status": "success"},
        ]
        seen: list[str] = []
        ollama.pull_model(
            "http://localhost:11434/v1",
            "hunyuan-mt",
            on_progress=lambda s, c, t: seen.append(s),
            transport=_pull_transport(events),
        )
        assert seen == ["pulling manifest", "pulling abc", "success"]

    def test_error_line_raises(self):
        events = [{"status": "pulling manifest"}, {"error": "model not found"}]
        with pytest.raises(ollama.OllamaError, match="model not found"):
            ollama.pull_model(
                "http://localhost:11434/v1", "hunyuan-mt", transport=_pull_transport(events)
            )

    def test_http_error_raises_ollama_error(self):
        transport = httpx.MockTransport(lambda request: httpx.Response(500))
        with pytest.raises(ollama.OllamaError):
            ollama.pull_model("http://localhost:11434/v1", "hunyuan-mt", transport=transport)

    def test_cancel_raises(self):
        events = [{"status": "pulling manifest"}, {"status": "success"}]
        with pytest.raises(ollama.PullCancelled):
            ollama.pull_model(
                "http://localhost:11434/v1",
                "hunyuan-mt",
                should_cancel=lambda: True,
                transport=_pull_transport(events),
            )
