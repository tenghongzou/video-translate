"""Dock 真進度：批次總進度換算與圖示重繪的純函式直測。

畫進度刻意做成純函式（底圖, 進度）→ pixmap：不讀主題、不碰 app 狀態，
所以邊界、冪等與「閒置回傳底圖」都能直接斷言（見 spec 的 Testing Decisions）。
"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")

from PySide6.QtGui import QColor, QPixmap  # noqa: E402

from video_translate.app import dock, icons  # noqa: E402


@pytest.fixture()
def base(qapp) -> QPixmap:
    return icons.app_icon_pixmap(dock.ICON_SIZE)


# ---- 批次總進度換算（與視窗標題共用同一組數字）----


@pytest.mark.parametrize(
    ("current", "total", "percent", "expected"),
    [
        (1, 1, 0, 0.0),  # 第一件剛開始
        (1, 1, 100, 1.0),  # 唯一一件做完
        (2, 4, 50, 0.375),  # 一件已完成 + 第二件半途 → 1.5/4
        (1, 4, 0, 0.0),
        (4, 4, 100, 1.0),
    ],
)
def test_batch_progress(current: int, total: int, percent: int, expected: float) -> None:
    assert dock.batch_progress(current, total, percent) == pytest.approx(expected)


def test_batch_progress_survives_empty_queue() -> None:
    """總數 0 不該炸（清空佇列與更新競態時會撞到）。"""
    assert dock.batch_progress(1, 0, 50) == 0.0


# ---- 圖示重繪：純函式的邊界與不變式 ----


def test_idle_returns_the_base_untouched(base) -> None:
    """閒置＝什麼都沒加：直接回底圖本身，還原不留痕跡。"""
    assert dock.render_progress(base, None) is base


def test_zero_progress_is_visibly_different_from_idle(base) -> None:
    """0% 不等於閒置——軌道要出現，使用者才知道「開始了、還沒動」。"""
    assert dock.render_progress(base, 0.0).toImage() != base.toImage()


def test_full_progress_differs_from_zero(base) -> None:
    assert dock.render_progress(base, 1.0).toImage() != dock.render_progress(base, 0.0).toImage()


def test_track_border_is_actually_visible(base) -> None:
    """輪廓必須真的畫得出來。

    回歸：邊框色原本寫成 "#0000005D"，但 Qt 把 8 碼十六進位讀成
    #AARRGGBB——alpha 變 0，輪廓整條隱形，註解宣稱的對比保證是假的。
    """
    assert 0 < dock.BORDER_ALPHA < 255
    border = QColor(0, 0, 0)
    border.setAlpha(dock.BORDER_ALPHA)
    assert border.alpha() == dock.BORDER_ALPHA

    # 白軌道邊緣應出現介於白與底圖之間的暗色像素（＝輪廓真的畫上去了）
    image = dock.render_progress(base, 0.0).toImage()
    row = int(image.height() * (1 - _BOTTOM_MARGIN_APPROX))
    lightness = [QColor(image.pixel(x, row)).lightness() for x in range(image.width())]
    assert min(lightness) < 200, "軌道邊緣沒有比白色更暗的輪廓像素"


_BOTTOM_MARGIN_APPROX = 0.18 + 0.085 / 2  # 進度條的垂直中線附近


def test_progress_is_monotonic_in_filled_pixels(base) -> None:
    """填色長度隨進度單調成長——「有進度時像素確實改變」的實質版本。"""
    fill = QColor(dock.FILL_COLOR).rgb()

    def filled(progress: float) -> int:
        image = dock.render_progress(base, progress).toImage()
        return sum(
            image.pixel(x, y) == fill
            for y in range(image.height())
            for x in range(image.width())
        )

    counts = [filled(p) for p in (0.0, 0.25, 0.5, 0.75, 1.0)]
    assert counts == sorted(counts)
    assert counts[0] < counts[-1]


def test_same_value_renders_identically(base) -> None:
    """同值重畫冪等：節流沒攔住的重複更新不會讓 Dock 圖示閃爍。"""
    assert dock.render_progress(base, 0.4).toImage() == dock.render_progress(base, 0.4).toImage()


def test_out_of_range_is_clamped(base) -> None:
    assert dock.render_progress(base, -0.5).toImage() == dock.render_progress(base, 0.0).toImage()
    assert dock.render_progress(base, 1.5).toImage() == dock.render_progress(base, 1.0).toImage()


def test_base_is_not_mutated(base) -> None:
    """純函式的核心：畫完之後底圖必須原封不動，否則還原會拿到髒底圖。"""
    before = base.toImage()
    dock.render_progress(base, 0.6)
    assert base.toImage() == before


def test_size_is_preserved(base) -> None:
    assert dock.render_progress(base, 0.5).size() == base.size()
