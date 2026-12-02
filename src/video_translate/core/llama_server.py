"""llama-server（GPU）子行程的生命週期管理：行程級單例。

啟動官方 CUDA 版 llama-server.exe 並輪詢 /health 直到就緒，對外提供
OpenAI 相容端點 base_url（http://127.0.0.1:{port}/v1）。透過行程級
單例（執行緒安全）在多次翻譯工作間重用已載入的模型，並於程式結束時
透過 atexit 自動關閉子行程。
"""

from __future__ import annotations

import atexit
import logging
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import IO

import httpx

from . import gpu_runtime

_logger = logging.getLogger(__name__)

_HEALTH_POLL_INTERVAL = 0.2  # /health 輪詢間隔（秒）
_HEALTH_REQUEST_TIMEOUT = 2.0  # 單次 /health 請求逾時（秒）
_STOP_TIMEOUT = 5.0  # terminate 後等待子行程結束的秒數
_LOG_TAIL_LINES = 10  # 啟動失敗時附帶的 log 檔尾端行數
# 沒有任何引擎在用時，閒置多久關掉 llama-server 釋放顯存（約 5 GB）：
# 桌面 App 常駐背景，不該在翻譯結束後一直占著 GPU（遊戲、其他 AI 工具）
IDLE_TIMEOUT = 300.0


class LlamaServerError(Exception):
    """llama-server 啟動失敗或意外結束。"""


_job_handle = None  # Windows Job Object（行程存活期間不關閉）


def _kill_on_close_job():  # noqa: ANN202 - Windows HANDLE
    """建立（或重用）「本行程結束即殺掉成員」的 Windows Job Object。

    atexit 只在正常結束時執行；App 被工作管理員強制結束或崩潰時，
    llama-server 會成為孤兒並持續占用顯存。把子行程放進
    JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE 的 Job，本行程一死、handle 被
    系統關閉，子行程就跟著結束。
    """
    global _job_handle
    if _job_handle is not None:
        return _job_handle
    import ctypes
    from ctypes import wintypes

    class _BasicLimit(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class _IoCounters(ctypes.Structure):
        _fields_ = [
            (name, ctypes.c_uint64)
            for name in (
                "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                "ReadTransferCount", "WriteTransferCount", "OtherTransferCount",
            )
        ]

    class _ExtendedLimit(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _BasicLimit),
            ("IoInfo", _IoCounters),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateJobObjectW.restype = wintypes.HANDLE
    k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    k32.SetInformationJobObject.restype = wintypes.BOOL
    k32.SetInformationJobObject.argtypes = [
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
    ]
    job = k32.CreateJobObjectW(None, None)
    if not job:
        raise OSError(ctypes.get_last_error(), "CreateJobObjectW 失敗")
    info = _ExtendedLimit()
    info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    # 9 = JobObjectExtendedLimitInformation
    if not k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
        raise OSError(ctypes.get_last_error(), "SetInformationJobObject 失敗")
    _job_handle = job
    return job


def _bind_to_parent_lifetime(proc) -> None:  # noqa: ANN001
    """Windows：把子行程放進 kill-on-close Job；失敗只記 log，不影響使用。"""
    handle = getattr(proc, "_handle", None)  # 測試注入的假 popen 沒有 handle
    if sys.platform != "win32" or handle is None:
        return
    try:
        import ctypes
        from ctypes import wintypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.AssignProcessToJobObject.restype = wintypes.BOOL
        k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        if not k32.AssignProcessToJobObject(_kill_on_close_job(), wintypes.HANDLE(int(handle))):
            raise OSError(ctypes.get_last_error(), "AssignProcessToJobObject 失敗")
    except Exception as exc:  # noqa: BLE001
        _logger.warning("無法綁定 llama-server 生命週期（強制結束 App 時可能殘留）：%s", exc)


def _find_free_port() -> int:
    """向作業系統取得 127.0.0.1 上一個目前空閒的 TCP port。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _log_file_path() -> Path:
    """llama-server 子行程的日誌檔路徑。"""
    from platformdirs import user_log_dir

    return Path(user_log_dir("VideoTranslate")) / "llama-server.log"


def _tail_log(path: Path | None, lines: int = _LOG_TAIL_LINES) -> str:
    """讀取日誌檔最後 N 行非空內容，讀不到則回傳空字串。"""
    if path is None or not path.is_file():
        return ""
    try:
        content = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    non_empty = [line for line in content.splitlines() if line.strip()]
    if not non_empty:
        return ""
    return "\n" + "\n".join(non_empty[-lines:])


class LlamaServer:
    """管理單一 llama-server 子行程的啟動、健康檢查與關閉。"""

    def __init__(
        self,
        exe: Path,
        model_path: Path,
        *,
        parallel: int = 4,
        ctx_per_slot: int = 2048,
        startup_timeout: float = 180.0,
        transport: httpx.BaseTransport | None = None,
        popen=subprocess.Popen,  # noqa: ANN001 - 測試注入
    ) -> None:
        self._exe = Path(exe)
        self._model_path = Path(model_path)
        self._parallel = parallel
        self._ctx_per_slot = ctx_per_slot
        self._startup_timeout = startup_timeout
        self._transport = transport
        self._popen = popen
        self._proc: subprocess.Popen[bytes] | None = None
        self._port: int | None = None
        self._log_file: IO[bytes] | None = None
        self._log_path: Path | None = None

    def start(self) -> None:
        """啟動 llama-server 子行程，並等待 /health 回傳 200 就緒。"""
        if self.is_running():
            return

        port = _find_free_port()
        self._port = port
        log_path = _log_file_path()
        self._log_path = log_path
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_file = log_path.open("wb")
        self._log_file = log_file

        cmd = [
            str(self._exe),
            "-m",
            str(self._model_path),
            "-ngl",
            "99",
            "-c",
            str(self._parallel * self._ctx_per_slot),
            "--parallel",
            str(self._parallel),
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
        ]
        popen_kwargs: dict[str, object] = {
            "stdout": log_file,
            "stderr": subprocess.STDOUT,
        }
        if sys.platform == "win32":
            popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)

        try:
            self._proc = self._popen(cmd, **popen_kwargs)
        except OSError as exc:
            self.stop()
            raise LlamaServerError(f"無法啟動 llama-server：{exc}") from exc
        _bind_to_parent_lifetime(self._proc)

        health_url = f"http://127.0.0.1:{port}/health"
        deadline = time.monotonic() + self._startup_timeout

        try:
            with httpx.Client(
                timeout=_HEALTH_REQUEST_TIMEOUT,
                transport=self._transport,
                trust_env=False,
            ) as client:
                while True:
                    rc = self._proc.poll()
                    if rc is not None:
                        self.stop()
                        tail = _tail_log(log_path)
                        raise LlamaServerError(
                            f"llama-server 啟動失敗，子行程提早結束（退出碼 {rc}）{tail}"
                        )

                    try:
                        resp = client.get(health_url)
                        if resp.status_code == 200:
                            return
                    except httpx.HTTPError:
                        pass

                    # 請求期間子行程可能已結束，優先回報提早死亡而非逾時
                    rc = self._proc.poll()
                    if rc is not None:
                        self.stop()
                        tail = _tail_log(log_path)
                        raise LlamaServerError(
                            f"llama-server 啟動失敗，子行程提早結束（退出碼 {rc}）{tail}"
                        )

                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        self.stop()
                        tail = _tail_log(log_path)
                        raise LlamaServerError(
                            f"llama-server 在 {self._startup_timeout:.1f} 秒內未就緒（逾時）{tail}"
                        )

                    time.sleep(min(_HEALTH_POLL_INTERVAL, remaining))
        except LlamaServerError:
            raise
        except BaseException:
            self.stop()
            raise

    @property
    def base_url(self) -> str:
        """OpenAI 相容 API 基礎 URL（http://127.0.0.1:{port}/v1）。"""
        if self._port is None:
            raise LlamaServerError("llama-server 尚未啟動")
        return f"http://127.0.0.1:{self._port}/v1"

    def is_running(self) -> bool:
        """子行程是否仍在執行中。"""
        return self._proc is not None and self._proc.poll() is None

    def stop(self) -> None:
        """停止子行程（先 terminate 等待 5 秒，逾時改 kill）；可重複呼叫。"""
        proc = self._proc
        self._proc = None
        if proc is not None:
            try:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=_STOP_TIMEOUT)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        try:
                            proc.wait(timeout=_STOP_TIMEOUT)
                        except subprocess.TimeoutExpired:
                            pass
            except OSError:
                pass

        log_file = self._log_file
        self._log_file = None
        if log_file is not None:
            try:
                log_file.close()
            except OSError:
                pass


