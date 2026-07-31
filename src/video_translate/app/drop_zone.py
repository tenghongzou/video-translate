"""拖放區：接受影片檔拖入，或點擊／按 Enter 開啟檔案對話框。"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Property, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QDragEnterEvent,
    QDragLeaveEvent,
    QDragMoveEvent,
    QDropEvent,
    QFocusEvent,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPen,
)
from PySide6.QtWidgets import QFileDialog, QLabel, QVBoxLayout, QWidget

from video_translate.app import icons, motion, theme, tokens
from video_translate.core.types import VIDEO_EXTENSIONS

# 拒絕提示顯示秒數（拖入非影片檔時的次標訊息）
_HINT_TIMEOUT_MS = 4000

# 圖示常態尺寸與 drag-over 時的放大倍率；標籤佔位取放大後的尺寸，
# 放大才不會把版面撐開（懸停時整塊往外跳比不動還糟）
_ICON_SIZE = 32
_ICON_HOVER_SCALE = 1.05
_ICON_BOX = round(_ICON_SIZE * _ICON_HOVER_SCALE)

_SUBTITLE_TEXT = "或點擊選擇檔案（⌘O）"
_REJECT_HINT = "只能加入影片檔（mp4、mkv、mov 等）"


def _border_color() -> str:
    """常態虛線邊框色：對實際落底色（淺 #F5F5F7／深 #1E1E20）皆達 3:1。"""
    return "#8C8C8C" if tokens.is_dark() else "#767676"


def _secondary_text_color() -> str:
    """次要文字灰：依主題挑達對比標準的灰階。"""
    return theme.secondary_text_color()


def _accent_color() -> QColor:
    return QColor(tokens.color("accent"))


def _blend(start: QColor, end: QColor, ratio: float) -> QColor:
    """兩色線性內插（drag-over 過渡中的邊框色）。"""
    return QColor(
        *(
            round(a + (b - a) * ratio)
            for a, b in zip(start.getRgb()[:3], end.getRgb()[:3])
        )
    )


def _extract_video_paths(mime) -> list[Path]:
    """從 mime data 取出符合影片副檔名的本機檔案路徑。"""
    if not mime.hasUrls():
        return []
    paths: list[Path] = []
    for url in mime.urls():
        if not url.isLocalFile():
            continue
        p = Path(url.toLocalFile())
        if p.suffix.lower() in VIDEO_EXTENSIONS:
            paths.append(p)
    return paths


