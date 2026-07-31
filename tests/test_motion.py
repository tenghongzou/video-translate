"""動效層測試：工廠的全域約束、三個消費者的行為、以及「不得繞過工廠」的守門。

全域約束見 CONTEXT.md「動效」：≤250ms、無彈跳。三個消費者是 DropZone
drag-over、兩種進度條的數值插值、佇列側欄滑出。
"""

from __future__ import annotations

import os
import re
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QEasingCurve, QMimeData, QPoint, Qt, QUrl  # noqa: E402
from PySide6.QtGui import QColor, QDragEnterEvent, QDropEvent  # noqa: E402
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

from conftest import spin_for, spin_until  # noqa: E402
from video_translate.app import motion, tokens, widgets  # noqa: E402

# QDrag*Event 只存 QMimeData 的指標、不持有所有權——Python 端沒留活口的話
# 事件送到 handler 時 mime 已被回收，讀 mimeData() 直接 segfault
_LIVE_MIME: list[QMimeData] = []


def _drag_event(cls, *paths: str):
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(p) for p in paths])
    _LIVE_MIME.append(mime)
    return cls(
        QPoint(10, 10),
        Qt.DropAction.CopyAction,
        mime,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )


# ---- 動效工廠的全域約束 ----


def test_all_durations_within_global_cap() -> None:
    """全域上限 250ms——工廠公開的每個時長都得在裡面。"""
    assert motion.MAX_DURATION_MS == 250
    for name, value in vars(motion).items():
        if name.startswith("DURATION_"):
            assert 0 < value <= motion.MAX_DURATION_MS, f"{name}={value} 超出上限"


def test_easing_never_overshoots() -> None:
    """「無彈跳」的實質定義：緩動曲線全程不衝過頭、不回彈。

    OutBack/OutElastic/OutBounce 這類會讓 valueForProgress 跑出 [0,1]。
    """
    curve = QEasingCurve(motion.EASING)
    values = [curve.valueForProgress(t / 100) for t in range(101)]
    assert all(0.0 <= v <= 1.0 for v in values), "緩動曲線衝出 [0,1]，會有彈跳感"
    assert values == sorted(values), "緩動曲線非單調，會有回彈"


def test_animator_applies_cap_and_easing(qapp) -> None:
    widget = QWidget()
    anim = motion.animator(widget, b"windowOpacity", duration=motion.DURATION_SLIDE)
    assert anim.duration() == motion.DURATION_SLIDE
    assert anim.easingCurve().type() == motion.EASING


def test_animator_rejects_durations_over_cap(qapp) -> None:
    """時長上限由工廠強制——寫錯早點炸，別等使用者看到拖沓的動畫。"""
    widget = QWidget()
    with pytest.raises(ValueError):
        motion.animator(widget, b"windowOpacity", duration=motion.MAX_DURATION_MS + 1)
    with pytest.raises(ValueError):
        motion.animator(widget, b"windowOpacity", duration=0)


def test_glide_reports_whether_it_started(qapp) -> None:
    """沒有可動的距離時 finished 不會發射——呼叫端得知道，才能自己補終態。"""
    widget = QWidget()
    widget.setWindowOpacity(0.0)
    anim = motion.animator(widget, b"windowOpacity", duration=motion.DURATION_FAST)
    assert motion.glide(anim, 0.0, 1.0) is True
    assert motion.glide(anim, 0.5, 0.5) is False
    assert anim.state() != anim.State.Running, "同值呼叫要停掉還在跑的舊動畫"


def test_glide_converges_to_target(qapp) -> None:
    widget = QWidget()
    widget.setWindowOpacity(0.0)
    anim = motion.animator(widget, b"windowOpacity", duration=motion.DURATION_FAST)
    motion.glide(anim, 0.0, 1.0)
    spin_until(qapp, lambda: anim.state() != anim.State.Running, what="動畫結束")
    assert widget.windowOpacity() == pytest.approx(1.0)


# ---- 消費者一：DropZone drag-over ----


