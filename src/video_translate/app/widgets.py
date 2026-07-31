"""自訂繪製元件：進度條（全 app 唯一一種）、狀態點、inline banner。

所有元件在 paint / 套樣式時讀 tokens，深淺色切換只需重繪或
重套一次樣式（見 tokens.subscribe_color_scheme）。
"""

from __future__ import annotations

from PySide6.QtCore import Property, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QToolButton,
    QWidget,
)

from video_translate.app import icons, motion, theme, tokens


class SlimProgressBar(QProgressBar):
    """4px 細線進度條——全 app 統一的唯一進度元件。

    繼承 QProgressBar 保留輔助技術的進度語意與既有 API：
    - setRange(0, 100) + setValue(n)：一般進度
    - setRange(0, 0)：indeterminate（滑動片段動畫）
    - set_error(True)：fill 轉錯誤色（下載/處理失敗時）

    畫出來的長度是插值後的顯示值（不跳格），QProgressBar 自己的 value
    仍立刻是真值——輔助技術該聽到誠實的進度，不是動畫的半路值。
    """

    _BAR_HEIGHT = 4
    _SEGMENT_RATIO = 0.3  # indeterminate 滑動片段佔寬度比例

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(8)
        self.setTextVisible(False)
        self._error = False
        self._offset = 0.0
        self._display = 0.0
        self._fill_animation = motion.animator(
            self, b"displayValue", duration=motion.DURATION_FAST
        )
        self._timer = QTimer(self)
        self._timer.setInterval(33)
        self._timer.timeout.connect(self._advance)

    # ---- 顯示值（插值後）----

    def display_value(self) -> float:
        return self._display

    def _set_display_value(self, value: float) -> None:
        self._display = value
        self.update()

    displayValue = Property(float, display_value, _set_display_value)

    def setValue(self, value: int) -> None:  # noqa: N802
        super().setValue(value)  # 真值立刻就位（輔助技術讀這個）
        motion.glide(self._fill_animation, self._display, float(self.value()))

    def set_error(self, error: bool) -> None:
        if self._error != error:
            self._error = error
            self.update()

    # 進度模式切換與顯隱都要同步動畫計時器（隱藏時不空轉）
    def setRange(self, minimum: int, maximum: int) -> None:  # noqa: N802
        # 只有「範圍真的變了」才歸零顯示值。呼叫端（如 SetupCard）每次更新
        # 進度都會先重設同一個範圍，無條件歸零會讓填色每格從 0 重滑一次
        # （鋸齒），失敗時更會讓錯誤紅完全畫不出來（長度 0）
        changed = (minimum, maximum) != (self.minimum(), self.maximum())
        super().setRange(minimum, maximum)
        if changed:
            self._fill_animation.stop()
            self._set_display_value(0.0)
        self._sync_timer()

    def reset(self) -> None:
        """QProgressBar.reset() 會把 value 打回 minimum——顯示值要跟上。"""
        super().reset()
        self._fill_animation.stop()
        self._set_display_value(float(self.minimum()))

    def showEvent(self, event) -> None:  # noqa: ANN001
        super().showEvent(event)
        self._sync_timer()

    def hideEvent(self, event) -> None:  # noqa: ANN001
        super().hideEvent(event)
        self._timer.stop()

    def _is_indeterminate(self) -> bool:
        return self.minimum() == 0 and self.maximum() == 0

    def _sync_timer(self) -> None:
        if self._is_indeterminate() and self.isVisible():
            self._timer.start()
        else:
            self._timer.stop()

    def _advance(self) -> None:
        self._offset = (self._offset + 0.015) % 1.0
        self.update()

    def paintEvent(self, event) -> None:  # noqa: ANN001
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QColor(0, 0, 0, 0))
        width = self.width()
        y = (self.height() - self._BAR_HEIGHT) / 2
        radius = self._BAR_HEIGHT / 2

        painter.setBrush(tokens.qcolor("progress-track"))
        painter.drawRoundedRect(QRectF(0, y, width, self._BAR_HEIGHT), radius, radius)

        fill = tokens.color("status-error" if self._error else "accent")
        painter.setBrush(QColor(fill))
        if self._is_indeterminate():
            segment = width * self._SEGMENT_RATIO
            x = self._offset * (width + segment) - segment
            rect = QRectF(x, y, segment, self._BAR_HEIGHT).intersected(
                QRectF(0, y, width, self._BAR_HEIGHT)
            )
            if rect.width() > 0:
                painter.drawRoundedRect(rect, radius, radius)
        elif self.maximum() > self.minimum():
            ratio = (self._display - self.minimum()) / (self.maximum() - self.minimum())
            if ratio > 0:
                painter.drawRoundedRect(
                    QRectF(0, y, width * ratio, self._BAR_HEIGHT), radius, radius
                )