class DropZone(QWidget):
    """大面積虛線框拖放區（可鍵盤聚焦，Enter/Space 開檔）。"""

    filesDropped = Signal(list)  # list[Path]

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.setMinimumHeight(160)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        # 鍵盤可達：Tab 聚焦後可用 Enter/Space 開檔
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName("加入影片")
        self.setAccessibleDescription("拖放影片檔到這裡，或按 Enter 選擇檔案")
        self._active = False
        # drag-over 過渡的進度 0→1：邊框、底色與圖示尺寸都由它插值出來，
        # 一個值驅動三個視覺變化，不會各動各的
        self._hover = 0.0
        self._icon_key: tuple[str, int] | None = None  # 目前圖示的（色, 尺寸）
        self._hover_animation = motion.animator(
            self, b"hoverProgress", duration=motion.DURATION_TRANSITION
        )

        layout = QVBoxLayout(self)
        layout.setSpacing(6)
        layout.addStretch(1)

        # 影片圖示：常態跟隨次要文字色，drag-over / 聚焦時換主題色
        self._icon = QLabel(self)
        self._icon.setFixedSize(_ICON_BOX, _ICON_BOX)
        self._icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self._icon, 0, Qt.AlignmentFlag.AlignHCenter)

        # 主標／次標拆兩個 QLabel；字級一律走字階（空投遞標題與其他場景標題同級）
        self._title_label = QLabel("拖放影片到這裡（支援多檔）", self)
        self._title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        tokens.apply_type(self._title_label, tokens.TITLE)
        self._title_label.setStyleSheet("color: palette(text); background: transparent;")
        layout.addWidget(self._title_label)

        self._subtitle_label = QLabel(_SUBTITLE_TEXT, self)
        self._subtitle_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        tokens.apply_type(self._subtitle_label, tokens.BODY)
        layout.addWidget(self._subtitle_label)

        layout.addStretch(1)

        # 拖入被拒絕時的暫時提示，數秒後還原次標
        self._hint_timer = QTimer(self)
        self._hint_timer.setSingleShot(True)
        self._hint_timer.timeout.connect(self._restore_subtitle)

        self._apply_palette()
        # 主題切換時重染圖示與次標（bound method，receiver 銷毀時 Qt 自動斷線）
        tokens.subscribe_color_scheme(self._apply_palette)

    # ---- 拖放 ----

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if _extract_video_paths(event.mimeData()):
            event.acceptProposedAction()
            self._set_active(True)
        else:
            # 拒絕拖入不能無聲：說明原因（事件已 ignore 拿不到 leave，靠計時器還原）
            if event.mimeData().hasUrls():
                self._show_hint(_REJECT_HINT)
            event.ignore()

    def dragMoveEvent(self, event: QDragMoveEvent) -> None:
        if self._active:
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragLeaveEvent(self, event: QDragLeaveEvent) -> None:
        self._set_active(False)
        event.accept()

    def dropEvent(self, event: QDropEvent) -> None:
        self._set_active(False)
        mime = event.mimeData()
        paths = _extract_video_paths(mime)
        if paths:
            event.acceptProposedAction()
            # 混合拖入：說明略過了幾個非影片檔，避免「少了檔案」的困惑
            skipped = sum(1 for url in mime.urls() if url.isLocalFile()) - len(paths)
            if skipped > 0:
                self._show_hint(f"已略過 {skipped} 個非影片檔")
            self.filesDropped.emit(paths)
        else:
            event.ignore()

    # ---- 點擊 / 鍵盤開檔 ----

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self._open_file_dialog()
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self._open_file_dialog()
            event.accept()
            return
        super().keyPressEvent(event)

    def _open_file_dialog(self) -> None:
        patterns = " ".join(f"*{ext}" for ext in sorted(VIDEO_EXTENSIONS))
        files, _ = QFileDialog.getOpenFileNames(self, "選擇影片檔", "", f"影片檔 ({patterns})")
        paths = [Path(f) for f in files if Path(f).suffix.lower() in VIDEO_EXTENSIONS]
        if paths:
            self.filesDropped.emit(paths)

    # ---- 外觀 ----

    def _set_active(self, active: bool) -> None:
        if self._active != active:
            self._active = active
            motion.glide(self._hover_animation, self._hover, 1.0 if active else 0.0)

    # ---- drag-over 過渡（0＝常態、1＝完全懸停）----

    def hover_progress(self) -> float:
        return self._hover

    def _set_hover_progress(self, value: float) -> None:
        self._hover = value
        self._update_icon()
        self.update()

    # 動畫要寫的 Qt 屬性（動畫本身由 motion 工廠產生）
    hoverProgress = Property(float, hover_progress, _set_hover_progress)

    def _apply_palette(self) -> None:
        """依目前主題重染次標與圖示（初始化與主題切換時呼叫）。"""
        self._restore_subtitle()
        self._update_icon()

    def _show_hint(self, text: str) -> None:
        """次標暫時顯示拒絕原因（錯誤色），_HINT_TIMEOUT_MS 後自動還原。"""
        self._subtitle_label.setText(text)
        self._subtitle_label.setStyleSheet(
            f"color: {theme.status_color('error')}; background: transparent;"
        )
        self._hint_timer.start(_HINT_TIMEOUT_MS)

    def _restore_subtitle(self) -> None:
        self._hint_timer.stop()
        self._subtitle_label.setText(_SUBTITLE_TEXT)
        self._subtitle_label.setStyleSheet(
            f"color: {_secondary_text_color()}; background: transparent;"
        )

    def _update_icon(self) -> None:
        """圖示顏色：drag-over / 聚焦時用主題色，常態跟隨次要文字色；
        尺寸隨 drag-over 進度放大到 1.05 倍（同像素尺寸不重畫）。"""
        color = tokens.color("accent") if (self._active or self.hasFocus()) else _secondary_text_color()
        size = round(_ICON_SIZE * (1 + (_ICON_HOVER_SCALE - 1) * self._hover))
        if (color, size) == self._icon_key:
            return  # 過渡每幀都會進來，同一張圖不重設（免得每幀觸發重排）
        self._icon_key = (color, size)
        self._icon.setPixmap(icons.pixmap("film", color, size))

    def focusInEvent(self, event: QFocusEvent) -> None:
        self._update_icon()
        self.update()
        super().focusInEvent(event)

    def focusOutEvent(self, event: QFocusEvent) -> None:
        self._update_icon()
        self.update()
        super().focusOutEvent(event)

    def paintEvent(self, event) -> None:  # noqa: ANN001
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self._hover > 0:
            # drag-over：虛線淡出成 accent 實線 2px、底色染上 accent-tint。
            # 線型不能插值，過半才切實線——單一切換點比抖動的虛實交替乾淨
            pen = QPen(_blend(QColor(_border_color()), _accent_color(), self._hover))
            pen.setWidth(2)
            pen.setStyle(
                Qt.PenStyle.SolidLine if self._hover >= 0.5 else Qt.PenStyle.DashLine
            )
            # 底色濃度直接取 accent-tint token（深淺兩套濃度不同，不能寫死）
            fill = tokens.qcolor("accent-tint")
            fill.setAlpha(round(fill.alpha() * self._hover))
            painter.setBrush(fill)
        elif self.hasFocus():
            # 鍵盤聚焦：實線 focus ring（主題色）
            pen = QPen(_accent_color())
            pen.setWidth(2)
            pen.setStyle(Qt.PenStyle.SolidLine)
        else:
            pen = QPen(QColor(_border_color()))
            pen.setWidth(2)
            pen.setStyle(Qt.PenStyle.DashLine)
        painter.setPen(pen)
        rect = self.rect().adjusted(6, 6, -6, -6)
        painter.drawRoundedRect(rect, tokens.RADIUS_DROPZONE, tokens.RADIUS_DROPZONE)
