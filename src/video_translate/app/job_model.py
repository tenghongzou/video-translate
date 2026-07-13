"""工作佇列資料模型：JobItem + JobQueueModel。

每個 JobItem 有穩定的 job_id（model 配發、單調遞增），worker 的 signal
一律以 job_id 對應，row 只是顯示位置——列刪除／重排不影響事件對應。
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PySide6.QtCore import QAbstractListModel, QModelIndex, Qt

from video_translate.core.types import Job

# 狀態值：queued / running / done / error / cancelled
STATUS_LABELS: dict[str, str] = {
    "queued": "等待中",
    "running": "處理中",
    "done": "完成",
    "error": "錯誤",
    "cancelled": "已取消",
}

# 「清除已完成」會移除的終態
FINISHED_STATUSES = ("done", "error", "cancelled")

STAGE_LABELS: dict[str, str] = {
    "extract": "抽取音訊",
    "transcribe": "語音辨識",
    "translate": "翻譯中",
    "verify": "繁中驗證",
    "write": "寫出字幕",
    "burn": "燒錄影片",
}

# 各階段對應的全域進度區間（%）
_STAGE_SPANS: dict[str, tuple[int, int]] = {
    "extract": (0, 5),
    "transcribe": (5, 50),
    "translate": (50, 85),
    "verify": (85, 88),
    "write": (88, 90),
    "burn": (90, 100),
}


def stage_percent(stage: str, done: int, total: int) -> int:
    """把（階段, 階段內進度）換算成 0-100 的全域百分比。"""
    lo, hi = _STAGE_SPANS.get(stage, (0, 100))
    frac = (done / total) if total > 0 else 0.0
    frac = min(max(frac, 0.0), 1.0)
    return int(lo + (hi - lo) * frac)


@dataclass
class JobItem:
    """佇列中一個工作的即時狀態。"""

    job: Job
    job_id: int = -1
    status: str = "queued"
    stage: str = ""
    done: int = 0
    total: int = 0
    detail: str = ""
    error_message: str = ""
    output_path: Path | None = None

    @property
    def percent(self) -> int:
        if self.status == "done":
            return 100
        if self.status == "queued":
            return 0
        return stage_percent(self.stage, self.done, self.total)

    @property
    def stage_text(self) -> str:
        """列上顯示的階段文字，如「翻譯中 42/120」。"""
        if self.status == "queued":
            return "等待中"
        if self.status == "done":
            return f"完成 → {self.output_path.name}" if self.output_path else "完成"
        if self.status == "error":
            return f"錯誤：{self.error_message}"
        if self.status == "cancelled":
            return "已取消"
        label = STAGE_LABELS.get(self.stage, self.stage)
        if self.total > 0:
            return f"{label} {self.done}/{self.total}"
        return label


class JobQueueModel(QAbstractListModel):
    """管理 list[JobItem]，以 job_id 為穩定鍵，提供自訂 role 給列 widget。"""

    FileNameRole = Qt.ItemDataRole.UserRole + 1
    StatusRole = Qt.ItemDataRole.UserRole + 2
    StageRole = Qt.ItemDataRole.UserRole + 3
    DoneRole = Qt.ItemDataRole.UserRole + 4
    TotalRole = Qt.ItemDataRole.UserRole + 5
    DetailRole = Qt.ItemDataRole.UserRole + 6
    ErrorRole = Qt.ItemDataRole.UserRole + 7
    OutputPathRole = Qt.ItemDataRole.UserRole + 8
    PercentRole = Qt.ItemDataRole.UserRole + 9
    StageTextRole = Qt.ItemDataRole.UserRole + 10

    def __init__(self, parent=None) -> None:  # noqa: ANN001
        super().__init__(parent)
        self._items: list[JobItem] = []
        self._next_id = itertools.count(1)

    # ---- 存取 ----

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: B008
        return 0 if parent.isValid() else len(self._items)

    def item(self, row: int) -> JobItem:
        return self._items[row]

    def row_of(self, job_id: int) -> int | None:
        """job_id → 目前 row；不存在（已被清除）回 None。"""
        for row, it in enumerate(self._items):
            if it.job_id == job_id:
                return row
        return None

    def item_by_id(self, job_id: int) -> JobItem | None:
        row = self.row_of(job_id)
        return self._items[row] if row is not None else None

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid() or not (0 <= index.row() < len(self._items)):
            return None
        it = self._items[index.row()]
        if role in (Qt.ItemDataRole.DisplayRole, self.FileNameRole):
            return it.job.video_path.name
        if role == self.StatusRole:
            return it.status
        if role == self.StageRole:
            return it.stage
        if role == self.DoneRole:
            return it.done
        if role == self.TotalRole:
            return it.total
        if role == self.DetailRole:
            return it.detail
        if role == self.ErrorRole:
            return it.error_message
        if role == self.OutputPathRole:
            return str(it.output_path) if it.output_path else ""
        if role == self.PercentRole:
            return it.percent
        if role == self.StageTextRole:
            return it.stage_text
        return None

    # ---- 修改 ----

    def add_jobs(self, jobs: list[Job]) -> list[int]:
        """加入多個工作，回傳各自配發的 job_id。"""
        if not jobs:
            return []
        start = len(self._items)
        new_items = [JobItem(job=j, job_id=next(self._next_id)) for j in jobs]
        self.beginInsertRows(QModelIndex(), start, start + len(jobs) - 1)
        self._items.extend(new_items)
        self.endInsertRows()
        return [it.job_id for it in new_items]

    def update_progress(self, job_id: int, stage: str, done: int, total: int, detail: str = "") -> None:
        row = self.row_of(job_id)
        if row is None:
            return  # 列已被清除，忽略過期事件
        it = self._items[row]
        it.stage = stage
        it.done = done
        it.total = total
        it.detail = detail
        self._emit_changed(row)

    def set_status(
        self,
        job_id: int,
        status: str,
        *,
        error_message: str = "",
        output_path: Path | None = None,
    ) -> None:
        row = self.row_of(job_id)
        if row is None:
            return  # 列已被清除，忽略過期事件
        it = self._items[row]
        it.status = status
        if error_message:
            it.error_message = error_message
        if output_path is not None:
            it.output_path = output_path
        self._emit_changed(row)

    def reset_for_retry(self, job_id: int) -> int | None:
        """重試：重設狀態並換發新 job_id，讓舊 id 的過期事件自然失效。"""
        row = self.row_of(job_id)
        if row is None:
            return None
        it = self._items[row]
        it.job_id = next(self._next_id)
        it.status = "queued"
        it.stage = ""
        it.done = 0
        it.total = 0
        it.detail = ""
        it.error_message = ""
        it.output_path = None
        self._emit_changed(row)
        return it.job_id

    def clear_finished(self) -> list[int]:
        """移除所有終態（done/error/cancelled）列，回傳被移除的 job_id。"""
        removed: list[int] = []
        # 由後往前逐列移除，row 索引不會因先前的刪除而失效
        for row in reversed(range(len(self._items))):
            if self._items[row].status in FINISHED_STATUSES:
                removed.append(self._items[row].job_id)
                self.beginRemoveRows(QModelIndex(), row, row)
                del self._items[row]
                self.endRemoveRows()
        return removed

    def _emit_changed(self, row: int) -> None:
        idx = self.index(row)
        self.dataChanged.emit(idx, idx)
