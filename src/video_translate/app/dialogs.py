"""獨立對話框：字幕預覽、本批選項（拆自 main_window）。"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from video_translate.app import theme, tokens
from video_translate.app.constants import LANG_OPTIONS
from video_translate.core.types import Job


class SubtitlePreviewDialog(QDialog):
    """字幕前 N 句預覽：時間＋文字逐句列出，確認翻譯品質不必開播放器。"""

    def __init__(
        self, title: str, cues: list[tuple[str, str]], parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"字幕預覽 — {title}")
        self.setMinimumSize(460, 360)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(10)

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        container = QWidget(scroll)
        rows = QVBoxLayout(container)
        rows.setContentsMargins(0, 0, 0, 0)
        rows.setSpacing(8)
        secondary = theme.secondary_text_color()
        for start, text in cues:
            time_label = QLabel(start, container)
            # 時間碼逐句對齊靠等寬數字（各句位數相同，欄位才切齊）
            tokens.apply_type(time_label, tokens.CAPTION, tabular=True)
            time_label.setStyleSheet(f"color: {secondary};")
            rows.addWidget(time_label)
            text_label = QLabel(text, container)
            text_label.setWordWrap(True)
            tokens.apply_type(text_label, tokens.BODY)
            text_label.setTextInteractionFlags(
                Qt.TextInteractionFlag.TextSelectableByMouse
            )
            rows.addWidget(text_label)
        rows.addStretch(1)
        scroll.setWidget(container)
        root.addWidget(scroll, 1)

        note = QLabel(f"僅顯示前 {len(cues)} 句——完整字幕請用「在資料夾顯示」開啟檔案", self)
        note.setWordWrap(True)
        tokens.apply_type(note, tokens.FOOTNOTE)
        note.setStyleSheet(f"color: {secondary};")
        root.addWidget(note)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        close_button = QPushButton("關閉", self)
        close_button.setDefault(True)
        close_button.clicked.connect(self.accept)
        theme.ensure_keyboard_focus(close_button)
        buttons.addWidget(close_button)
        root.addLayout(buttons)


class BatchOptionsDialog(QDialog):
    """更改「這一批」仍在排隊影片的選項（已開始處理的不受影響）。

    把決策放在決策生效的時刻——選錯語言只能整批重跑數小時，
    這裡是拖入後的後悔藥。
    """

    def __init__(self, job: Job, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("本批選項")

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(10)

        form = QFormLayout()
        # macOS 原生樣式的欄位預設縮到最小，明確宣告吃滿寬度
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self._lang_combo = QComboBox(self)
        for _, label in LANG_OPTIONS:
            self._lang_combo.addItem(label)
        lang_idx = next(
            (i for i, (v, _) in enumerate(LANG_OPTIONS) if v == job.source_lang), 0
        )
        self._lang_combo.setCurrentIndex(lang_idx)
        self._lang_combo.setAccessibleName("本批影片的來源語言")
        form.addRow("來源語言：", self._lang_combo)
        self._bilingual_check = QCheckBox("雙語字幕", self)
        self._bilingual_check.setChecked(job.bilingual)
        form.addRow("", self._bilingual_check)
        self._burn_check = QCheckBox("燒錄影片", self)
        self._burn_check.setChecked(job.burn_in)
        form.addRow("", self._burn_check)
        root.addLayout(form)

        note = QLabel("只影響這批仍在等待中的影片；已開始處理的不受影響。", self)
        note.setWordWrap(True)
        tokens.apply_type(note, tokens.FOOTNOTE)
        note.setStyleSheet(f"color: {theme.secondary_text_color()};")
        root.addWidget(note)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel_button = QPushButton("取消", self)
        cancel_button.clicked.connect(self.reject)
        buttons.addWidget(cancel_button)
        apply_button = QPushButton("套用", self)
        apply_button.setObjectName("primaryButton")
        apply_button.setDefault(True)
        apply_button.clicked.connect(self.accept)
        buttons.addWidget(apply_button)
        root.addLayout(buttons)

        theme.ensure_keyboard_focus(
            self._lang_combo, self._bilingual_check, self._burn_check,
            cancel_button, apply_button,
        )

    def values(self) -> tuple[str, bool, bool]:
        return (
            LANG_OPTIONS[self._lang_combo.currentIndex()][0],
            self._bilingual_check.isChecked(),
            self._burn_check.isChecked(),
        )
