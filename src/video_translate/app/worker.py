"""背景執行緒：依序跑 pipeline 的 worker 與引擎健康檢查。

所有 signal 的第一個參數是穩定的 job_id（由 JobQueueModel 配發），
不是 row index——列的增刪不會影響事件對應。
"""

from __future__ import annotations

import errno
import queue
import subprocess
import sys
import threading
from dataclasses import dataclass

from PySide6.QtCore import QThread, Signal

from video_translate.core import asr, gpu_runtime, model_store, ollama, pipeline
from video_translate.core.translator import create_engine
from video_translate.core.types import EngineSettings, Job, JobCancelled


def _contains_cjk(text: str) -> bool:
    """訊息是否含中日韓字元（已是中文/日文訊息就不再包裝）。"""
    for ch in text:
        code = ord(ch)
        if (
            0x3040 <= code <= 0x30FF  # 日文假名
            or 0x3400 <= code <= 0x4DBF  # CJK 擴充 A
            or 0x4E00 <= code <= 0x9FFF  # CJK 統一表意文字
            or 0xF900 <= code <= 0xFAFF  # CJK 相容表意文字
            or 0xAC00 <= code <= 0xD7AF  # 韓文音節
        ):
            return True
    return False


def humanize_error(exc: Exception) -> str:
    """把技術例外轉成使用者看得懂的中文訊息。

    - httpx 連線/逾時類 → 提示檢查網路；HTTP 狀態錯誤 → 提示稍後重試
    - anthropic 的 AuthenticationError（用類名比對，避免 import anthropic）→ 提示設定 API Key
    - 常見 OSError（磁碟滿、權限、找不到檔案）→ 對應中文說明
    - 訊息本身已是中文 → 原樣回傳
    - 其他 → 加「處理失敗：」前綴，保留原始訊息
    """
    mro_names = {c.__name__ for c in type(exc).__mro__}
    module = type(exc).__module__ or ""
    # httpx 的 ConnectError/ConnectTimeout/ReadTimeout… 都繼承 TransportError
    if module.startswith("httpx") and "TransportError" in mro_names:
        return "無法連上翻譯服務，請檢查網路後重試"
    if module.startswith("httpx") and "HTTPStatusError" in mro_names:
        return "翻譯服務暫時無法使用，請稍後重試"
    if "AuthenticationError" in mro_names:
        return "Claude API Key 無效或未設定，請到設定填入"
    if isinstance(exc, PermissionError):
        return "沒有存取檔案的權限，請確認檔案與資料夾可讀寫"
    if isinstance(exc, FileNotFoundError):
        missing = exc.filename or str(exc)
        return f"找不到檔案：{missing}"
    if isinstance(exc, OSError) and exc.errno == errno.ENOSPC:
        return "磁碟空間不足，請清出空間後重試"
    message = str(exc)
    if _contains_cjk(message):
        return message
    return f"處理失敗：{message}"


# Win32 SetThreadExecutionState 旗標
_ES_CONTINUOUS = 0x80000000
_ES_SYSTEM_REQUIRED = 0x00000001


def _set_execution_state(flags: int) -> bool:
    """呼叫 Win32 SetThreadExecutionState；失敗回 False（測試可 monkeypatch）。"""
    try:
        import ctypes

        return bool(ctypes.windll.kernel32.SetThreadExecutionState(flags))
    except (OSError, AttributeError):
        return False


