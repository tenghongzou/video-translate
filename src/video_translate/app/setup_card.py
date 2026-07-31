"""首次設定卡片（拆自 main_window）。"""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from video_translate.app import theme, tokens, widgets


class SetupCard(QFrame):
    """首次設定卡片：內置翻譯模型（GGUF）的下載進度與失敗重試。

    資料來源重用 GgufDownloadWorker 的 progress/done signal——由 MainWindow
    把 (百分比, 進度文字) 餵給 show_progress()，失敗時呼叫 show_failure()。
    百分比未知（-1，準備中等）切 indeterminate
    （同一條 SlimProgressBar，setRange(0, 0) 即滑動動畫）。
    """

    retryRequested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("setupCard")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(6)

        title = QLabel("首次設定：下載 AI 模型", self)
        tokens.apply_type(title, tokens.HEADLINE)
        title.setStyleSheet("border: none; background: transparent;")
        layout.addWidget(title)

        desc = QLabel("下載期間可以先把影片拖進來排隊；中途關閉，下次會從斷點續傳", self)
        desc.setWordWrap(True)
        tokens.apply_type(desc, tokens.FOOTNOTE)
        desc.setStyleSheet("border: none; background: transparent;")
        layout.addWidget(desc)

        self._progress = widgets.SlimProgressBar(self)
        self._progress.setRange(0, 100)
        self._progress.setAccessibleName("模型下載進度")
        layout.addWidget(self._progress)

        bottom = QHBoxLayout()
        self._status_label = QLabel("準備下載…", self)
        self._status_label.setWordWrap(True)
        # 下載進度的 MB／百分比會逐格推進，套等寬數字
        tokens.apply_type(self._status_label, tokens.FOOTNOTE, tabular=True)
        self._status_label.setStyleSheet("border: none; background: transparent;")
        bottom.addWidget(self._status_label, 1)
        self._retry_button = QPushButton("重試", self)
        self._retry_button.setAccessibleName("重試下載模型")
        self._retry_button.clicked.connect(lambda: self.retryRequested.emit())
        self._retry_button.hide()
        bottom.addWidget(self._retry_button, 0)
        layout.addLayout(bottom)

        theme.ensure_keyboard_focus(self._retry_button)
        self._apply_style()
        tokens.subscribe_color_scheme(self._apply_style)

    def _apply_style(self, *_args) -> None:  # noqa: ANN002
        self.setStyleSheet(theme.surface_card_qss("setupCard"))

    def show_progress(self, text: str, percent: int = -1) -> None:
        """顯示一次下載進度；percent < 0（未知）時切 indeterminate。"""
        self._retry_button.hide()
        self._progress.set_error(False)
        self._status_label.setText(text)
        if percent >= 0:
            self._progress.setRange(0, 100)
            self._progress.setValue(min(percent, 100))
        else:
            self._progress.setRange(0, 0)

    def show_failure(self, message: str) -> None:
        """下載失敗：停掉動畫、進度條轉錯誤色、顯示錯誤與「重試」按鈕。"""
        self._progress.setRange(0, 100)
        self._progress.set_error(True)
        self._status_label.setText(message)
        self._retry_button.show()
