"""「本批選項」確認條 controller（拆自 main_window）。

拖入一批影片後顯示「已加入 N 支影片：<選項摘要>」的確認條，
並提供「更改本批選項…」——選錯語言只能整批重跑數小時，
這裡是拖入後的後悔藥。
"""

from __future__ import annotations

import dataclasses
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, QTimer
from PySide6.QtWidgets import QDialog

if TYPE_CHECKING:
    from video_translate.app.main_window import MainWindow

from video_translate.app import settings_dialog, widgets
from video_translate.app.constants import LANG_OPTIONS
from video_translate.app.dialogs import BatchOptionsDialog
from video_translate.app.job_model import JobQueueModel
from video_translate.app.worker import PipelineWorker

_AUTO_HIDE_MS = 12000  # 確認條自動收起時間


class BatchBarController(QObject):
    """確認條與「更改本批選項」的完整生命週期。

    與主視窗的邊界：讀寫 model/worker（重排佇列）、以 root_layout 插拔
    確認條（插在 header 分隔線之後，index 0=header、1=分隔線）、
    對話框以主視窗為 parent。
    """

    def __init__(
        self,
        window: MainWindow,
        model: JobQueueModel,
        worker: PipelineWorker,
        root_layout,  # noqa: ANN001 - QVBoxLayout
    ) -> None:
        super().__init__(window)
        self._window = window
        self._model = model
        self._worker = worker
        self._root_layout = root_layout
        self.bar: widgets.InlineBanner | None = None
        self.last_batch_ids: list[int] = []  # 最近一次拖入的 job_id（本批選項對象）

    def summary_text(self) -> str:
        items = [self._model.item_by_id(i) for i in self.last_batch_ids]
        items = [it for it in items if it is not None]
        if not items:
            return ""
        job = items[0].job
        parts = [dict(LANG_OPTIONS).get(job.source_lang, job.source_lang)]
        if job.bilingual:
            parts.append("雙語")
        if job.burn_in:
            parts.append("燒錄")
        return f"已加入 {len(items)} 支影片：{' · '.join(parts)}"

    def show_for(self, job_ids: list[int]) -> None:
        self.last_batch_ids = list(job_ids)
        self.close_bar()
        bar = widgets.InlineBanner(
            self.summary_text(), self._window.centralWidget(), tone="info"
        )
        bar.add_action("更改本批選項…", self.change_options)
        bar.closed.connect(lambda b=bar: self._on_bar_closed(b))
        self._root_layout.insertWidget(2, bar)
        self.bar = bar
        # 十餘秒後自動收起（timer 掛在 bar 上，bar 銷毀即失效）
        timer = QTimer(bar)
        timer.setSingleShot(True)
        timer.timeout.connect(lambda b=bar: self._close_bar_if(b))
        timer.start(_AUTO_HIDE_MS)

    def _on_bar_closed(self, bar: widgets.InlineBanner) -> None:
        if self.bar is bar:
            self.bar = None
        self._root_layout.removeWidget(bar)
        bar.deleteLater()

    def _close_bar_if(self, bar: widgets.InlineBanner) -> None:
        if self.bar is bar:
            self.close_bar()

    def close_bar(self) -> None:
        bar, self.bar = self.bar, None
        if bar is not None:
            self._root_layout.removeWidget(bar)
            bar.deleteLater()

    def change_options(self) -> None:
        """重排這批仍在等待中的影片：以新選項移除→重建（重用既有安全原語）。"""
        items = [
            it
            for i in self.last_batch_ids
            if (it := self._model.item_by_id(i)) is not None and it.status == "queued"
        ]
        if not items:
            return  # 全部已開始或結束，來不及改
        dialog = BatchOptionsDialog(items[0].job, self._window)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        # 對話框是 modal、可能開著很久，期間 worker 持續 dequeue——
        # 用開啟前的快照會把「已開始跑」的工作移除又重排（隱形續跑＋
        # 重複處理）。套用前依「最新」狀態重新過濾一次
        items = [
            it
            for it in items
            if (fresh := self._model.item_by_id(it.job_id)) is not None
            and fresh.status == "queued"
        ]
        if not items:
            return  # 對話框開著期間全部已開始或結束，來不及改
        lang, bilingual, burn = dialog.values()
        engine_settings = settings_dialog.load_engine_settings()
        new_jobs = []
        for it in items:
            self._worker.request_cancel(it.job_id)
            self._model.remove_job(it.job_id)
            new_jobs.append(
                dataclasses.replace(
                    it.job, source_lang=lang, bilingual=bilingual, burn_in=burn
                )
            )
        ids = self._model.add_jobs(new_jobs)
        for job_id, job in zip(ids, new_jobs):
            self._worker.enqueue(job_id, job, engine_settings)
        self.last_batch_ids = ids
        if self.bar is not None:
            self.bar.set_message(self.summary_text())