class _SleepInhibitor:
    """處理工作期間阻止系統進入閒置睡眠（過夜批次是核心情境）。

    - macOS：caffeinate -i 子行程；Windows：SetThreadExecutionState；其他平台 no-op
    - start/stop 冪等：重複呼叫、caffeinate 自己死掉都容忍
    - 任何失敗 → 靜默放棄（防休眠是加分項，不能擋工作）
    - start() 只來自 worker 執行緒（run 迴圈），stop() 可能同時來自 worker
      與主執行緒（PipelineWorker.stop()），共享狀態以鎖保護
    - Windows 的執行狀態綁定「呼叫的執行緒」：只在設定它的執行緒上解除，
      其他執行緒的 stop() 跳過，交給 run 迴圈的 stop 或執行緒結束時系統自動清除
    """

    def __init__(self) -> None:
        self._proc: subprocess.Popen | None = None
        self._lock = threading.Lock()
        self._es_thread_id: int | None = None  # Windows：設定了執行狀態的執行緒

    def start(self) -> None:
        if sys.platform == "win32":
            with self._lock:
                if self._es_thread_id is not None:
                    return  # 已設定 → 冪等 no-op
                if _set_execution_state(_ES_CONTINUOUS | _ES_SYSTEM_REQUIRED):
                    self._es_thread_id = threading.get_ident()
            return
        if sys.platform != "darwin":
            return
        with self._lock:
            # 已有活著的 caffeinate → 冪等 no-op；死掉的話重新啟動
            if self._proc is not None and self._proc.poll() is None:
                return
            try:
                self._proc = subprocess.Popen(
                    ["caffeinate", "-i"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            except OSError:
                self._proc = None

    def stop(self) -> None:
        if sys.platform == "win32":
            with self._lock:
                if self._es_thread_id != threading.get_ident():
                    return  # 非設定者的執行緒解除不了（見類別 docstring）
                self._es_thread_id = None
            _set_execution_state(_ES_CONTINUOUS)
            return
        with self._lock:
            proc, self._proc = self._proc, None
        if proc is None:
            return
        try:
            proc.terminate()
            proc.wait(timeout=2)
        except (OSError, subprocess.TimeoutExpired):
            pass  # 已死或殺不掉都容忍，caffeinate 是孤兒也無害


@dataclass
class _QueuedJob:
    job_id: int
    job: Job
    settings: EngineSettings


class PipelineWorker(QThread):
    """單一 worker thread，內部佇列依序處理工作。"""

    # (job_id, stage, done, total, detail)
    progress = Signal(int, str, int, int, str)
    jobStarted = Signal(int)
    jobFinished = Signal(int, str)  # (job_id, output_path)
    jobFailed = Signal(int, str)  # (job_id, error_message)
    jobCancelled = Signal(int)

    def __init__(self, parent=None) -> None:  # noqa: ANN001
        super().__init__(parent)
        self._queue: queue.Queue[_QueuedJob] = queue.Queue()
        self._running = True
        self._lock = threading.Lock()
        self._cancel_requested = False
        self._cancelled_ids: set[int] = set()
        self._current_job_id: int | None = None  # 受 _lock 保護
        self._sleep_inhibitor = _SleepInhibitor()

    def enqueue(self, job_id: int, job: Job, settings: EngineSettings) -> None:
        self._queue.put(_QueuedJob(job_id=job_id, job=job, settings=settings))

    def request_cancel(self, job_id: int) -> None:
        """取消指定工作：正在處理 → 設取消旗標；尚未 dequeue → 標記略過。

        以 job_id 比對消除兩類競態：
        - UI 對「目前工作」按取消時 worker 恰好換到下一支 → 不會誤取消下一支
        - UI 依過期狀態把「排隊中」標略過、但 worker 已開始跑它 → 改設旗標中止
        （dequeue 時會 discard 略過集合的 id；已結束工作的 id 進不了集合的
        清理路徑，但那只發生在極小的競態窗，累積可忽略）
        """
        with self._lock:
            if job_id == self._current_job_id:
                self._cancel_requested = True
            else:
                self._cancelled_ids.add(job_id)

    def stop(self) -> None:
        """停止 worker 迴圈（並中止目前工作——不論是哪支——解除防休眠）。"""
        self._running = False
        with self._lock:
            self._cancel_requested = True
        self._sleep_inhibitor.stop()

    # ---- 內部 ----

    def _should_cancel(self) -> bool:
        with self._lock:
            return self._cancel_requested

    def run(self) -> None:
        while self._running:
            try:
                item = self._queue.get(timeout=0.2)
            except queue.Empty:
                # 佇列空且無進行中工作（本迴圈是逐一處理，走到這裡必然沒有）
                # → 解除防休眠；stop() 冪等，反覆呼叫無害
                self._sleep_inhibitor.stop()
                continue

            # 已被移除的排隊工作：略過（id 用過即丟，避免集合無限成長）。
            # 「重設旗標＋登記目前工作」與略過判斷在同一鎖內完成：
            # request_cancel 看到的 current_job_id 永遠與旗標語意一致
            with self._lock:
                skip = item.job_id in self._cancelled_ids
                self._cancelled_ids.discard(item.job_id)
                if not skip:
                    self._cancel_requested = False
                    self._current_job_id = item.job_id
            if skip:
                self.jobCancelled.emit(item.job_id)
                continue

            job_id = item.job_id
            # 處理工作期間阻止系統休眠（darwin 限定，其他平台 no-op）
            self._sleep_inhibitor.start()
            self.jobStarted.emit(job_id)

            def on_progress(stage: str, done: int, total: int, detail: str, _id: int = job_id) -> None:
                # 於 worker thread emit，Qt 自動以 queued connection 送回主執行緒
                self.progress.emit(_id, stage, done, total, detail)

            try:
                output = pipeline.run(
                    item.job,
                    item.settings,
                    on_progress,
                    should_cancel=self._should_cancel,
                )
            except JobCancelled:
                self.jobCancelled.emit(job_id)
            except Exception as exc:  # noqa: BLE001
                self.jobFailed.emit(job_id, humanize_error(exc))
            else:
                self.jobFinished.emit(job_id, str(output))
            finally:
                with self._lock:
                    self._current_job_id = None

        # 迴圈結束（stop()）：確保 caffeinate 一定被收掉
        self._sleep_inhibitor.stop()


class HealthCheckWorker(QThread):
    """背景執行引擎健康檢查，結果以 signal 回主執行緒。"""

    result = Signal(bool, str)  # (ok, message)

    def __init__(self, engine_name: str, settings: EngineSettings, parent=None) -> None:  # noqa: ANN001
        super().__init__(parent)
        self._engine_name = engine_name
        self._settings = settings

    def run(self) -> None:
        try:
            engine = create_engine(self._engine_name, self._settings)
            ok, message = engine.health_check()
        except Exception as exc:  # noqa: BLE001
            ok, message = False, str(exc)
        self.result.emit(ok, message)


class ModelPullWorker(QThread):
    """本地引擎缺模型且 endpoint 是 Ollama 時，自動 pull 並回報進度。"""

    progress = Signal(str)  # 給狀態列的顯示文字
    done = Signal(bool, str)  # (pulled, message)；pulled=False 且 message 為空＝不適用

    def __init__(self, settings: EngineSettings, parent=None) -> None:  # noqa: ANN001
        super().__init__(parent)
        self._settings = settings
        self._cancelled = False
        self._last_text = ""

    def cancel(self) -> None:
        self._cancelled = True

    def run(self) -> None:
        base = self._settings.local_base_url
        model = self._settings.local_model
        # 非 Ollama（LM Studio 等）或模型其實已存在 → 不動作，保留原健康訊息
        if not ollama.is_ollama(base) or ollama.has_model(base, model):
            self.done.emit(False, "")
            return
        self.progress.emit(f"偵測到 Ollama，自動下載模型 {model}…")
        try:
            ollama.pull_model(
                base,
                model,
                on_progress=self._on_pull_progress,
                should_cancel=lambda: self._cancelled,
            )
        except ollama.PullCancelled:
            self.done.emit(False, "")
        except ollama.OllamaError as exc:
            self.done.emit(
                False, f"自動下載模型失敗：{exc}（可手動執行 ollama pull {model}）"
            )
        else:
            self.done.emit(True, f"模型 {model} 下載完成")

    def _on_pull_progress(self, status: str, completed: int | None, total: int | None) -> None:
        text = f"下載模型 {self._settings.local_model}：" + ollama.format_progress(
            status, completed, total
        )
        if text != self._last_text:  # pull 事件很密，相同文字不重複 emit
            self._last_text = text
            self.progress.emit(text)


class GgufDownloadWorker(QThread):
    """內置引擎缺 GGUF 模型時，自動從 Hugging Face 下載並回報進度。"""

    # (percent, text)：percent -1＝未知（indeterminate）。帶結構化百分比，
    # UI 不必從人話文字 regex 反解析（文案一改就靜默退化）
    progress = Signal(int, str)
    done = Signal(bool, str)  # (downloaded, message)；downloaded=False 且 message 為空＝不適用/取消

    def __init__(self, settings: EngineSettings, parent=None) -> None:  # noqa: ANN001
        super().__init__(parent)
        self._settings = settings
        self._cancelled = False
        self._last_text = ""
        self._last_percent = -1

    def cancel(self) -> None:
        self._cancelled = True

    def run(self) -> None:
        filename = self._settings.embedded_filename
        # 模型已存在 → 不動作，保留原健康訊息
        if model_store.has_gguf(filename):
            self.done.emit(False, "")
            return
        self.progress.emit(-1, f"下載內置模型 {filename}…")
        try:
            model_store.download_gguf(
                self._settings.embedded_repo,
                filename,
                on_progress=self._on_download_progress,
                should_cancel=lambda: self._cancelled,
            )
        except model_store.DownloadCancelled:
            self.done.emit(False, "")
        except model_store.DownloadError as exc:
            self.done.emit(False, f"下載內置模型失敗：{exc}")
        else:
            self.done.emit(True, f"模型 {filename} 下載完成")

    def _on_download_progress(self, downloaded: int, total: int | None) -> None:
        # 進度事件非常密集（每個 chunk 一次）：有總大小時先以整數百分比粗篩，
        # 再比照 ModelPullWorker 做文字去重，避免灌爆 signal 佇列
        percent = -1
        if total:
            percent = downloaded * 100 // total
            if percent == self._last_percent:
                return
            self._last_percent = percent
            text = (
                f"下載內置模型 {self._settings.embedded_filename}："
                f"{percent}%（{model_store.format_size(downloaded)} / {model_store.format_size(total)}）"
            )
        else:  # 總大小未知：只顯示已下載大小
            text = (
                f"下載內置模型 {self._settings.embedded_filename}："
                f"{model_store.format_size(downloaded)}"
            )
        if text != self._last_text:
            self._last_text = text
            self.progress.emit(percent, text)


class GpuRuntimeDownloadWorker(QThread):
    """內置引擎在 Windows + NVIDIA GPU 上缺加速元件時，下載並回報進度。"""

    # (percent, text)：percent -1＝未知（indeterminate），同 GgufDownloadWorker
    progress = Signal(int, str)
    done = Signal(bool, str)  # (downloaded, message)；downloaded=False 且 message 為空＝不適用/取消

    def __init__(self, parent=None) -> None:  # noqa: ANN001
        super().__init__(parent)
        self._cancelled = False
        self._last_text = ""
        self._last_percent = -1

    def cancel(self) -> None:
        self._cancelled = True

    def run(self) -> None:
        # 元件已存在 → 不動作；偵測若失敗（例如平台尚未實作）仍容錯交由下載決定
        try:
            already_present = bool(gpu_runtime.has_runtime())
        except Exception:  # noqa: BLE001
            already_present = False
        if already_present:
            self.done.emit(False, "")
            return
        self.progress.emit(-1, "下載 GPU 加速元件…")
        try:
            gpu_runtime.download_runtime(
                on_progress=self._on_download_progress,
                should_cancel=lambda: self._cancelled,
            )
        except model_store.DownloadCancelled:
            self.done.emit(False, "")
        except model_store.DownloadError as exc:
            self.done.emit(False, f"下載 GPU 加速元件失敗：{exc}")
        except Exception as exc:  # noqa: BLE001
            self.done.emit(False, f"下載 GPU 加速元件失敗：{exc}")
        else:
            self.done.emit(True, "GPU 加速元件下載完成")

    def _on_download_progress(self, downloaded: int, total: int | None) -> None:
        percent = -1
        if total:
            percent = downloaded * 100 // total
            if percent == self._last_percent:
                return
            self._last_percent = percent
            text = (
                f"下載 GPU 加速元件："
                f"{percent}%（{model_store.format_size(downloaded)} / {model_store.format_size(total)}）"
            )
        else:
            text = f"下載 GPU 加速元件：{model_store.format_size(downloaded)}"
        if text != self._last_text:
            self._last_text = text
            self.progress.emit(percent, text)


class WhisperDownloadWorker(QThread):
    """語音辨識模型預下載（首次設定的步驟 2）；與 pipeline 的
    最後防線共用 model_store 檔案鎖，同時觸發也只會有一方實際下載。"""

    progress = Signal(int, str)  # (percent, text)：percent -1＝未知，同 GgufDownloadWorker
    done = Signal(bool, str)  # (downloaded, message)；downloaded=False 且 message 為空＝不適用/取消

    def __init__(self, settings: EngineSettings, parent=None) -> None:  # noqa: ANN001
        super().__init__(parent)
        self._settings = settings
        self._cancelled = False
        self._last_text = ""
        self._last_percent = -1

    def cancel(self) -> None:
        self._cancelled = True

    def run(self) -> None:
        model_name = self._settings.whisper_model
        # 已有快取（舊版 HF 或自管目錄）→ 不動作
        if asr.is_whisper_cached(model_name):
            self.done.emit(False, "")
            return
        self.progress.emit(-1, f"下載語音辨識模型 {model_name}…")
        try:
            model_store.download_whisper(
                model_name,
                on_progress=self._on_download_progress,
                should_cancel=lambda: self._cancelled,
            )
        except model_store.DownloadCancelled:
            self.done.emit(False, "")
        except model_store.DownloadError as exc:
            self.done.emit(False, str(exc))
        else:
            self.done.emit(True, f"語音辨識模型 {model_name} 下載完成")

    def _on_download_progress(self, filename: str, downloaded: int, total: int | None) -> None:
        percent = -1
        if total:
            percent = downloaded * 100 // total
            if percent == self._last_percent:
                return
            self._last_percent = percent
            text = (
                f"下載語音辨識模型 {self._settings.whisper_model}："
                f"{percent}%（{model_store.format_size(downloaded)} / {model_store.format_size(total)}）"
            )
        else:
            text = (
                f"下載語音辨識模型 {self._settings.whisper_model}："
                f"{model_store.format_size(downloaded)}"
            )
        if text != self._last_text:
            self._last_text = text
            self.progress.emit(percent, text)
