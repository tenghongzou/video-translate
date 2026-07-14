"""中央舞台場景：處理中（環形進度）與完成（收尾動作）。

主視窗的中央舞台是狀態機：空佇列＝DropZone、有活動工作＝ActiveStage、
全部結束＝DoneStage。場景不碰 model——資料一律由 MainWindow 的
_update_scene() 餵入，場景只負責呈現與轉發使用者動作。
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from video_translate.app import icons, theme, tokens, widgets


def _centered(widget: QWidget) -> QHBoxLayout:
    row = QHBoxLayout()
    row.addStretch(1)
    row.addWidget(widget)
    row.addStretch(1)
    return row


class ActiveStage(QWidget):
    """處理中場景：大環形進度 + 目前檔名 + 階段敘述 + 佇列摘要 + 取消。"""

    cancelRequested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, tokens.SPACING_MD, 0, tokens.SPACING_SM)
        layout.setSpacing(tokens.SPACING_SM)

        self._ring = widgets.RingProgress(96, self)
        layout.addLayout(_centered(self._ring))

        self._name_label = QLabel(self)
        self._name_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        name_font = QFont(self._name_label.font())
        name_font.setPointSize(15)
        name_font.setWeight(QFont.Weight.DemiBold)
        self._name_label.setFont(name_font)
        layout.addWidget(self._name_label)

        self._stage_label = QLabel(self)
        self._stage_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._stage_label.setWordWrap(True)
        layout.addWidget(self._stage_label)

        self._summary_label = QLabel(self)
        self._summary_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self._summary_label)

        self._cancel_button = QPushButton("取消目前工作", self)
        self._cancel_button.setAccessibleName("取消目前工作")
        self._cancel_button.clicked.connect(lambda: self.cancelRequested.emit())
        theme.ensure_keyboard_focus(self._cancel_button)
        layout.addLayout(_centered(self._cancel_button))

        self._apply_palette()
        tokens.subscribe_color_scheme(self._apply_palette)

    def _apply_palette(self, *_args) -> None:  # noqa: ANN002
        secondary = theme.secondary_text_color()
        self._stage_label.setStyleSheet(f"color: {secondary};")
        self._summary_label.setStyleSheet(f"color: {secondary};")
        self._ring.update()

    def update_progress(
        self,
        name: str,
        percent: int,
        stage_text: str,
        current: int,
        total: int,
        waiting: int,
    ) -> None:
        self._ring.set_percent(percent)
        self._ring.setAccessibleName(f"{name} 進度 {percent}%")
        self._name_label.setText(name)
        self._stage_label.setText(stage_text)
        summary = f"第 {current}/{total} 支"
        if waiting > 0:
            summary += f"，另有 {waiting} 支排隊中"
        self._summary_label.setText(summary)
        self.setAccessibleName(f"處理中：{name}，{percent}%")


class DoneStage(QWidget):
    """完成場景：結果摘要 + 下一步動作（清除／重試失敗）＋字幕使用提示。"""

    clearRequested = Signal()
    retryFailedRequested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, tokens.SPACING_MD, 0, tokens.SPACING_SM)
        layout.setSpacing(tokens.SPACING_SM)

        self._icon = QLabel(self)
        self._icon.setFixedSize(36, 36)
        layout.addLayout(_centered(self._icon))

        self._title_label = QLabel("全部完成", self)
        self._title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title_font = QFont(self._title_label.font())
        title_font.setPointSize(16)
        title_font.setWeight(QFont.Weight.DemiBold)
        self._title_label.setFont(title_font)
        layout.addWidget(self._title_label)

        self._summary_label = QLabel(self)
        self._summary_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self._summary_label)

        self._hint_label = QLabel("字幕檔已放在影片旁邊——播放器會自動載入同名 .srt", self)
        self._hint_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._hint_label.setWordWrap(True)
        layout.addWidget(self._hint_label)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self._retry_button = QPushButton("重試全部失敗", self)
        self._retry_button.setAccessibleName("重試全部失敗的工作")
        self._retry_button.clicked.connect(lambda: self.retryFailedRequested.emit())
        self._retry_button.hide()
        buttons.addWidget(self._retry_button)
        self._clear_button = QPushButton("清除已完成", self)
        self._clear_button.clicked.connect(lambda: self.clearRequested.emit())
        buttons.addWidget(self._clear_button)
        buttons.addStretch(1)
        layout.addLayout(buttons)

        theme.ensure_keyboard_focus(self._retry_button, self._clear_button)
        self._failed = 0
        self._apply_palette()
        tokens.subscribe_color_scheme(self._apply_palette)

    def _apply_palette(self, *_args) -> None:  # noqa: ANN002
        secondary = theme.secondary_text_color()
        self._summary_label.setStyleSheet(f"color: {secondary};")
        self._hint_label.setStyleSheet(f"color: {secondary};")
        icon_name = "warning" if self._failed else "check"
        icon_color = theme.status_color("error" if self._failed else "done")
        self._icon.setPixmap(icons.pixmap(icon_name, icon_color, 36))

    def update_summary(self, done: int, failed: int, cancelled: int) -> None:
        self._failed = failed
        parts: list[str] = []
        if done:
            parts.append(f"{done} 支字幕已輸出")
        if failed:
            parts.append(f"{failed} 支失敗")
        if cancelled:
            parts.append(f"{cancelled} 支已取消")
        self._title_label.setText("完成（部分失敗）" if failed else "全部完成")
        self._summary_label.setText("，".join(parts))
        self._retry_button.setVisible(failed > 0)
        self._hint_label.setVisible(done > 0)
        self.setAccessibleName(f"{self._title_label.text()}：{self._summary_label.text()}")
        self._apply_palette()
