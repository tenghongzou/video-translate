"""工作佇列資料模型：JobItem + JobQueueModel。

每個 JobItem 有穩定的 job_id（model 配發、單調遞增），worker 的 signal
一律以 job_id 對應，row 只是顯示位置——列刪除／重排不影響事件對應。
"""

from __future__ import annotations

import itertools
import math
import time
from dataclasses import dataclass, field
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

# 終態狀態值（不會再有進度事件）；注意「清除已完成」只清 done，
# error/cancelled 留在佇列讓使用者看到原因並可重試
FINISHED_STATUSES = ("done", "error", "cancelled")

# 敘事式階段文案：對非技術使用者說「正在做什麼」，不是管線術語
STAGE_LABELS: dict[str, str] = {
    "transcribe": "正在聽取語音",
    "translate": "正在翻譯",
    "verify": "正在校對繁中",
    "write": "正在寫出字幕",
    "burn": "正在燒錄影片",
}

# 等待列顯示的非預設選項標籤（預設值不顯示，避免雜訊）
_QUEUED_OPTION_LANGS: dict[str, str] = {"ja": "日文", "en": "英文", "zh": "中文直通"}

# 各階段對應的全域進度區間（%）——權重貼近實際耗時（語音辨識常占八成時間）
_STAGE_SPANS: dict[str, tuple[int, int]] = {
    "transcribe": (0, 78),
    "translate": (78, 92),
    "verify": (92, 96),
    "write": (96, 97),
    "burn": (97, 100),
}

# done/total 以「秒」計的階段（transcribe/burn；translate/verify 是句數）
_CLOCK_STAGES = frozenset({"transcribe", "burn"})

# 值得估剩餘時間的長階段（verify/write 通常幾秒內完成，不估）
_ETA_STAGES = frozenset({"transcribe", "translate", "burn"})

# 進度需累積超過這麼多秒才開始估剩餘時間，避免剛起步的抖動
_ETA_MIN_ELAPSED = 15.0


def stage_percent(stage: str, done: int, total: int) -> int:
    """把（階段, 階段內進度）換算成 0-100 的全域百分比。"""
    lo, hi = _STAGE_SPANS.get(stage, (0, 100))
    frac = (done / total) if total > 0 else 0.0
    frac = min(max(frac, 0.0), 1.0)
    return int(lo + (hi - lo) * frac)


def format_clock(seconds: float) -> str:
    """秒數轉時鐘字串：90 → \"1:30\"；超過一小時帶時數：3661 → \"1:01:01\"。"""
    s = max(int(seconds), 0)
    hours, rest = divmod(s, 3600)
    minutes, secs = divmod(rest, 60)
    if hours > 0:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def format_stage_progress(stage: str, done: int, total: int, detail: str = "") -> str:
    """把階段內進度格式化成人話。

    - transcribe/burn 的 done/total 是「秒」→ 顯示時間 `0:30 / 1:40`
    - translate/verify 的 done/total 是「句」→ 顯示 `42/120 句`
    - total 為 0（如 transcribe 的「載入模型…」）→ 只顯示階段名＋detail
    """
    label = STAGE_LABELS.get(stage, stage)
    if total <= 0:
        return f"{label} {detail}" if detail else label
    if stage in _CLOCK_STAGES:
        return f"{label} {format_clock(done)} / {format_clock(total)}"
    if stage in ("translate", "verify"):
        return f"{label} {done}/{total} 句"
    return f"{label} {done}/{total}"


def format_remaining(seconds: float) -> str:
    """剩餘秒數轉人話：不足一分鐘顯示「不到 1 分鐘」，其餘無條件進位到分鐘。"""
    if seconds < 60:
        return "約剩不到 1 分鐘"
    return f"約剩 {math.ceil(seconds / 60)} 分鐘"


