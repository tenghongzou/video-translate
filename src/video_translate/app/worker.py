"""背景執行緒：依序跑 pipeline 的 worker 與引擎健康檢查。

所有 signal 的第一個參數是穩定的 job_id（由 JobQueueModel 配發），
不是 row index——列的增刪不會影響事件對應。
"""

from __future__ import annotations

import queue
import threading
from dataclasses import dataclass

from PySide6.QtCore import QThread, Signal

from video_translate.core import pipeline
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
