"""背景執行緒：依序跑 pipeline 的 worker 與引擎健康檢查。

所有 signal 的第一個參數是穩定的 job_id（由 JobQueueModel 配發），
不是 row index——列的增刪不會影響事件對應。
"""

from __future__ import annotations

import queue
import threading
from dataclasses import dataclass

from PySide6.QtCore import QThread, Signal

from video_translate.core import model_store, ollama, pipeline
from video_translate.core.translator import create_engine
from video_translate.core.types import EngineSettings, Job, JobCancelled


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

    def enqueue(self, job_id: int, job: Job, settings: EngineSettings) -> None:
        self._queue.put(_QueuedJob(job_id=job_id, job=job, settings=settings))

    def remove_queued(self, job_id: int) -> None:
        """標記某個排隊中的工作為已移除；dequeue 時會略過並 emit jobCancelled。"""
        with self._lock:
            self._cancelled_ids.add(job_id)

    def request_cancel_current(self) -> None:
        """設定取消旗標；pipeline 會在檢查點丟出 JobCancelled。"""
        with self._lock:
            self._cancel_requested = True

    def stop(self) -> None:
        """停止 worker 迴圈（並取消目前工作）。"""
        self._running = False
        self.request_cancel_current()

    # ---- 內部 ----

    def _should_cancel(self) -> bool:
        with self._lock:
            return self._cancel_requested

    def run(self) -> None:
        while self._running:
            try:
                item = self._queue.get(timeout=0.2)
            except queue.Empty:
                continue

            # 已被移除的排隊工作：略過（id 用過即丟，避免集合無限成長）
            with self._lock:
                skip = item.job_id in self._cancelled_ids
                self._cancelled_ids.discard(item.job_id)
            if skip:
                self.jobCancelled.emit(item.job_id)
                continue

            with self._lock:
                self._cancel_requested = False
            job_id = item.job_id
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
                self.jobFailed.emit(job_id, str(exc))
            else:
                self.jobFinished.emit(job_id, str(output))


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
        self.progress.emit(f"⬇️ 偵測到 Ollama，自動下載模型 {model}…")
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
        text = f"⬇️ 下載模型 {self._settings.local_model}：" + ollama.format_progress(
            status, completed, total
        )
        if text != self._last_text:  # pull 事件很密，相同文字不重複 emit
            self._last_text = text
            self.progress.emit(text)


class GgufDownloadWorker(QThread):
    """內置引擎缺 GGUF 模型時，自動從 Hugging Face 下載並回報進度。"""

    progress = Signal(str)  # 給狀態列的顯示文字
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
        self.progress.emit(f"⬇️ 下載內置模型 {filename}…")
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
        if total:
            percent = downloaded * 100 // total
            if percent == self._last_percent:
                return
            self._last_percent = percent
            text = (
                f"⬇️ 下載內置模型 {self._settings.embedded_filename}："
                f"{percent}%（{model_store.format_size(downloaded)} / {model_store.format_size(total)}）"
            )
        else:  # 總大小未知：只顯示已下載大小
            text = (
                f"⬇️ 下載內置模型 {self._settings.embedded_filename}："
                f"{model_store.format_size(downloaded)}"
            )
        if text != self._last_text:
            self._last_text = text
            self.progress.emit(text)