def estimate_remaining_seconds(elapsed: float, advanced: int, remaining: int) -> float | None:
    """線性外插估剩餘秒數。

    以「本階段已耗時 elapsed 秒、進度前進 advanced 單位」推算速度，
    回傳做完 remaining 單位還需要的秒數；資料不足（未跑滿門檻、
    進度沒前進）時回 None 表示不估。
    """
    if elapsed <= _ETA_MIN_ELAPSED or advanced <= 0 or remaining < 0:
        return None
    rate = advanced / elapsed  # 單位/秒
    return remaining / rate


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
    burn_note: str = ""  # 燒錄被略過的原因（如 .vtt 不支援），完成後顯示
    # ---- 剩餘時間估算（JobItem 內部狀態，不進 model 對外介面）----
    # 目前階段的起始時刻（time.monotonic()）與起始 done 值；階段切換時重置
    _stage_started_at: float = field(default=0.0, repr=False)
    _stage_start_done: int = field(default=0, repr=False)
    _eta_seconds: float | None = field(default=None, repr=False)

    @property
    def percent(self) -> int:
        if self.status == "done":
            return 100
        if self.status == "queued":
            return 0
        return stage_percent(self.stage, self.done, self.total)

    def apply_progress(self, stage: str, done: int, total: int, detail: str) -> None:
        """套用一次進度事件，並更新剩餘時間估算的內部狀態。"""
        now = time.monotonic()
        if stage != self.stage:
            # 階段切換：重置估算基準，舊階段的速度不適用於新階段
            self._stage_started_at = now
            self._stage_start_done = done
            self._eta_seconds = None
        elif stage in _ETA_STAGES and total > 0:
            self._eta_seconds = estimate_remaining_seconds(
                elapsed=now - self._stage_started_at,
                advanced=done - self._stage_start_done,
                remaining=max(total - done, 0),
            )
        self.stage = stage
        self.done = done
        self.total = total
        self.detail = detail
        if stage == "burn" and "略過" in detail:
            # 燒錄被略過（如 .vtt 字幕不支援）：記下原因，完成後併入階段文字
            self.burn_note = detail

    def reset_progress_tracking(self) -> None:
        """清掉剩餘時間估算狀態（重試時用）。"""
        self._stage_started_at = 0.0
        self._stage_start_done = 0
        self._eta_seconds = None

    @property
    def stage_text(self) -> str:
        """列上顯示的階段文字，如「正在翻譯 42/120 句 · 約剩 3 分鐘」。

        等待列會帶出非預設的本批選項（語言/雙語/燒錄）——選項是拖入
        當下的快照，列上看得到才驗證得了「這批用了什麼設定」。
        """
        if self.status == "queued":
            parts = ["等待中"]
            if self.job.source_lang in _QUEUED_OPTION_LANGS:
                parts.append(_QUEUED_OPTION_LANGS[self.job.source_lang])
            if self.job.bilingual:
                parts.append("雙語")
            if self.job.burn_in:
                parts.append("燒錄")
            return " · ".join(parts)
        if self.status == "done":
            text = f"完成 → {self.output_path.name}" if self.output_path else "完成"
            if self.burn_note:
                text += f"（{self.burn_note}）"
            return text
        if self.status == "error":
            return f"錯誤：{self.error_message}"
        if self.status == "cancelled":
            return "已取消"
        text = format_stage_progress(self.stage, self.done, self.total, self.detail)
        if self._eta_seconds is not None:
            text += f" · {format_remaining(self._eta_seconds)}"
        return text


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
        self._items[row].apply_progress(stage, done, total, detail)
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
        it.burn_note = ""
        it.reset_progress_tracking()
        self._emit_changed(row)
        return it.job_id

    def remove_job(self, job_id: int) -> bool:
        """移除指定列（「移除」按鈕用）；job_id 不存在回 False。"""
        row = self.row_of(job_id)
        if row is None:
            return False
        self.beginRemoveRows(QModelIndex(), row, row)
        del self._items[row]
        self.endRemoveRows()
        return True

    def clear_finished(self) -> list[int]:
        """移除所有已完成（done）列，回傳被移除的 job_id。

        error/cancelled 留在佇列，使用者才看得到失敗原因並可重試。
        """
        removed: list[int] = []
        # 由後往前逐列移除，row 索引不會因先前的刪除而失效
        for row in reversed(range(len(self._items))):
            if self._items[row].status == "done":
                removed.append(self._items[row].job_id)
                self.beginRemoveRows(QModelIndex(), row, row)
                del self._items[row]
                self.endRemoveRows()
        return removed

    def _emit_changed(self, row: int) -> None:
        idx = self.index(row)
        self.dataChanged.emit(idx, idx)