_lock = threading.Lock()
_server: LlamaServer | None = None
_server_model: Path | None = None
_users = 0  # 目前持有 server 的引擎數（get_server +1、release_server -1）
_idle_timer: threading.Timer | None = None


def _cancel_idle_timer() -> None:
    global _idle_timer
    if _idle_timer is not None:
        _idle_timer.cancel()
        _idle_timer = None


def get_server(model_path: Path) -> LlamaServer:
    """取得（或啟動）載入指定模型的行程級 llama-server 單例（執行緒安全）。

    同一個模型且子行程仍在執行時直接重用；若換模型或子行程已停止，
    先關閉舊實例再啟動新實例。啟動失敗時單例維持 None 並外拋例外。
    成功取得後，呼叫端用完要呼叫 release_server()；最後一個使用者
    釋放後閒置 IDLE_TIMEOUT 秒即自動關閉。
    """
    global _server, _server_model, _users
    target_model = Path(model_path).resolve()
    with _lock:
        _cancel_idle_timer()
        if not (
            _server is not None
            and _server_model == target_model
            and _server.is_running()
        ):
            if _server is not None:
                _server.stop()
                _server = None
                _server_model = None
            server = LlamaServer(gpu_runtime.server_exe(), Path(model_path))
            server.start()  # 失敗時例外外拋，單例維持 None
            _server = server
            _server_model = target_model
        _users += 1
        return _server


def release_server() -> None:
    """引擎用完 server 時呼叫；沒有使用者後啟動閒置計時，逾時關閉子行程。"""
    global _users, _idle_timer
    with _lock:
        _users = max(0, _users - 1)
        if _users == 0 and _server is not None:
            _cancel_idle_timer()
            timer = threading.Timer(IDLE_TIMEOUT, _idle_shutdown)
            timer.daemon = True
            _idle_timer = timer
            timer.start()


def _idle_shutdown() -> None:
    global _server, _server_model, _idle_timer
    with _lock:
        if threading.current_thread() is not _idle_timer:
            return  # 計時期間已被取消或重設
        _idle_timer = None
        if _users == 0 and _server is not None:
            _logger.info("llama-server 閒置 %.0f 秒，關閉以釋放顯存", IDLE_TIMEOUT)
            _server.stop()
            _server = None
            _server_model = None


def shutdown_server() -> None:
    """關閉行程級 llama-server 單例（可重複呼叫）。"""
    global _server, _server_model, _users
    with _lock:
        _cancel_idle_timer()
        _users = 0
        if _server is not None:
            _server.stop()
            _server = None
            _server_model = None


atexit.register(shutdown_server)
