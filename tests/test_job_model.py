"""job_model 進度顯示：stage_percent、階段文字格式化、剩餘時間估算。"""

from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")

from video_translate.app import job_model  # noqa: E402
from video_translate.app.job_model import (  # noqa: E402
    JobItem,
    estimate_remaining_seconds,
    format_clock,
    format_remaining,
    format_stage_progress,
    stage_percent,
)
from video_translate.core.types import Job  # noqa: E402


# ---- stage_percent：階段權重 ----


def test_stage_percent_spans() -> None:
    # 語音辨識占 0-78%
    assert stage_percent("transcribe", 0, 100) == 0
    assert stage_percent("transcribe", 50, 100) == 39
    assert stage_percent("transcribe", 100, 100) == 78
    # 翻譯 78-92%
    assert stage_percent("translate", 0, 120) == 78
    assert stage_percent("translate", 120, 120) == 92
    # 驗證 92-96%、寫檔 96-97%、燒錄 97-100%
    assert stage_percent("verify", 1, 2) == 94
    assert stage_percent("write", 1, 1) == 97
    assert stage_percent("burn", 0, 1) == 97
    assert stage_percent("burn", 1, 1) == 100


def test_stage_percent_edge_cases() -> None:
    # total 為 0（載入模型中）→ 落在階段起點
    assert stage_percent("transcribe", 0, 0) == 0
    assert stage_percent("translate", 0, 0) == 78
    # done 超過 total 也不得爆表
    assert stage_percent("transcribe", 999, 100) == 78
    # 未知階段回全域 0-100
    assert stage_percent("unknown", 1, 2) == 50


def test_done_status_percent_is_100() -> None:
    it = JobItem(job=Job(video_path=Path("a.mp4")), status="done")
    assert it.percent == 100
    # 就算進度資料停在半途，done 也要顯示 100
    it2 = JobItem(job=Job(video_path=Path("b.mp4")), status="done", stage="translate", done=3, total=10)
    assert it2.percent == 100


# ---- format_clock：秒 → 時鐘 ----


def test_format_clock() -> None:
    assert format_clock(0) == "0:00"
    assert format_clock(30) == "0:30"
    assert format_clock(100) == "1:40"
    assert format_clock(2700) == "45:00"
    assert format_clock(3661) == "1:01:01"
    assert format_clock(-5) == "0:00"  # 防呆


# ---- format_stage_progress：各階段人話 ----


def test_format_stage_progress_transcribe_seconds() -> None:
    assert format_stage_progress("transcribe", 30, 100) == "正在聽取語音 0:30 / 1:40"


def test_format_stage_progress_transcribe_loading() -> None:
    # total 為 0 → 階段名＋detail（載入模型的情境）
    assert format_stage_progress("transcribe", 0, 0, "載入模型…") == "正在聽取語音 載入模型…"
    assert format_stage_progress("transcribe", 0, 0, "") == "正在聽取語音"


def test_format_stage_progress_sentences() -> None:
    assert format_stage_progress("translate", 42, 120) == "正在翻譯 42/120 句"
    assert format_stage_progress("verify", 42, 120) == "正在校對繁中 42/120 句"


def test_format_stage_progress_burn_seconds() -> None:
    assert format_stage_progress("burn", 83, 2700) == "正在燒錄影片 1:23 / 45:00"


def test_format_stage_progress_write_unchanged() -> None:
    assert format_stage_progress("write", 0, 1) == "正在寫出字幕 0/1"


# ---- format_remaining / estimate_remaining_seconds ----


def test_format_remaining() -> None:
    assert format_remaining(30) == "約剩不到 1 分鐘"
    assert format_remaining(59.9) == "約剩不到 1 分鐘"
    assert format_remaining(60) == "約剩 1 分鐘"
    assert format_remaining(61) == "約剩 2 分鐘"  # 無條件進位
    assert format_remaining(600) == "約剩 10 分鐘"


