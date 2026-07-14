"""core.model_store：GGUF 下載與續傳（httpx.MockTransport，不碰網路）。"""

from __future__ import annotations

import httpx
import pytest

from video_translate.core import model_store

_REPO = "mradermacher/Hunyuan-MT-7B-GGUF"
_FILE = "model.gguf"
_BODY = b"x" * 3000


@pytest.fixture(autouse=True)
def _tmp_gguf_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(model_store, "gguf_dir", lambda: tmp_path)
    return tmp_path


def _transport(status: int = 200, body: bytes = _BODY) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == f"/{_REPO}/resolve/main/{_FILE}"
        return httpx.Response(
            status, content=body, headers={"Content-Length": str(len(body))}
        )

    return httpx.MockTransport(handler)


class TestPaths:
    def test_gguf_path_under_dir(self, _tmp_gguf_dir):
        assert model_store.gguf_path(_FILE) == _tmp_gguf_dir / _FILE

    def test_has_gguf_false_when_missing(self):
        assert model_store.has_gguf(_FILE) is False

    def test_has_gguf_false_when_empty(self, _tmp_gguf_dir):
        (_tmp_gguf_dir / _FILE).write_bytes(b"")
        assert model_store.has_gguf(_FILE) is False

    def test_has_gguf_true(self, _tmp_gguf_dir):
        (_tmp_gguf_dir / _FILE).write_bytes(b"data")
        assert model_store.has_gguf(_FILE) is True


class TestFormatSize:
    def test_gb(self):
        assert model_store.format_size(4624950272) == "4.3 GB"

    def test_mb(self):
        assert model_store.format_size(512 << 20) == "512 MB"


class TestDownload:
    def test_success_writes_file_and_reports_progress(self, _tmp_gguf_dir):
        seen: list[tuple[int, int | None]] = []
        path = model_store.download_gguf(
            _REPO, _FILE, on_progress=lambda d, t: seen.append((d, t)), transport=_transport()
        )
        assert path.read_bytes() == _BODY
        assert not path.with_suffix(path.suffix + ".part").exists()
        assert seen[-1] == (len(_BODY), len(_BODY))

    def test_existing_file_skips_download(self, _tmp_gguf_dir):
        (_tmp_gguf_dir / _FILE).write_bytes(b"done")

        def handler(request: httpx.Request) -> httpx.Response:
            raise AssertionError("不該發出任何請求")

        path = model_store.download_gguf(
            _REPO, _FILE, transport=httpx.MockTransport(handler)
        )
        assert path.read_bytes() == b"done"

    def test_resume_sends_range_and_appends(self, _tmp_gguf_dir):
        part = _tmp_gguf_dir / f"{_FILE}.part"
        part.write_bytes(_BODY[:1000])
        rest = _BODY[1000:]

        def handler(request: httpx.Request) -> httpx.Response:
            assert request.headers["Range"] == "bytes=1000-"
            return httpx.Response(
                206, content=rest, headers={"Content-Length": str(len(rest))}
            )

        seen: list[tuple[int, int | None]] = []
        path = model_store.download_gguf(
            _REPO,
            _FILE,
            on_progress=lambda d, t: seen.append((d, t)),
            transport=httpx.MockTransport(handler),
        )
        assert path.read_bytes() == _BODY
        assert seen[-1] == (len(_BODY), len(_BODY))  # 進度含已存在的 offset

    def test_resume_restarts_when_server_ignores_range(self, _tmp_gguf_dir):
        part = _tmp_gguf_dir / f"{_FILE}.part"
        part.write_bytes(b"stale")
        # 伺服器回 200（不支援 Range）→ 重頭寫，不能殘留舊資料
        path = model_store.download_gguf(_REPO, _FILE, transport=_transport(200))
        assert path.read_bytes() == _BODY

    def test_cancel_raises_and_keeps_part(self, _tmp_gguf_dir):
        with pytest.raises(model_store.DownloadCancelled):
            model_store.download_gguf(
                _REPO, _FILE, should_cancel=lambda: True, transport=_transport()
            )
        assert not (_tmp_gguf_dir / _FILE).exists()

    def test_http_status_error_fails_without_retry(self):
        calls = {"n": 0}

        def handler(request: httpx.Request) -> httpx.Response:
            calls["n"] += 1
            return httpx.Response(404)

        with pytest.raises(model_store.DownloadError):
            model_store.download_gguf(_REPO, _FILE, transport=httpx.MockTransport(handler))
        assert calls["n"] == 1  # 4xx 重試無意義

    def test_connect_error_exhausts_retries(self, monkeypatch):
        monkeypatch.setattr(model_store, "_MAX_STALLED_RETRIES", 0)

        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("refused")

        with pytest.raises(model_store.DownloadError):
            model_store.download_gguf(_REPO, _FILE, transport=httpx.MockTransport(handler))

    def test_midstream_disconnect_resumes_and_completes(self, _tmp_gguf_dir, monkeypatch):
        """下載中途斷線：自動以 Range 從斷點續傳直到完成（實測 CDN 會 reset）。"""
        # 縮小 chunk：斷線前已收的 bytes 要先落盤，續傳點才是 1000
        monkeypatch.setattr(model_store, "_CHUNK_SIZE", 100)

        class _BrokenStream(httpx.SyncByteStream):
            def __iter__(self):
                yield _BODY[:1000]
                raise httpx.ReadError("connection reset by peer")

        calls: list[str | None] = []

        class _FlakyTransport(httpx.BaseTransport):
            def handle_request(self, request: httpx.Request) -> httpx.Response:
                calls.append(request.headers.get("Range"))
                if len(calls) == 1:
                    return httpx.Response(
                        200,
                        stream=_BrokenStream(),
                        headers={"Content-Length": str(len(_BODY))},
                    )
                rest = _BODY[1000:]
                return httpx.Response(
                    206, content=rest, headers={"Content-Length": str(len(rest))}
                )

        path = model_store.download_gguf(_REPO, _FILE, transport=_FlakyTransport())
        assert path.read_bytes() == _BODY
        assert calls == [None, "bytes=1000-"]