class RingProgress(QWidget):
    """環形進度（0–100）：處理中場景的視覺主角，中央顯示百分比。"""

    _THICKNESS = 6
    # 環徑固定：中央百分比綁在字階 Title 上，直徑不能單獨調（會蓋不住文字）
    _DIAMETER = 96

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(self._DIAMETER, self._DIAMETER)
        self._percent = 0
        self._display = 0.0
        self._arc_animation = motion.animator(
            self, b"displayPercent", duration=motion.DURATION_FAST
        )
        # 中央百分比：字階 Title＋等寬數字（0→100 推進時數字不左右晃）
        tokens.apply_type(self, tokens.TITLE, tabular=True)

    def set_percent(self, percent: int) -> None:
        percent = max(0, min(100, percent))
        if percent != self._percent:
            self._percent = percent
            motion.glide(self._arc_animation, self._display, float(percent))

    def percent(self) -> int:
        """真值（輔助技術與視窗標題用的那個），非插值中的顯示值。"""
        return self._percent

    # ---- 顯示值（插值後）----

    def display_percent(self) -> float:
        return self._display

    def _set_display_percent(self, value: float) -> None:
        self._display = value
        self.update()

    displayPercent = Property(float, display_percent, _set_display_percent)

    def paintEvent(self, event) -> None:  # noqa: ANN001
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        half = self._THICKNESS / 2
        rect = QRectF(self.rect()).adjusted(half + 1, half + 1, -half - 1, -half - 1)

        track_pen = QPen(tokens.qcolor("progress-track"))
        track_pen.setWidthF(self._THICKNESS)
        painter.setPen(track_pen)
        painter.drawEllipse(rect)

        if self._display > 0:
            arc_pen = QPen(QColor(tokens.color("accent")))
            arc_pen.setWidthF(self._THICKNESS)
            arc_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(arc_pen)
            # 12 點鐘方向起、順時針（Qt 角度單位是 1/16 度，逆時針為正）
            painter.drawArc(rect, 90 * 16, -int(self._display / 100 * 360 * 16))

        painter.setFont(self.font())
        painter.setPen(QColor(tokens.color("text-primary")))
        painter.drawText(
            self.rect(), Qt.AlignmentFlag.AlignCenter, f"{round(self._display)}%"
        )


class StatusDot(QWidget):
    """引擎健康狀態點（自繪圓形，取代字元 ●——尺寸與對齊可控）。

    state: ok / checking / error；顏色在 paint 時讀 token，
    主題切換只需 update()。
    """

    _STATE_TOKENS = {
        "ok": "status-done",
        "checking": "status-queued",
        "error": "status-error",
    }
    _DIAMETER = 8

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(14, 14)
        self._state = "checking"

    def set_state(self, state: str) -> None:
        if state != self._state:
            self._state = state
            self.update()

    def paintEvent(self, event) -> None:  # noqa: ANN001
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        token = self._STATE_TOKENS.get(self._state, "status-queued")
        painter.setPen(QColor(0, 0, 0, 0))
        painter.setBrush(QColor(tokens.color(token)))
        x = (self.width() - self._DIAMETER) / 2
        y = (self.height() - self._DIAMETER) / 2
        painter.drawEllipse(QRectF(x, y, self._DIAMETER, self._DIAMETER))


class InlineBanner(QFrame):
    """嵌入版面的橫幅（取代飄浮 InfoBar）：圖示＋訊息＋動作＋關閉。

    tone="warning"（預設）＝琥珀警示；tone="info"＝中性提示
    （accent 微染，用於「已加入 N 支影片」這類非警示訊息）。
    """

    closed = Signal()

    def __init__(
        self, message: str, parent: QWidget | None = None, *, tone: str = "warning"
    ) -> None:
        super().__init__(parent)
        self._tone = tone
        self.setObjectName("inlineBanner")

        layout = QHBoxLayout(self)
        layout.setContentsMargins(
            tokens.SPACING_MD, tokens.SPACING_SM, tokens.SPACING_SM, tokens.SPACING_SM
        )
        layout.setSpacing(tokens.SPACING_SM)

        self._icon = QLabel(self)
        self._icon.setFixedSize(16, 16)
        layout.addWidget(self._icon, 0)

        self._message_label = QLabel(message, self)
        self._message_label.setWordWrap(True)
        tokens.apply_type(self._message_label, tokens.BODY)
        layout.addWidget(self._message_label, 1)

        self._close_button = QToolButton(self)
        self._close_button.setToolTip("關閉提示")
        self._close_button.setAccessibleName("關閉提示")
        self._close_button.clicked.connect(self._on_close_clicked)
        layout.addWidget(self._close_button, 0)
        theme.ensure_keyboard_focus(self._close_button)

        prefix = "警示" if tone == "warning" else "提示"
        self.setAccessibleName(f"{prefix}：{message}")
        self._apply_style()
        tokens.subscribe_color_scheme(self._apply_style)

    def set_message(self, message: str) -> None:
        self._message_label.setText(message)
        prefix = "警示" if self._tone == "warning" else "提示"
        self.setAccessibleName(f"{prefix}：{message}")

    def add_action(self, text: str, slot) -> QPushButton:  # noqa: ANN001
        """在關閉鈕前插入一顆動作按鈕（例如「重試下載」）。"""
        button = QPushButton(text, self)
        button.clicked.connect(slot)
        theme.ensure_keyboard_focus(button)
        layout: QHBoxLayout = self.layout()  # type: ignore[assignment]
        layout.insertWidget(layout.count() - 1, button, 0)
        return button

    def _on_close_clicked(self) -> None:
        self.closed.emit()

    def _apply_style(self) -> None:
        if self._tone == "warning":
            tint = tokens.color("status-warning-tint")
            icon_name, icon_color = "warning", tokens.color("status-warning")
        else:
            tint = tokens.color("accent-tint")
            icon_name, icon_color = "film", tokens.color("accent")
        self.setStyleSheet(
            f"""
QFrame#inlineBanner {{
    background: {tint};
    border: 1px solid {tokens.color("border-hairline")};
    border-radius: {tokens.RADIUS_CONTROL}px;
}}
QFrame#inlineBanner QLabel {{
    background: transparent;
    border: none;
}}
"""
        )
        self._icon.setPixmap(icons.pixmap(icon_name, icon_color, 16))
        self._close_button.setIcon(icons.icon("x", tokens.color("text-secondary"), 14))