def test_estimate_remaining_seconds() -> None:
    # 20 秒做完 10 單位 → 0.5 單位/秒 → 剩 30 單位需 60 秒
    assert estimate_remaining_seconds(elapsed=20.0, advanced=10, remaining=30) == pytest.approx(60.0)
    # 未跑滿門檻（15 秒）不估
    assert estimate_remaining_seconds(elapsed=10.0, advanced=10, remaining=30) is None
    # 進度沒前進不估
    assert estimate_remaining_seconds(elapsed=20.0, advanced=0, remaining=30) is None


# ---- JobItem：stage_text 與 ETA 整合 ----


def _item() -> JobItem:
    it = JobItem(job=Job(video_path=Path("a.mp4")))
    it.status = "running"
    return it


def test_stage_text_terminal_states() -> None:
    it = JobItem(job=Job(video_path=Path("a.mp4")))
    assert it.stage_text == "等待中"
    it.status = "done"
    it.output_path = Path("a.zh-TW.srt")
    assert it.stage_text == "完成 → a.zh-TW.srt"
    it.status = "error"
    it.error_message = "boom"
    assert it.stage_text == "錯誤：boom"
    it.status = "cancelled"
    assert it.stage_text == "已取消"


def test_stage_text_eta_after_threshold(monkeypatch) -> None:
    """跑超過 15 秒且進度有前進 → 尾端加剩餘時間。"""
    now = [1000.0]
    monkeypatch.setattr(job_model.time, "monotonic", lambda: now[0])

    it = _item()
    it.apply_progress("transcribe", 0, 0, "載入模型…")  # 階段起點
    assert it.stage_text == "正在聽取語音 載入模型…"

    now[0] += 5.0
    it.apply_progress("transcribe", 10, 600, "")  # 未過門檻 → 不估
    assert it.stage_text == "正在聽取語音 0:10 / 10:00"

    now[0] += 15.0  # 累計 20 秒、辨識出 40 秒 → 2 秒影片/秒 → 剩 560 秒影片需 280 秒
    it.apply_progress("transcribe", 40, 600, "")
    assert it.stage_text == "正在聽取語音 0:40 / 10:00 · 約剩 5 分鐘"


def test_stage_text_eta_resets_on_stage_change(monkeypatch) -> None:
    """階段切換後估算基準重置，不沿用舊階段的速度。"""
    now = [1000.0]
    monkeypatch.setattr(job_model.time, "monotonic", lambda: now[0])

    it = _item()
    it.apply_progress("transcribe", 0, 600, "")
    now[0] += 20.0
    it.apply_progress("transcribe", 40, 600, "")
    assert "約剩" in it.stage_text

    it.apply_progress("translate", 0, 120, "")  # 換階段 → ETA 清空
    assert it.stage_text == "正在翻譯 0/120 句"

    now[0] += 16.0
    it.apply_progress("translate", 40, 120, "")  # 16 秒 40 句 → 剩 80 句約 32 秒
    assert it.stage_text == "正在翻譯 40/120 句 · 約剩不到 1 分鐘"


def test_stage_text_no_eta_for_verify(monkeypatch) -> None:
    """verify/write 很快，不做剩餘時間估算。"""
    now = [1000.0]
    monkeypatch.setattr(job_model.time, "monotonic", lambda: now[0])

    it = _item()
    it.apply_progress("verify", 0, 120, "")
    now[0] += 60.0
    it.apply_progress("verify", 60, 120, "")
    assert it.stage_text == "正在校對繁中 60/120 句"


# ---- burn_note：燒錄被略過的原因 ----


def test_burn_note_recorded_and_shown_when_done() -> None:
    """stage=burn 且 detail 含「略過」→ 記進 burn_note，完成後併入階段文字。"""
    it = JobItem(job=Job(video_path=Path("a.mp4")), status="running")
    reason = ".vtt 字幕不支援燒錄（僅支援 .srt），已略過"
    it.apply_progress("burn", 1, 1, reason)
    assert it.burn_note == reason

    it.status = "done"
    it.output_path = Path("a.zh-TW.vtt")
    assert it.stage_text == f"完成 → a.zh-TW.vtt（{reason}）"