def test_drag_over_transition_runs_and_reverts(qapp) -> None:
    from video_translate.app.drop_zone import DropZone

    zone = DropZone()
    assert zone.hover_progress() == 0.0

    zone.dragEnterEvent(_drag_event(QDragEnterEvent, "/v/a.mp4"))
    spin_until(qapp, lambda: zone.hover_progress() == 1.0, what="drag-over 過渡完成")

    zone.dropEvent(_drag_event(QDropEvent, "/v/a.mp4"))
    spin_until(qapp, lambda: zone.hover_progress() == 0.0, what="放開後還原")


def test_rejected_drag_does_not_trigger_transition(qapp) -> None:
    """拖入非影片檔不該給出「會被接住」的視覺承諾。"""
    from video_translate.app.drop_zone import DropZone

    zone = DropZone()
    zone.dragEnterEvent(_drag_event(QDragEnterEvent, "/v/notes.txt"))
    # 給足超過一次過渡的時間，確認它真的從頭到尾沒動過
    spin_for(qapp, motion.DURATION_TRANSITION / 1000 * 2)
    assert zone.hover_progress() == 0.0


def test_drag_over_grows_icon(qapp) -> None:
    """圖示 1.05 倍是規格的一部分，且不得撐開版面。"""
    from video_translate.app.drop_zone import DropZone

    zone = DropZone()
    resting = zone._icon.pixmap().deviceIndependentSize().width()
    box = zone._icon.size()

    zone.dragEnterEvent(_drag_event(QDragEnterEvent, "/v/a.mp4"))
    spin_until(qapp, lambda: zone.hover_progress() == 1.0, what="drag-over 過渡完成")

    grown = zone._icon.pixmap().deviceIndependentSize().width()
    assert grown > resting
    assert zone._icon.size() == box, "圖示放大不得改變佔位，否則版面會抖"


# ---- 消費者二：兩種進度條的數值插值 ----


def test_slim_bar_interpolates_to_target(qapp) -> None:
    bar = widgets.SlimProgressBar()
    bar.setRange(0, 100)
    bar.resize(100, 8)
    bar.setValue(80)

    # 真值立刻就位：輔助技術讀到的是誠實的進度，不是插值中的半路值
    assert bar.value() == 80
    spin_until(qapp, lambda: bar.display_value() == pytest.approx(80.0), what="細條插值收斂")


def test_ring_interpolates_to_target(qapp) -> None:
    ring = widgets.RingProgress()
    ring.set_percent(70)

    assert ring.percent() == 70
    spin_until(qapp, lambda: ring.display_percent() == pytest.approx(70.0), what="環形插值收斂")


def test_slim_bar_error_state_still_turns_red(qapp) -> None:
    """插值改動不得讓錯誤態轉紅退步——直接看畫出來的像素。"""
    bar = widgets.SlimProgressBar()
    bar.setRange(0, 100)
    bar.resize(100, 8)
    bar.setValue(100)
    spin_until(qapp, lambda: bar.display_value() == pytest.approx(100.0), what="插值收斂")

    def fill_colours() -> set[str]:
        image = bar.grab().toImage()
        return {
            QColor(image.pixel(x, y)).name()
            for x in range(image.width())
            for y in range(image.height())
        }

    assert QColor(tokens.color("accent")).name() in fill_colours()
    bar.set_error(True)
    assert QColor(tokens.color("status-error")).name() in fill_colours()


def test_download_failure_still_paints_red(qapp) -> None:
    """SetupCard 的失敗路徑：show_failure() 會重設同一個範圍，
    顯示值不得被歸零——否則長度 0，錯誤紅整條畫不出來。"""
    from video_translate.app.setup_card import SetupCard

    card = SetupCard()
    card.resize(300, 120)
    card.show_progress("下載中 1.2 GB / 4.3 GB", 60)
    spin_until(
        qapp, lambda: card._progress.display_value() > 0, what="下載進度插值開始"
    )
    settled = card._progress.display_value()

    card.show_failure("下載失敗")
    assert card._progress.display_value() == pytest.approx(settled), "重設同範圍不得歸零"

    image = card._progress.grab().toImage()
    colours = {
        QColor(image.pixel(x, y)).name()
        for x in range(image.width())
        for y in range(image.height())
    }
    assert QColor(tokens.color("status-error")).name() in colours


