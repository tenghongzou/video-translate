"""core.llama_server：llama-server 子行程管理與單例（假 popen + MockTransport）。"""

from __future__ import annotations

import subprocess
import threading
import time
from pathlib import Path

import httpx
import pytest

from video_translate.core import gpu_runtime, llama_server


class _FakeProcess:
    """可控制 poll／terminate／kill／wait 行為的假 subprocess.Popen 物件。"""

    def __init__(
        self,
        *,
        exit_code: int | None = None,
        exit_after_polls: int | None = None,
        ignore_terminate: bool = False,
    ) -> None:
        self._exit_code = exit_code
        self._exit_after_polls = exit_after_polls
        self._ignore_terminate = ignore_terminate
        self.poll_calls = 0
        self.terminated = 0
        self.killed = 0
        self.wait_timeouts: list[float | None] = []

    def poll(self) -> int | None:
        self.poll_calls += 1
        if (
            self._exit_code is None
            and self._exit_after_polls is not None
            and self.poll_calls >= self._exit_after_polls
        ):
            self._exit_code = 1
        return self._exit_code

    def terminate(self) -> None:
        self.terminated += 1
        if not self._ignore_terminate:
            self._exit_code = 0

    def kill(self) -> None:
        self.killed += 1
        self._exit_code = -9

    def wait(self, timeout: float | None = None) -> int:
        self.wait_timeouts.append(timeout)
        if self._exit_code is None:
            raise subprocess.TimeoutExpired(cmd=["llama-server.exe"], timeout=timeout or 0)
        return self._exit_code


@pytest.fixture(autouse=True)
def _isolate_server(tmp_path, monkeypatch):
    """隔離 log 目錄、加快輪詢速度，並於每次測試前後清理單例。"""
    monkeypatch.setattr("platformdirs.user_log_dir", lambda appname: str(tmp_path / "logs"))
    monkeypatch.setattr(llama_server, "_HEALTH_POLL_INTERVAL", 0.01)
    llama_server.shutdown_server()
    yield
    llama_server.shutdown_server()


class TestLlamaServerLifecycle:
    def test_start_waits_for_503_then_200_and_sets_base_url(self, tmp_path):
        captured: dict[str, object] = {}
        proc = _FakeProcess()

        def fake_popen(cmd, **kwargs):
            captured["cmd"] = cmd
            captured["kwargs"] = kwargs
            return proc

        responses = [
            httpx.ConnectError("not listening yet"),
            httpx.Response(503, json={"status": "loading model"}),
            httpx.Response(503, json={"status": "loading model"}),
            httpx.Response(200, json={"status": "ok"}),
        ]
        seen_urls: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen_urls.append(str(request.url))
            item = responses.pop(0)
            if isinstance(item, Exception):
                raise item
            return item

        exe = tmp_path / "llama-server.exe"
        model = tmp_path / "Hunyuan-MT-7B.gguf"
        srv = llama_server.LlamaServer(
            exe,
            model,
            parallel=4,
            ctx_per_slot=2048,
            startup_timeout=5.0,
            transport=httpx.MockTransport(handler),
            popen=fake_popen,
        )

        srv.start()
        try:
            assert srv.is_running() is True
            assert srv.base_url.startswith("http://127.0.0.1:")
            assert srv.base_url.endswith("/v1")
            port = srv.base_url.removeprefix("http://127.0.0.1:").removesuffix("/v1")

            assert captured["cmd"] == [
                str(exe),
                "-m",
                str(model),
                "-ngl",
                "99",
                "-c",
                "8192",
                "--parallel",
                "4",
                "--host",
                "127.0.0.1",
                "--port",
                port,
            ]
            kwargs = captured["kwargs"]
            assert isinstance(kwargs, dict)
            assert kwargs["stderr"] == subprocess.STDOUT
            if llama_server.sys.platform == "win32":
                assert kwargs["creationflags"] == subprocess.CREATE_NO_WINDOW

            assert seen_urls == [f"http://127.0.0.1:{port}/health"] * 4
            assert (tmp_path / "logs" / "llama-server.log").is_file()
        finally:
            srv.stop()

        assert srv.is_running() is False
        assert proc.terminated == 1
        assert proc.killed == 0

    def test_base_url_before_start_raises(self, tmp_path):
        srv = llama_server.LlamaServer(tmp_path / "llama-server.exe", tmp_path / "m.gguf")
        assert srv.is_running() is False
        with pytest.raises(llama_server.LlamaServerError):
            _ = srv.base_url

    def test_process_exits_early_stops_and_includes_log_tail(self, tmp_path):
        proc = _FakeProcess(exit_after_polls=2)

        def fake_popen(cmd, **kwargs):
            # 寫入 15 行 log，驗證錯誤訊息附上最後 10 行
            lines = "\n".join(f"log line {i}" for i in range(1, 16)) + "\n"
            kwargs["stdout"].write(lines.encode("utf-8"))
            kwargs["stdout"].flush()
            return proc

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(503)

        srv = llama_server.LlamaServer(
            tmp_path / "llama-server.exe",
            tmp_path / "m.gguf",
            startup_timeout=5.0,
            transport=httpx.MockTransport(handler),
            popen=fake_popen,
        )

        with pytest.raises(llama_server.LlamaServerError) as exc_info:
            srv.start()

        msg = str(exc_info.value)
        assert "退出碼 1" in msg
        assert "log line 15" in msg
        assert "log line 6" in msg
        assert "log line 5" not in msg  # 只附最後 10 行
        assert srv.is_running() is False

    def test_startup_timeout_stops_process_and_includes_log(self, tmp_path):
        proc = _FakeProcess()

        def fake_popen(cmd, **kwargs):
            kwargs["stdout"].write(b"loading tensors...\nstill loading\n")
            kwargs["stdout"].flush()
            return proc

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(503)

        srv = llama_server.LlamaServer(
            tmp_path / "llama-server.exe",
            tmp_path / "m.gguf",
            startup_timeout=0.05,
            transport=httpx.MockTransport(handler),
            popen=fake_popen,
        )

        with pytest.raises(llama_server.LlamaServerError) as exc_info:
            srv.start()

        msg = str(exc_info.value)
        assert "逾時" in msg
        assert "still loading" in msg
        assert proc.terminated == 1
        assert srv.is_running() is False

    def test_stop_is_idempotent_and_kills_on_wait_timeout(self, tmp_path):
        proc = _FakeProcess(ignore_terminate=True)

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200)

        srv = llama_server.LlamaServer(
            tmp_path / "llama-server.exe",
            tmp_path / "m.gguf",
            transport=httpx.MockTransport(handler),
            popen=lambda cmd, **kwargs: proc,
        )
        srv.start()
        assert srv.is_running() is True

        srv.stop()
        assert proc.terminated == 1
        assert proc.killed == 1
        assert proc.wait_timeouts[0] == 5.0
        assert srv.is_running() is False

        # 重複呼叫 stop() 不得再 terminate / kill 或拋錯
        srv.stop()
        srv.stop()
        assert proc.terminated == 1
        assert proc.killed == 1

    def test_popen_oserror_raises_llama_server_error(self, tmp_path):
        def broken_popen(cmd, **kwargs):
            raise FileNotFoundError("llama-server.exe missing")

        srv = llama_server.LlamaServer(
            tmp_path / "missing.exe",
            tmp_path / "m.gguf",
            popen=broken_popen,
        )
        with pytest.raises(llama_server.LlamaServerError, match="無法啟動"):
            srv.start()
        assert srv.is_running() is False


