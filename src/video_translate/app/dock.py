"""Dock 真進度：把批次總進度畫在 app icon 底部（macOS 下載慣例的橫條）。

把 app 丟到背景後，瞄一眼 Dock 就知道整批還剩多少——不必切回視窗
（家電感）。既有的件數 badge 只說「還有幾支」，說不出「做到哪」。

走 Qt 圖示重繪而非 redesign §4.2 的 pyobjc 原案：QPainter 畫在 icon
pixmap 上再 setWindowIcon。理由是 pyobjc 要多一個第三方依賴、只在
macOS 有效，而圖示重繪零依賴又讓 Windows 工作列圖示順帶受益——效果
差別只在「系統畫的進度條」與「我們畫的進度條」，不值得那個代價。

render_progress 刻意是純函式：不讀主題、不碰 app 狀態。Dock 的背景是
系統的桌布不是我們的主題，跟著深淺色變反而會在半數情況下更難看清；
純函式也讓邊界、冪等與「閒置回傳底圖」能直接斷言（見 tests/test_dock.py）。
"""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPixmap

from video_translate.app import tokens

# Dock 圖示的重繪尺寸：Dock 最大 128pt @2x ＝ 256px，放大鏡效果與
# Cmd-Tab 切換器會再放大，多留一級才不會糊
ICON_SIZE = 512

# 進度條配色固定，不跟隨 app 主題——Dock 的背景是使用者的桌布不是我們的
# 主題，跟著深淺色變反而會在半數情況下更難看清。品牌色仍取自 tokens。
#
TRACK_COLOR = tokens.themed_color("bg-surface", dark=False)  # #FFFFFF 不透明白軌道
FILL_COLOR = tokens.themed_color("accent", dark=False)  # #0C7095（對白 5.6:1）
# 白軌道在淺色桌布上要有邊界。alpha 一定要用 setAlpha 設——Qt 把
# "#RRGGBBAA" 讀成 "#AARRGGBB"，直接寫字串會得到完全透明（或整個色相跑掉）
BORDER_ALPHA = 90  # 約 35% 黑

# 版面比例（相對圖示邊長）。位置是比過三個版型挑的：圖示本身底部就有兩條
# 白色字幕條（y 0.66–0.80），在其下方另畫一條細線會變成「第三條橫線」，
# Dock 尺寸下根本分不出哪條是進度。改成蓋住第二條字幕條的位置、並且畫得
# 比字幕條更寬——讀起來是「底部那條變成了進度條」，語意清楚且不新增雜訊。
_BAR_HEIGHT = 0.085
_SIDE_MARGIN = 0.14
_BOTTOM_MARGIN = 0.18


def batch_progress(current: int, total: int, percent: int) -> float:
    """(第幾件, 總件數, 目前這件的百分比) → 批次總進度 0–1。

    刻意吃視窗標題那組已節流的數字，不另建計算來源——Dock 與標題
    永遠講同一個故事（規劃書的「兩邊不講不同故事」）。
    """
    if total <= 0:
        return 0.0
    done = current - 1  # 前面幾件都算做完
    return min(max((done + percent / 100) / total, 0.0), 1.0)


def render_progress(base: QPixmap, progress: float | None) -> QPixmap:
    """把進度條畫在底圖底部，回傳新的 pixmap（底圖不被更動）。

    progress 為 None（閒置／全部完成）時回傳底圖本身：還原就是「什麼
    都沒加」，不留任何進度痕跡。
    """
    if progress is None:
        return base

    progress = min(max(progress, 0.0), 1.0)
    size = base.width()
    canvas = QPixmap(base)  # 複製一份再畫，純函式不得動到底圖

    bar_height = size * _BAR_HEIGHT
    bar_width = size * (1 - 2 * _SIDE_MARGIN)
    left = size * _SIDE_MARGIN
    top = size - size * _BOTTOM_MARGIN - bar_height
    radius = bar_height / 2

    painter = QPainter(canvas)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    border = QColor(0, 0, 0)
    border.setAlpha(BORDER_ALPHA)
    track = QRectF(left, top, bar_width, bar_height)
    painter.setPen(border)
    painter.setBrush(QColor(TRACK_COLOR))
    painter.drawRoundedRect(track, radius, radius)

    if progress > 0:
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(FILL_COLOR))
        # 填色內縮一點，白軌道在兩側留一圈，低進度時也看得出是「條」
        inset = bar_height * 0.18
        fill_track = track.adjusted(inset, inset, -inset, -inset)
        fill = QRectF(
            fill_track.left(),
            fill_track.top(),
            fill_track.width() * progress,
            fill_track.height(),
        )
        fill_radius = fill_track.height() / 2
        painter.setClipRect(fill)
        painter.drawRoundedRect(fill_track, fill_radius, fill_radius)

    painter.end()
    return canvas