def test_burn_note_not_set_for_normal_burn() -> None:
    """正常燒錄進度（detail 不含「略過」）不寫 burn_note，完成文字不變。"""
    it = JobItem(job=Job(video_path=Path("a.mp4")), status="running")
    it.apply_progress("burn", 30, 100, "")
    it.apply_progress("translate", 5, 10, "略過")  # 非 burn 階段的「略過」也不算
    assert it.burn_note == ""

    it.status = "done"
    it.output_path = Path("a.zh-TW.srt")
    assert it.stage_text == "完成 → a.zh-TW.srt"


def test_burn_note_cleared_on_retry() -> None:
    from video_translate.app.job_model import JobQueueModel

    model = JobQueueModel()
    (job_id,) = model.add_jobs([Job(video_path=Path("a.mp4"))])
    model.set_status(job_id, "running")
    model.update_progress(job_id, "burn", 1, 1, "字幕不支援燒錄，已略過")
    assert model.item(0).burn_note != ""

    model.set_status(job_id, "error", error_message="boom")
    assert model.reset_for_retry(job_id) is not None
    assert model.item(0).burn_note == ""


# ---- remove_job / clear_finished ----


def test_remove_job() -> None:
    from video_translate.app.job_model import JobQueueModel

    model = JobQueueModel()
    ids = model.add_jobs([Job(video_path=Path(f"{n}.mp4")) for n in "abc"])

    assert model.remove_job(ids[1]) is True
    assert model.rowCount() == 2
    assert [model.item(r).job_id for r in range(2)] == [ids[0], ids[2]]

    # 不存在（已移除）的 id 回 False，不影響其他列
    assert model.remove_job(ids[1]) is False
    assert model.rowCount() == 2

    # 之後對該 id 的事件為 no-op
    model.set_status(ids[1], "running")
    assert all(model.item(r).status == "queued" for r in range(2))


def test_remove_job_emits_row_signals() -> None:
    """remove_job 必須走 beginRemoveRows/endRemoveRows（panel 靠它同步移 widget）。"""
    from video_translate.app.job_model import JobQueueModel

    model = JobQueueModel()
    ids = model.add_jobs([Job(video_path=Path(f"{n}.mp4")) for n in "ab"])
    removed_rows: list[tuple[int, int]] = []
    model.rowsAboutToBeRemoved.connect(lambda _parent, first, last: removed_rows.append((first, last)))

    model.remove_job(ids[0])
    assert removed_rows == [(0, 0)]


def test_clear_finished_only_removes_done() -> None:
    """「清除已完成」只清 done；error/cancelled 留在佇列供重試。"""
    from video_translate.app.job_model import JobQueueModel

    model = JobQueueModel()
    ids = model.add_jobs([Job(video_path=Path(f"{n}.mp4")) for n in "abcd"])
    model.set_status(ids[0], "done", output_path=Path("a.zh-TW.srt"))
    model.set_status(ids[1], "error", error_message="boom")
    model.set_status(ids[2], "cancelled")

    removed = model.clear_finished()
    assert removed == [ids[0]]
    assert [model.item(r).status for r in range(model.rowCount())] == [
        "error",
        "cancelled",
        "queued",
    ]


def test_model_update_progress_and_retry_reset(monkeypatch) -> None:
    """model 走 apply_progress；重試會清 ETA 狀態。"""
    from video_translate.app.job_model import JobQueueModel

    now = [1000.0]
    monkeypatch.setattr(job_model.time, "monotonic", lambda: now[0])

    model = JobQueueModel()
    (job_id,) = model.add_jobs([Job(video_path=Path("a.mp4"))])
    model.set_status(job_id, "running")
    model.update_progress(job_id, "translate", 0, 120)
    now[0] += 20.0
    model.update_progress(job_id, "translate", 10, 120)
    assert "約剩" in model.item(0).stage_text

    model.set_status(job_id, "error", error_message="boom")
    new_id = model.reset_for_retry(job_id)
    assert new_id is not None
    it = model.item(0)
    assert it.stage_text == "等待中"
    assert it._eta_seconds is None