class TestSingleton:
    def test_get_server_reuses_same_model_and_switches_model(self, tmp_path, monkeypatch):
        created: list[_FakeServer] = []

        class _FakeServer:
            def __init__(self, exe: Path, model_path: Path) -> None:
                self.exe = exe
                self.model_path = model_path
                self.running = False
                self.started = 0
                self.stopped = 0
                created.append(self)

            def start(self) -> None:
                self.started += 1
                self.running = True

            def is_running(self) -> bool:
                return self.running

            def stop(self) -> None:
                self.stopped += 1
                self.running = False

            @property
            def base_url(self) -> str:
                return "http://127.0.0.1:9999/v1"

        exe = tmp_path / "llama-server.exe"
        monkeypatch.setattr(gpu_runtime, "server_exe", lambda: exe)
        monkeypatch.setattr(llama_server, "LlamaServer", _FakeServer)

        model_a = tmp_path / "model_a.gguf"
        model_b = tmp_path / "model_b.gguf"

        s1 = llama_server.get_server(model_a)
        s2 = llama_server.get_server(model_a)
        assert s1 is s2
        assert len(created) == 1
        assert s1.exe == exe

        # 換模型時須先停掉舊單例再建立新單例
        s3 = llama_server.get_server(model_b)
        assert s3 is not s1
        assert s1.stopped == 1
        assert s3.is_running() is True
        assert len(created) == 2

        # 子行程意外死掉後再呼叫同模型，應重新啟動
        s3.running = False
        s4 = llama_server.get_server(model_b)
        assert s4 is not s3
        assert s3.stopped == 1
        assert len(created) == 3

        llama_server.shutdown_server()
        assert s4.stopped == 1
        # 重複呼叫 shutdown_server 無副作用
        llama_server.shutdown_server()
        assert s4.stopped == 1

    def test_get_server_start_failure_keeps_singleton_none(self, tmp_path, monkeypatch):
        attempts = {"n": 0}

        class _FlakyServer:
            def __init__(self, exe: Path, model_path: Path) -> None:
                self.running = False

            def start(self) -> None:
                attempts["n"] += 1
                if attempts["n"] == 1:
                    raise llama_server.LlamaServerError("CUDA error")
                self.running = True

            def is_running(self) -> bool:
                return self.running

            def stop(self) -> None:
                self.running = False

        monkeypatch.setattr(gpu_runtime, "server_exe", lambda: tmp_path / "llama-server.exe")
        monkeypatch.setattr(llama_server, "LlamaServer", _FlakyServer)

        model = tmp_path / "m.gguf"
        with pytest.raises(llama_server.LlamaServerError, match="CUDA error"):
            llama_server.get_server(model)

        assert llama_server._server is None

        # 下次呼叫可正常重新啟動
        s = llama_server.get_server(model)
        assert s.is_running() is True
        assert attempts["n"] == 2

    def test_get_server_thread_safe_single_start(self, tmp_path, monkeypatch):
        starts = {"n": 0}

        class _SlowServer:
            def __init__(self, exe: Path, model_path: Path) -> None:
                self.running = False

            def start(self) -> None:
                time.sleep(0.05)
                starts["n"] += 1
                self.running = True

            def is_running(self) -> bool:
                return self.running

            def stop(self) -> None:
                self.running = False

        monkeypatch.setattr(gpu_runtime, "server_exe", lambda: tmp_path / "llama-server.exe")
        monkeypatch.setattr(llama_server, "LlamaServer", _SlowServer)

        model = tmp_path / "m.gguf"
        results: list[object] = []

        def worker() -> None:
            results.append(llama_server.get_server(model))

        threads = [threading.Thread(target=worker) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5)

        assert starts["n"] == 1
        assert len(results) == 4
        assert len({id(r) for r in results}) == 1