def test_indeterminate_bar_unaffected_by_interpolation(qapp) -> None:
    """setRange(0, 0) 的滑動片段模式不吃數值插值，切換模式不留殘值。"""
    bar = widgets.SlimProgressBar()
    bar.setRange(0, 100)
    bar.resize(100, 8)
    bar.setValue(90)
    spin_until(qapp, lambda: bar.display_value() == pytest.approx(90.0), what="插值收斂")

    bar.setRange(0, 0)
    assert bar.display_value() == pytest.approx(0.0)


# ---- 消費者三：佇列側欄滑出／收合 ----


def test_sidebar_slides_out_and_back_to_correct_widths(qapp, tmp_path, monkeypatch) -> None:
    """滑出的終態寬度要正確，收合的終態是真的隱藏（而非留一條 0 寬空殼）。"""
    from PySide6.QtCore import QSettings

    from video_translate.app import main_window, queue_store, settings_dialog
    from video_translate.core import asr, model_store
    from video_translate.core.types import Job

    monkeypatch.setattr(model_store, "has_gguf", lambda filename: True)
    monkeypatch.setattr(asr, "is_whisper_cached", lambda model_name: True)
    monkeypatch.setattr(queue_store, "pending_path", lambda: tmp_path / "pending.json")
    monkeypatch.setattr(
        settings_dialog,
        "open_settings",
        lambda: QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat),
    )
    monkeypatch.setattr(main_window.PipelineWorker, "start", lambda self, *a: None)

    window = main_window.MainWindow()
    window.show()
    qapp.processEvents()
    sidebar = window._sidebar

    window._model.add_jobs([Job(video_path=Path("a.mp4")), Job(video_path=Path("b.mp4"))])
    spin_until(qapp, lambda: sidebar.width() == main_window._SIDEBAR_WIDTH, what="側欄滑出到位")
    assert sidebar.isVisible()

    window._toggle_sidebar()
    spin_until(qapp, lambda: sidebar.isHidden(), what="側欄收合完成")

    window._toggle_sidebar()
    spin_until(qapp, lambda: sidebar.width() == main_window._SIDEBAR_WIDTH, what="側欄再次滑出")

    # 滑出才剛開始就切回來：沒有可動的距離，仍必須真的隱藏（不是停在 0 寬的空殼）
    window._toggle_sidebar()
    spin_until(qapp, lambda: sidebar.isHidden(), what="第二次收合")
    window._toggle_sidebar()
    window._toggle_sidebar()  # 不給動畫推進的機會就切回
    spin_until(qapp, lambda: sidebar.isHidden(), what="立刻反悔後仍收合")

    window._confirm_close = lambda: True
    window.close()
    qapp.processEvents()


# ---- 守門：app 層不得繞過工廠直接建動畫 ----

_APP_DIR = Path(tokens.__file__).parent

# Qt 的動畫類與緩動曲線一律只能出現在 motion.py。
# 刻意不管 QTimer——app 裡它多半不是動畫（確認條自動收起、拒收提示逾時、
# 標題節流），而 duration/easing 的約束本來就是 QPropertyAnimation 的概念。
_DIRECT_ANIMATION = re.compile(
    r"QPropertyAnimation\s*\(|QVariantAnimation\s*\(|QTimeLine\s*\(|"
    r"QParallelAnimationGroup\s*\(|QSequentialAnimationGroup\s*\(|"
    r"QEasingCurve|setEasingCurve\s*\(|setDuration\s*\("
)


def test_no_animation_built_outside_the_factory() -> None:
    offenders: list[str] = []
    for path in sorted(_APP_DIR.rglob("*.py")):
        if path.name == "motion.py":
            continue
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if _DIRECT_ANIMATION.search(line):
                offenders.append(f"{path.name}:{lineno}: {line.strip()}")
    assert not offenders, "動畫一律經 motion 工廠產生：\n" + "\n".join(offenders)


def test_gate_actually_catches_a_direct_animation() -> None:
    """守門正則的自我測試——別讓永遠綠燈的空守門矇混過關。"""
    assert _DIRECT_ANIMATION.search("anim = QPropertyAnimation(self, b'geometry')")
    assert _DIRECT_ANIMATION.search("anim.setEasingCurve(QEasingCurve.Type.OutBack)")
    assert _DIRECT_ANIMATION.search("anim.setDuration(400)")
    assert not _DIRECT_ANIMATION.search("anim = motion.animator(self, b'geometry', duration=150)")
