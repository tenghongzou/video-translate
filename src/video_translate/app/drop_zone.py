"""拖放區：接受影片檔拖入，或點擊開啟檔案對話框。"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import (
    QColor,
    QDragEnterEvent,
    QDragLeaveEvent,
    QDragMoveEvent,
    QDropEvent,
    QMouseEvent,
    QPainter,
    QPen,
)
from PySide6.QtWidgets import QFileDialog, QLabel, QVBoxLayout, QWidget

from video_translate.core.types import VIDEO_EXTENSIONS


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
    """大面積虛線框拖放區。"""

    filesDropped = Signal(list)  # list[Path]

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.setMinimumHeight(160)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._active = False

        layout = QVBoxLayout(self)
        label = QLabel("🎬 拖放影片到這裡（支援多檔）\n或點擊選擇檔案", self)
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        label.setStyleSheet("font-size: 16px; color: palette(text); background: transparent;")
        layout.addWidget(label)

    # ---- 拖放 ----

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if _extract_video_paths(event.mimeData()):
            event.acceptProposedAction()
            self._set_active(True)
        else:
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
        paths = _extract_video_paths(event.mimeData())
        if paths:
            event.acceptProposedAction()
            self.filesDropped.emit(paths)
        else:
            event.ignore()

    # ---- 點擊開檔 ----

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self._open_file_dialog()
        super().mouseReleaseEvent(event)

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
            self.update()

    def paintEvent(self, event) -> None:  # noqa: ANN001
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        color = QColor("#0078d4") if self._active else QColor("#9a9a9a")
        pen = QPen(color)
        pen.setWidth(2)
        pen.setStyle(Qt.PenStyle.DashLine)
        painter.setPen(pen)
        if self._active:
            painter.setBrush(QColor(0, 120, 212, 20))
        rect = self.rect().adjusted(6, 6, -6, -6)
        painter.drawRoundedRect(rect, 12, 12)
