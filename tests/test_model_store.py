"""core.model_store：GGUF 下載與續傳（httpx.MockTransport，不碰網路）。"""

from __future__ import annotations

import threading
import time
from pathlib import Path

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

    def test_cancel_while_waiting_for_lock(self, _tmp_gguf_dir, monkeypatch):
        """等鎖期間也要能取消，不能無限期硬等。"""
        from filelock import FileLock

        monkeypatch.setattr(model_store, "_LOCK_POLL_SECONDS", 0.05)
        holder = FileLock(str(_tmp_gguf_dir / _FILE) + ".lock")
        holder.acquire()
        try:
            checks = {"n": 0}

            def cancel() -> bool:
                checks["n"] += 1
                return checks["n"] > 2  # 前兩次輪詢不取消，確認有進入等待

            with pytest.raises(model_store.DownloadCancelled):
                model_store.download_gguf(
                    _REPO, _FILE, should_cancel=cancel, transport=_transport()
                )
        finally:
            holder.release()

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


class TestIntegrity:
    """rename 前的大小驗證、416 自救、If-Range 續傳。"""

    def test_short_body_resumes_until_complete(self, _tmp_gguf_dir):
        """回應「正常結束」但少於 Content-Length（chunked/代理提早關閉）
        → 不得 rename，改從斷點續傳到補齊為止。"""

        class _ShortStream(httpx.SyncByteStream):
            def __iter__(self):
                yield _BODY[:1000]  # 宣告全長卻只給 1000 bytes

        calls: list[str | None] = []

        class _Transport(httpx.BaseTransport):
            def handle_request(self, request: httpx.Request) -> httpx.Response:
                calls.append(request.headers.get("Range"))
                if len(calls) == 1:
                    return httpx.Response(
                        200,
                        stream=_ShortStream(),
                        headers={"Content-Length": str(len(_BODY))},
                    )
                rest = _BODY[1000:]
                return httpx.Response(
                    206, content=rest, headers={"Content-Length": str(len(rest))}
                )

        path = model_store.download_gguf(_REPO, _FILE, transport=_Transport())
        assert path.read_bytes() == _BODY
        assert calls == [None, "bytes=1000-"]

    def test_persistent_short_body_raises(self, monkeypatch):
        """大小永遠補不齊（每次續傳都拿到 0 bytes）→ 最終報大小不符。"""
        monkeypatch.setattr(model_store, "_MAX_STALLED_RETRIES", 1)
        monkeypatch.setattr(model_store.time, "sleep", lambda s: None)

        class _EmptyStream(httpx.SyncByteStream):
            def __iter__(self):
                yield b""

        class _Transport(httpx.BaseTransport):
            def handle_request(self, request: httpx.Request) -> httpx.Response:
                status = 206 if "Range" in request.headers else 200
                return httpx.Response(
                    status,
                    stream=_EmptyStream(),
                    headers={"Content-Length": str(len(_BODY))},
                )

        with pytest.raises(model_store.DownloadError, match="大小不符"):
            model_store.download_gguf(_REPO, _FILE, transport=_Transport())

    def test_416_with_complete_part_finishes(self, _tmp_gguf_dir):
        """上次下載完成但 rename 前中斷：續傳收到 416、HEAD 大小相符
        → 直接把 .part 轉正，不必重下 4.3 GB。"""
        part = _tmp_gguf_dir / f"{_FILE}.part"
        part.write_bytes(_BODY)

        def handler(request: httpx.Request) -> httpx.Response:
            if request.method == "HEAD":
                return httpx.Response(200, headers={"Content-Length": str(len(_BODY))})
            return httpx.Response(416)

        path = model_store.download_gguf(_REPO, _FILE, transport=httpx.MockTransport(handler))
        assert path.read_bytes() == _BODY
        assert not part.exists()

    def test_416_with_stale_part_restarts(self, _tmp_gguf_dir):
        """416 但 .part 大小與遠端不符（遠端已變更）→ 砍掉 .part 重頭下載，
        不再每次重試都 416 永久卡死。"""
        part = _tmp_gguf_dir / f"{_FILE}.part"
        part.write_bytes(b"z" * 5000)  # 比遠端檔還大的舊 .part

        def handler(request: httpx.Request) -> httpx.Response:
            if request.method == "HEAD":
                return httpx.Response(200, headers={"Content-Length": str(len(_BODY))})
            if "Range" in request.headers:
                return httpx.Response(416)
            return httpx.Response(
                200, content=_BODY, headers={"Content-Length": str(len(_BODY))}
            )

        path = model_store.download_gguf(_REPO, _FILE, transport=httpx.MockTransport(handler))
        assert path.read_bytes() == _BODY

    def test_resume_sends_if_range_from_saved_etag(self, _tmp_gguf_dir, monkeypatch):
        """首次回應的 ETag 要存起來，斷線續傳時帶 If-Range 驗證遠端未變更。"""
        monkeypatch.setattr(model_store, "_CHUNK_SIZE", 100)

        class _BrokenStream(httpx.SyncByteStream):
            def __iter__(self):
                yield _BODY[:1000]
                raise httpx.ReadError("connection reset")

        seen_if_range: list[str | None] = []

        class _Transport(httpx.BaseTransport):
            def handle_request(self, request: httpx.Request) -> httpx.Response:
                if "Range" not in request.headers:
                    return httpx.Response(
                        200,
                        stream=_BrokenStream(),
                        headers={"Content-Length": str(len(_BODY)), "ETag": '"v1"'},
                    )
                seen_if_range.append(request.headers.get("If-Range"))
                rest = _BODY[1000:]
                return httpx.Response(
                    206, content=rest, headers={"Content-Length": str(len(rest))}
                )

        path = model_store.download_gguf(_REPO, _FILE, transport=_Transport())
        assert path.read_bytes() == _BODY
        assert seen_if_range == ['"v1"']
        # 完成後 sidecar 一併清掉
        assert not (_tmp_gguf_dir / f"{_FILE}.part.etag").exists()

    def test_whisper_file_list_blocks_windows_path_escape(self, _tmp_whisper_dir):
        """HF API 回應的檔名含反斜線/磁碟機字首 → 不得寫出目標目錄外。"""
        repo = "Systran/faster-whisper-large-v3"
        evil = ["..\\..\\evil.bin", "C:\\evil.bin", "a:b.bin"]

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == f"/api/models/{repo}":
                siblings = [{"rfilename": n} for n in ("model.bin", *evil)]
                return httpx.Response(200, json={"siblings": siblings})
            return httpx.Response(
                200, content=b"w", headers={"Content-Length": "1"}
            )

        names = model_store._list_whisper_files(repo, httpx.MockTransport(handler))
        assert names == ["model.bin"]


class TestConcurrentDownload:
    """檔案鎖串行化：兩方同時 download_gguf 只發生一次實際下載。"""

    def test_two_threads_single_actual_download(self, _tmp_gguf_dir, monkeypatch):
        monkeypatch.setattr(model_store, "_LOCK_POLL_SECONDS", 0.05)
        gate = threading.Event()  # 卡住持鎖方的串流，確保另一方進入等鎖
        calls = {"n": 0}

        class _GatedStream(httpx.SyncByteStream):
            def __iter__(self):
                yield _BODY[:1000]
                gate.wait(timeout=5)
                yield _BODY[1000:]

        class _CountingTransport(httpx.BaseTransport):
            def handle_request(self, request: httpx.Request) -> httpx.Response:
                calls["n"] += 1
                return httpx.Response(
                    200, stream=_GatedStream(), headers={"Content-Length": str(len(_BODY))}
                )

        results: list[Path] = []
        errors: list[Exception] = []

        def worker() -> None:
            try:
                results.append(
                    model_store.download_gguf(_REPO, _FILE, transport=_CountingTransport())
                )
            except Exception as exc:  # noqa: BLE001 - 收集後在主執行緒斷言
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(2)]
        for t in threads:
            t.start()
        time.sleep(0.3)  # 讓等待方實際跑幾輪等鎖輪詢
        gate.set()
        for t in threads:
            t.join(timeout=10)

        assert errors == []
        assert calls["n"] == 1  # 只有一方實際發出請求下載
        dest = _tmp_gguf_dir / _FILE
        assert results == [dest, dest]
        assert dest.read_bytes() == _BODY
        assert not (_tmp_gguf_dir / f"{_FILE}.part").exists()

    def test_waiter_reports_part_progress_and_skips_when_done(
        self, _tmp_gguf_dir, monkeypatch
    ):
        """等鎖期間回報對方 .part 大小；取鎖後發現已完成則直接回傳、不發請求。"""
        from filelock import FileLock

        monkeypatch.setattr(model_store, "_LOCK_POLL_SECONDS", 0.05)
        part = _tmp_gguf_dir / f"{_FILE}.part"
        part.write_bytes(b"y" * 1234)  # 模擬持鎖方已下載的部分
        seen: list[tuple[int, int | None]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            raise AssertionError("等待方不該發出任何請求")

        holder = FileLock(str(_tmp_gguf_dir / _FILE) + ".lock")
        holder.acquire()
        result: list[Path] = []
        t = threading.Thread(
            target=lambda: result.append(
                model_store.download_gguf(
                    _REPO,
                    _FILE,
                    on_progress=lambda d, total: seen.append((d, total)),
                    transport=httpx.MockTransport(handler),
                )
            )
        )
        t.start()
        # 等到等待方至少回報過一次「對方 .part 進度」
        deadline = time.time() + 5
        while not seen and time.time() < deadline:
            time.sleep(0.02)
        # 模擬持鎖方完成下載後釋放鎖
        part.replace(_tmp_gguf_dir / _FILE)
        holder.release()
        t.join(timeout=10)

        assert result == [_tmp_gguf_dir / _FILE]
        assert (1234, None) in seen  # 等待期間看得到對方的下載進展
        assert (_tmp_gguf_dir / _FILE).read_bytes() == b"y" * 1234


# ---- whisper 模型（多檔 repo）下載 ----


_WHISPER_FILES = {
    "config.json": b'{"model_type": "whisper"}',
    "tokenizer.json": b"{}",
    "vocabulary.txt": b"a\nb\n",
    "model.bin": b"w" * 2000,
}


@pytest.fixture()
def _tmp_whisper_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(
        model_store, "whisper_dir", lambda name: tmp_path / "whisper" / name
    )
    return tmp_path / "whisper"


def _whisper_transport(files: dict[str, bytes] = _WHISPER_FILES) -> httpx.MockTransport:
    repo = "Systran/faster-whisper-large-v3"

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == f"/api/models/{repo}":
            siblings = [{"rfilename": n} for n in (*files, ".gitattributes", "README.md")]
            return httpx.Response(200, json={"siblings": siblings})
        for name, body in files.items():
            if path == f"/{repo}/resolve/main/{name}":
                return httpx.Response(
                    200, content=body, headers={"Content-Length": str(len(body))}
                )
        return httpx.Response(404)

    return httpx.MockTransport(handler)


class TestDownloadWhisper:
    def test_downloads_all_files_and_marks_complete(self, _tmp_whisper_dir):
        seen: list[str] = []
        path = model_store.download_whisper(
            "large-v3",
            on_progress=lambda name, done, total: seen.append(name),
            transport=_whisper_transport(),
        )
        for name, body in _WHISPER_FILES.items():
            assert (path / name).read_bytes() == body
        assert model_store.has_whisper("large-v3")
        # dotfile 與 README 不下載；model.bin 排最後（小檔先就位）
        assert not (path / ".gitattributes").exists()
        assert not (path / "README.md").exists()
        assert seen[-1] == "model.bin"

    def test_complete_marker_skips_download(self, _tmp_whisper_dir):
        dest = model_store.whisper_dir("large-v3")
        dest.mkdir(parents=True)
        (dest / ".complete").touch()

        def handler(request: httpx.Request) -> httpx.Response:
            raise AssertionError("不應發出任何請求")

        path = model_store.download_whisper(
            "large-v3", transport=httpx.MockTransport(handler)
        )
        assert path == dest

    def test_repo_without_model_bin_fails(self, _tmp_whisper_dir):
        files = {"config.json": b"{}"}
        with pytest.raises(model_store.DownloadError, match="model.bin"):
            model_store.download_whisper("large-v3", transport=_whisper_transport(files))

    def test_api_error_raises_download_error(self, _tmp_whisper_dir):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(500)

        with pytest.raises(model_store.DownloadError, match="檔案清單"):
            model_store.download_whisper("large-v3", transport=httpx.MockTransport(handler))

    def test_cancel_mid_download_keeps_partial(self, _tmp_whisper_dir):
        with pytest.raises(model_store.DownloadCancelled):
            model_store.download_whisper(
                "large-v3",
                should_cancel=lambda: True,
                transport=_whisper_transport(),
            )
        assert not model_store.has_whisper("large-v3")  # 未完成不得標記 complete

    def test_full_repo_id(self, _tmp_whisper_dir):
        assert model_store.whisper_repo("myorg/my-whisper") == "myorg/my-whisper"
        assert (
            model_store.whisper_repo("large-v3") == "Systran/faster-whisper-large-v3"
        )
