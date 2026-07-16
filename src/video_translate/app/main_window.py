"""主視窗：DropZone + 工作佇列 + 工具列 + 引擎健康狀態列。

worker 事件一律以穩定 job_id 對應（見 job_model / worker 模組說明），
列 widget 只知道自己目前的 row，點按鈕時即時查出該列的 job_id。
"""

from __future__ import annotations

import re
import time
from pathlib import Path

import dataclasses

from PySide6.QtCore import QModelIndex, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QAction, QDesktopServices, QGuiApplication, QKeySequence
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QSystemTrayIcon,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

# VoiceOver 播報事件：部分 PySide6 版本沒有，缺少時靜默略過
try:
    from PySide6.QtGui import QAccessible, QAccessibleAnnouncementEvent
except ImportError:  # pragma: no cover - 版本差異防護
    QAccessible = None  # type: ignore[assignment]
    QAccessibleAnnouncementEvent = None  # type: ignore[assignment]

import shutil

from video_translate.app import icons, queue_store, scenes, settings_dialog, theme, tokens, widgets
from video_translate.core import asr, model_store, subtitle
from video_translate.app.drop_zone import DropZone, _extract_video_paths
from video_translate.app.job_model import STATUS_LABELS, JobQueueModel
from video_translate.app.settings_dialog import ENGINE_OPTIONS, SettingsDialog
from video_translate.app.worker import (
    GgufDownloadWorker,
    HealthCheckWorker,
    ModelPullWorker,
    PipelineWorker,
    WhisperDownloadWorker,
)
from video_translate.core.types import Job

WINDOW_TITLE = "影片自動字幕翻譯"
_SIDEBAR_WIDTH = 260  # 佇列側欄寬度（px）

# (內部值, 顯示文字)
LANG_OPTIONS: list[tuple[str, str]] = [
    ("auto", "自動偵測"),
    ("ja", "日文"),
    ("en", "英文"),
    ("zh", "中文（不翻譯，僅轉繁中）"),
]


def _disconnect_all(*signals) -> None:  # noqa: ANN002
    """斷開 signal 的所有連線；沒有任何連線時 Qt 會丟例外，一律容忍。"""
    for sig in signals:
        try:
            sig.disconnect()
        except (RuntimeError, TypeError):
            pass


class JobRowWidget(QFrame):
    """佇列中一列：檔名、狀態、進度條、階段文字、依狀態顯示的操作按鈕。"""

    removeClicked = Signal(int)  # job_id（queued → 移除）
    cancelClicked = Signal(int)  # job_id（running → 取消）
    retryClicked = Signal(int)  # job_id（error/cancelled → 重試）

    def __init__(self, model: JobQueueModel, row: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._model = model
        self._row = row
        self._full_name = ""  # 完整檔名（顯示時可能被中段截斷）
        self._qss_status: str | None = None  # 目前卡片 QSS 對應的狀態，避免重複 setStyleSheet
        self.setObjectName("jobRow")
        # 卡片容器可收焦點：按鈕全隱藏時焦點有落點，VoiceOver 也能以卡片為單位落點
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(4)

        top = QHBoxLayout()
        self._name_label = QLabel(self)
        self._name_label.setStyleSheet("font-weight: bold;")
        top.addWidget(self._name_label, 1)
        self._status_label = QLabel(self)
        top.addWidget(self._status_label, 0)

        # 移除/取消/重試改 icon 按鈕（28×28 命中區、tooltip＋accessibleName 帶檔名，
        # 見 refresh()）；「在資料夾顯示」是完成後的主要動作，保留文字
        self._remove_button = self._make_icon_button("移除")
        self._remove_button.clicked.connect(lambda: self.removeClicked.emit(self._job_id()))
        top.addWidget(self._remove_button, 0)

        self._cancel_button = self._make_icon_button("取消")
        self._cancel_button.clicked.connect(lambda: self.cancelClicked.emit(self._job_id()))
        top.addWidget(self._cancel_button, 0)

        self._retry_button = self._make_icon_button("重試")
        self._retry_button.clicked.connect(lambda: self.retryClicked.emit(self._job_id()))
        top.addWidget(self._retry_button, 0)

        self._play_button = self._make_icon_button("播放影片（播放器會自動載入字幕）")
        self._play_button.clicked.connect(self._play_video)
        top.addWidget(self._play_button, 0)

        self._preview_button = self._make_icon_button("預覽字幕（前 10 句）")
        self._preview_button.clicked.connect(self._preview_subtitle)
        top.addWidget(self._preview_button, 0)

        self._reveal_button = QPushButton("在資料夾顯示", self)
        self._reveal_button.clicked.connect(self._reveal_in_folder)
        top.addWidget(self._reveal_button, 0)
        layout.addLayout(top)

        theme.ensure_keyboard_focus(
            self._remove_button,
            self._cancel_button,
            self._retry_button,
            self._play_button,
            self._preview_button,
            self._reveal_button,
        )

        self._progress_bar = widgets.SlimProgressBar(self)
        self._progress_bar.setRange(0, 100)
        layout.addWidget(self._progress_bar)

        self._stage_label = QLabel(self)
        self._stage_label.setWordWrap(True)  # 錯誤訊息可能很長，允許換行
        layout.addWidget(self._stage_label)

        self.refresh()

    def _make_icon_button(self, tooltip: str) -> QToolButton:
        button = QToolButton(self)
        button.setToolTip(tooltip)
        button.setFixedSize(28, 28)
        button.setIconSize(QSize(16, 16))
        return button

    def set_row(self, row: int) -> None:
        """列移除後由 panel 重新編號。"""
        self._row = row

    def refresh_theme(self) -> None:
        """深淺色切換：卡片 QSS 與 icon 顏色都要重套（狀態沒變也要）。"""
        self._qss_status = None
        self.refresh()

    def _job_id(self) -> int:
        return self._model.item(self._row).job_id

    def refresh(self) -> None:
        item = self._model.item(self._row)
        name = item.job.video_path.name
        self._full_name = name
        self._name_label.setToolTip(name)  # 顯示可能被截斷，tooltip 永遠是完整檔名
        self._update_name_elide()

        # 卡片 QSS 依狀態（error/done 自帶左側色條與微染背景）；狀態沒變就不重套
        if item.status != self._qss_status:
            self.setStyleSheet(theme.job_row_qss(item.status))
            self._qss_status = item.status

        status_text = STATUS_LABELS.get(item.status, item.status)
        if item.status == "running":
            # 進度百分比併入狀態標籤（macOS 進度條不渲染內嵌文字）
            status_text = f"{status_text} {item.percent}%"
        self._status_label.setText(status_text)
        self._status_label.setStyleSheet(
            f"color: {theme.status_color(item.status)}; font-weight: bold;"
        )

        self._progress_bar.setValue(item.percent)
        # 非 running 不掛 0%/100% 空條（等待、錯誤、完成卡片都不需要）
        self._progress_bar.setVisible(item.status == "running")

        text = item.stage_text
        # total<=0 時 stage_text 已含 detail（見 format_stage_progress），別重複
        if item.detail and item.status == "running" and item.total > 0:
            text = f"{text}　{item.detail}"
        self._stage_label.setText(text)
        self._stage_label.setStyleSheet(f"color: {theme.detail_text_color(item.status)};")

        # VoiceOver 命名（隨狀態同步更新）；description 帶階段/錯誤內容，
        # 以卡片為落點時不必下探子元件就聽得到關鍵資訊
        self.setAccessibleName(f"{name}，{status_text}")
        self.setAccessibleDescription(text)
        self._progress_bar.setAccessibleName(f"{name} 進度")
        self._remove_button.setAccessibleName(f"移除 {name}")
        self._cancel_button.setAccessibleName(f"取消 {name}")
        self._retry_button.setAccessibleName(f"重試 {name}")
        self._play_button.setAccessibleName(f"播放 {name}")
        self._preview_button.setAccessibleName(f"預覽 {name} 的字幕")
        self._reveal_button.setAccessibleName(f"在資料夾顯示 {name}")

        # icon 顏色跟隨主題次要文字色（refresh_theme 時會重進這裡重染）
        secondary = theme.secondary_text_color()
        self._remove_button.setIcon(icons.icon("trash", secondary, 16))
        self._cancel_button.setIcon(icons.icon("x", secondary, 16))
        self._retry_button.setIcon(icons.icon("retry", secondary, 16))
        self._play_button.setIcon(icons.icon("play", secondary, 16))
        self._preview_button.setIcon(icons.icon("doc", secondary, 16))

        # 依狀態切換操作按鈕（含焦點保護）；取消常是「不要這個了」，也給移除
        visibility = [
            (self._remove_button, item.status in ("queued", "cancelled")),
            (self._cancel_button, item.status == "running"),
            (self._retry_button, item.status in ("error", "cancelled")),
            (self._play_button, item.status == "done"),
            (self._preview_button, item.status == "done" and item.output_path is not None),
            (self._reveal_button, item.status == "done" and item.output_path is not None),
        ]
        # 先顯示會出現的按鈕，焦點才有地方可去
        for button, visible in visibility:
            if visible:
                button.setVisible(True)
        # 即將隱藏的按鈕若持有焦點，轉給同列第一顆可見按鈕；都沒有則轉給卡片容器
        if any(not visible and button.hasFocus() for button, visible in visibility):
            target = next((button for button, visible in visibility if visible), None)
            (target if target is not None else self).setFocus()
        for button, visible in visibility:
            if not visible:
                button.setVisible(False)

    def _update_name_elide(self) -> None:
        """名稱標籤超長時中段截斷（…）；resizeEvent 時重算。"""
        metrics = self._name_label.fontMetrics()
        width = max(self._name_label.width(), 0)
        self._name_label.setText(
            metrics.elidedText(self._full_name, Qt.TextElideMode.ElideMiddle, width)
        )

    def resizeEvent(self, event) -> None:  # noqa: ANN001
        super().resizeEvent(event)
        self._update_name_elide()

    def _reveal_in_folder(self) -> None:
        item = self._model.item(self._row)
        if item.output_path is not None:
            # 開啟輸出檔所在資料夾（跨平台）
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(item.output_path.parent)))

    def _play_video(self) -> None:
        """用系統預設播放器開影片——字幕檔在旁邊，播放器會自動載入。"""
        item = self._model.item(self._row)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(item.job.video_path)))

    def _preview_subtitle(self) -> None:
        """字幕前 10 句預覽——品質信任的最小可行版本。"""
        item = self._model.item(self._row)
        if item.output_path is None:
            return
        try:
            cues = subtitle.preview_cues(item.output_path, limit=10)
        except Exception as exc:  # noqa: BLE001 - 檔案/解析例外型別繁雜（含 srt 套件）
            QMessageBox.warning(
                self.window(), "無法預覽", f"讀取 {item.output_path.name} 失敗：{exc}"
            )
            return
        dialog = SubtitlePreviewDialog(item.output_path.name, cues, self.window())
        dialog.exec()


class JobListPanel(QScrollArea):
    """以 row widget 疊 QVBoxLayout 呈現 JobQueueModel（widget 順序與 model 同步）。"""

    removeRequested = Signal(int)  # job_id
    cancelRequested = Signal(int)  # job_id
    retryRequested = Signal(int)  # job_id

    def __init__(self, model: JobQueueModel, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._model = model
        self._rows: list[JobRowWidget] = []

        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        # 捲動容器本身不收 Tab 焦點（空殼落點對鍵盤/VoiceOver 無意義，列自己可聚焦）
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        # 背景透明：讓 tokens 的視窗底色透上來，而不是 palette(window)
        self.viewport().setAutoFillBackground(False)
        container = QWidget(self)
        container.setAutoFillBackground(False)
        self._layout = QVBoxLayout(container)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(6)
        self._layout.addStretch(1)
        self.setWidget(container)

        model.rowsInserted.connect(self._on_rows_inserted)
        model.rowsAboutToBeRemoved.connect(self._on_rows_about_to_be_removed)
        model.dataChanged.connect(self._on_data_changed)
        tokens.subscribe_color_scheme(self.refresh_theme)

    def refresh_theme(self, *_args) -> None:  # noqa: ANN002
        for row in self._rows:
            row.refresh_theme()

    def _on_rows_inserted(self, parent: QModelIndex, first: int, last: int) -> None:
        for row in range(first, last + 1):
            widget = JobRowWidget(self._model, row, self)
            widget.removeClicked.connect(self.removeRequested)
            widget.cancelClicked.connect(self.cancelRequested)
            widget.retryClicked.connect(self.retryRequested)
            # 插在 stretch 之前，位置與 model row 對齊
            self._layout.insertWidget(row, widget)
            self._rows.insert(row, widget)
        self._renumber()

    def _on_rows_about_to_be_removed(self, parent: QModelIndex, first: int, last: int) -> None:
        for row in range(last, first - 1, -1):
            widget = self._rows.pop(row)
            self._layout.removeWidget(widget)
            widget.deleteLater()
        self._renumber()

    def _renumber(self) -> None:
        """列增刪後重建 widget → row 對應。"""
        for row, widget in enumerate(self._rows):
            widget.set_row(row)

    def _on_data_changed(self, top_left: QModelIndex, bottom_right: QModelIndex, roles=None) -> None:  # noqa: ANN001
        for row in range(top_left.row(), bottom_right.row() + 1):
            if 0 <= row < len(self._rows):
                self._rows[row].refresh()


class SetupCard(QFrame):
    """首次設定卡片：內置翻譯模型（GGUF）的下載進度與失敗重試。

    資料來源重用 GgufDownloadWorker 的 progress/done signal——由 MainWindow
    把進度文字餵給 show_progress()，失敗時呼叫 show_failure()。
    進度文字抓得到「NN%」就顯示一般進度，抓不到（準備中等）切 indeterminate
    （同一條 SlimProgressBar，setRange(0, 0) 即滑動動畫）。
    """

    retryRequested = Signal()

    _PERCENT_RE = re.compile(r"(\d+)%")

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("setupCard")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(6)

        title = QLabel("首次設定：下載 AI 模型", self)
        title.setStyleSheet("font-weight: bold; border: none; background: transparent;")
        layout.addWidget(title)

        desc = QLabel("下載期間可以先把影片拖進來排隊；中途關閉，下次會從斷點續傳", self)
        desc.setWordWrap(True)
        desc.setStyleSheet("border: none; background: transparent;")
        layout.addWidget(desc)

        self._progress = widgets.SlimProgressBar(self)
        self._progress.setRange(0, 100)
        self._progress.setAccessibleName("模型下載進度")
        layout.addWidget(self._progress)

        bottom = QHBoxLayout()
        self._status_label = QLabel("準備下載…", self)
        self._status_label.setWordWrap(True)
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

    def show_progress(self, text: str) -> None:
        """顯示一次下載進度；文字抓不到百分比時切 indeterminate。"""
        self._retry_button.hide()
        self._progress.set_error(False)
        self._status_label.setText(text)
        match = self._PERCENT_RE.search(text)
        if match:
            self._progress.setRange(0, 100)
            self._progress.setValue(min(int(match.group(1)), 100))
        else:
            self._progress.setRange(0, 0)

    def show_failure(self, message: str) -> None:
        """下載失敗：停掉動畫、進度條轉錯誤色、顯示錯誤與「重試」按鈕。"""
        self._progress.setRange(0, 100)
        self._progress.set_error(True)
        self._status_label.setText(message)
        self._retry_button.show()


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
            time_label.setStyleSheet(f"color: {secondary};")
            rows.addWidget(time_label)
            text_label = QLabel(text, container)
            text_label.setWordWrap(True)
            text_label.setTextInteractionFlags(
                Qt.TextInteractionFlag.TextSelectableByMouse
            )
            rows.addWidget(text_label)
        rows.addStretch(1)
        scroll.setWidget(container)
        root.addWidget(scroll, 1)

        note = QLabel(f"僅顯示前 {len(cues)} 句——完整字幕請用「在資料夾顯示」開啟檔案", self)
        note.setWordWrap(True)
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

        from PySide6.QtWidgets import QFormLayout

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


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(WINDOW_TITLE)
        self.resize(880, 640)  # 佇列側欄（260px）滑出後主舞台仍有餘裕
        self.setMinimumSize(720, 480)

        self._settings_store = settings_dialog.open_settings()
        self._engine_settings = settings_dialog.load_engine_settings()
        self._health_workers: list[HealthCheckWorker] = []
        self._health_token = 0
        self._pull_worker: ModelPullWorker | None = None
        self._pull_attempted: set[tuple[str, str]] = set()  # (base_url, model) 每會話只自動 pull 一次
        self._gguf_worker: GgufDownloadWorker | None = None
        self._gguf_attempted: set[tuple[str, str]] = set()  # (repo, filename) 每會話只自動下載一次
        self._whisper_worker: WhisperDownloadWorker | None = None
        self._whisper_attempted: set[str] = set()  # 每會話只自動下載一次
        self._closing = False  # 關窗收尾中：擋掉重入的 closeEvent
        self._health_infobar: widgets.InlineBanner | None = None  # 引擎未就緒的常駐橫幅
        self._batch_bar: widgets.InlineBanner | None = None  # 本批選項確認條
        self._last_batch_ids: list[int] = []  # 最近一次拖入的 job_id（本批選項對象）
        self._last_health_ok: bool | None = None  # 上次健康結果；同一狀態不重複彈 InfoBar
        self._last_health_message = ""  # 最近一次健康訊息（稍後再說時餵給 banner）
        # 首次設定同意狀態：模型下載必須經使用者明確同意才開始
        self._setup_consent = False
        self._setup_declined = False
        self._setup_two_steps = False  # GGUF 與 whisper 都缺 → 進度文案帶「步驟 k/2」
        self._title_state: tuple[int, int, int] | None = None  # 標題節流：(第幾件, 總數, 百分比)

        # ---- 資料模型與 worker ----
        self._model = JobQueueModel(self)
        self._worker = PipelineWorker(self)
        self._worker.jobStarted.connect(self._on_job_started)
        self._worker.progress.connect(self._on_job_progress)
        self._worker.jobFinished.connect(self._on_job_finished)
        self._worker.jobFailed.connect(self._on_job_failed)
        self._worker.jobCancelled.connect(self._on_job_cancelled)
        self._worker.start()

        # ---- 版面：Header 在上、下方＝主欄（場景狀態機）＋右側佇列側欄 ----
        # 側欄顯示偏好："auto"（≥2 支自動出現）| "shown" | "hidden"（Ctrl+L 切換）
        self._sidebar_pref = str(self._settings_store.value("sidebar", "auto"))

        central = QWidget(self)
        root = QVBoxLayout(central)
        self._root_layout = root
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(10)

        # Header：任務選項＋引擎狀態＋設定（警示 banner 動態插在最上方）
        root.addLayout(self._build_header(central))
        separator = QFrame(central)
        separator.setFrameShape(QFrame.Shape.HLine)
        separator.setFixedHeight(1)
        separator.setStyleSheet("background: palette(midlight); border: none;")
        root.addWidget(separator, 0)

        body = QHBoxLayout()
        body.setSpacing(12)
        main_col = QVBoxLayout()
        main_col.setSpacing(10)

        # 首次設定卡片：只在模型下載進行/失敗時顯示
        self._setup_card = SetupCard(central)
        self._setup_card.retryRequested.connect(self._retry_setup_download)
        self._setup_card.hide()
        main_col.addWidget(self._setup_card, 0)

        # 中央舞台：首次見面＝歡迎頁；空佇列＝拖放區撐滿；
        # 有活動工作＝環形進度；全部結束＝收尾
        self._welcome_stage = scenes.WelcomeStage(central)
        self._welcome_stage.startRequested.connect(self._on_setup_start)
        self._welcome_stage.laterRequested.connect(self._on_setup_later)
        self._welcome_stage.hide()
        main_col.addWidget(self._welcome_stage, 1)

        self._drop_zone = DropZone(central)
        self._drop_zone.filesDropped.connect(self._on_files_dropped)
        main_col.addWidget(self._drop_zone, 1)

        self._stage = QStackedWidget(central)
        self._active_stage = scenes.ActiveStage(central)
        self._active_stage.cancelRequested.connect(self._on_cancel_current)
        self._stage.addWidget(self._active_stage)
        self._done_stage = scenes.DoneStage(central)
        self._done_stage.clearRequested.connect(self._model.clear_finished)
        self._done_stage.retryFailedRequested.connect(self._retry_all_failed)
        self._stage.addWidget(self._done_stage)
        self._stage.hide()
        main_col.addWidget(self._stage, 1)
        body.addLayout(main_col, 1)

        # 佇列側欄：標頭（計數＋清除已完成）＋逐檔清單。
        # 單焦點哲學不變：1 支影片時不出現，批次時才滑出當工作台
        self._sidebar = QFrame(central)
        self._sidebar.setObjectName("queueSidebar")
        self._sidebar.setFixedWidth(_SIDEBAR_WIDTH)
        self._sidebar.setStyleSheet(
            "#queueSidebar { border: none; border-left: 1px solid palette(midlight); }"
        )
        side = QVBoxLayout(self._sidebar)
        side.setContentsMargins(12, 0, 0, 0)
        side.setSpacing(8)

        self._queue_header = QWidget(self._sidebar)
        queue_bar = QHBoxLayout(self._queue_header)
        queue_bar.setContentsMargins(0, 0, 0, 0)
        queue_bar.setSpacing(8)
        self._queue_count_label = QLabel("", self._queue_header)
        queue_bar.addWidget(self._queue_count_label, 1)
        self._cancel_all_button = QPushButton("全部取消", self._queue_header)
        self._cancel_all_button.setAccessibleName("取消全部工作")
        self._cancel_all_button.clicked.connect(self._cancel_all)
        self._cancel_all_button.hide()
        queue_bar.addWidget(self._cancel_all_button, 0)
        self._clear_button = QPushButton("清除已完成", self._queue_header)
        self._clear_button.clicked.connect(self._model.clear_finished)
        self._clear_button.hide()
        theme.ensure_keyboard_focus(self._cancel_all_button, self._clear_button)
        queue_bar.addWidget(self._clear_button, 0)
        side.addWidget(self._queue_header, 0)

        self._job_list = JobListPanel(self._model, self._sidebar)
        self._job_list.removeRequested.connect(self._on_remove_requested)
        self._job_list.cancelRequested.connect(self._on_cancel_requested)
        self._job_list.retryRequested.connect(self._on_retry_requested)
        side.addWidget(self._job_list, 1)

        self._sidebar.hide()
        body.addWidget(self._sidebar, 0)
        root.addLayout(body, 1)

        self.setCentralWidget(central)
        # 佇列非空時 DropZone 不在畫面上，改由整個視窗接受拖入加檔
        self.setAcceptDrops(True)

        # ---- 選單列與快捷鍵 ----
        self._build_menus()

        # ---- 系統通知（tray 只用來發通知，不掛常駐選單）----
        self._tray = QSystemTrayIcon(self)
        self._tray.setIcon(icons.icon("film", "#8E8E93"))
        if QSystemTrayIcon.isSystemTrayAvailable():
            self._tray.show()

        # 深淺色切換：工具列 icon 重染（卡片/佇列列/拖放區各自訂閱）
        tokens.subscribe_color_scheme(self._on_color_scheme_changed)

        # 佇列變動 → 場景／清除鈕／視窗標題同步更新
        self._model.rowsInserted.connect(self._on_model_rows_changed)
        self._model.rowsRemoved.connect(self._on_model_rows_changed)
        self._model.dataChanged.connect(self._on_model_data_changed)

        self._load_settings()
        # 首次見面（模型缺失且未同意下載）由 _update_scene 切到歡迎頁；
        # 下載必須等使用者按「下載並開始使用」明確同意才開始
        self._update_scene()
        self._update_clear_button()
        self._start_health_check()
        # 上次關窗時暫停的工作：自動續跑（關窗＝暫停，不是毀滅）
        self._restore_pending_jobs()

    # ---- 選單列 ----

    def _build_menus(self) -> None:
        """檔案選單：「開啟影片…」（⌘O）與「設定…」（⌘,）。

        macOS 上選單列是全域的；「設定…」標記 PreferencesRole，
        會自動落到應用程式選單的標準位置。
        """
        file_menu = self.menuBar().addMenu("檔案")

        self._open_action = QAction("開啟影片…", self)
        self._open_action.setShortcut(QKeySequence.StandardKey.Open)
        # 走 lambda 晚綁定：測試可 monkeypatch drop zone 的開檔方法
        self._open_action.triggered.connect(lambda: self._drop_zone._open_file_dialog())
        file_menu.addAction(self._open_action)

        self._settings_action = QAction("設定…", self)
        self._settings_action.setShortcut(QKeySequence("Ctrl+,"))  # macOS 自動映射 ⌘,
        self._settings_action.setMenuRole(QAction.MenuRole.PreferencesRole)
        self._settings_action.triggered.connect(lambda: self._open_settings_dialog())
        file_menu.addAction(self._settings_action)

        view_menu = self.menuBar().addMenu("檢視")
        self._sidebar_action = QAction("佇列側欄", self)
        self._sidebar_action.setShortcut(QKeySequence("Ctrl+L"))  # macOS 自動映射 ⌘L
        self._sidebar_action.setCheckable(True)
        self._sidebar_action.triggered.connect(self._toggle_sidebar)
        view_menu.addAction(self._sidebar_action)

    # ---- Header（任務選項＋引擎狀態＋設定；引擎切換收在設定對話框）----

    def _build_header(self, parent: QWidget) -> QHBoxLayout:
        bar = QHBoxLayout()
        bar.setSpacing(8)

        self._lang_combo = QComboBox(parent)
        for _, label in LANG_OPTIONS:
            self._lang_combo.addItem(label)
        self._lang_combo.currentIndexChanged.connect(self._on_lang_changed)
        self._lang_combo.setToolTip("影片的來源語言")
        self._lang_combo.setAccessibleName("影片的來源語言")
        bar.addWidget(self._lang_combo)

        self._bilingual_check = QCheckBox("雙語字幕", parent)
        self._bilingual_check.setToolTip("字幕同時顯示繁中譯文與原文兩行")
        self._bilingual_check.stateChanged.connect(self._save_settings)
        bar.addWidget(self._bilingual_check)

        self._burn_check = QCheckBox("燒錄影片", parent)
        self._burn_check.setToolTip("額外輸出一支字幕內嵌的影片檔（較耗時，需要系統 ffmpeg）")
        self._burn_check.stateChanged.connect(self._save_settings)
        bar.addWidget(self._burn_check)

        bar.addStretch(1)

        # 引擎狀態：色點＋簡短文字（tooltip = 完整健康訊息；異常詳情走 banner）
        self._engine_dot = widgets.StatusDot(parent)
        self._set_engine_dot("checking", "檢查引擎狀態…")
        bar.addWidget(self._engine_dot)
        self._health_label = QLabel("", parent)
        self._health_label.setStyleSheet(f"color: {theme.secondary_text_color()};")
        bar.addWidget(self._health_label)

        self._settings_button = QToolButton(parent)
        self._settings_button.setFixedSize(28, 28)
        self._settings_button.setIconSize(QSize(18, 18))
        self._settings_button.setToolTip("設定（⌘,）")
        self._settings_button.setAccessibleName("設定")
        self._settings_button.clicked.connect(self._open_settings_dialog)
        self._apply_toolbar_icons()
        bar.addWidget(self._settings_button)

        # macOS 鍵盤導覽關閉時 Tab 會跳過按鈕/下拉，一律明確宣告可聚焦
        theme.ensure_keyboard_focus(
            self._lang_combo,
            self._bilingual_check,
            self._burn_check,
            self._settings_button,
        )
        return bar

    # ---- 引擎狀態點與主題重染 ----

    def _set_engine_dot(self, state: str, tooltip: str) -> None:
        """更新引擎狀態點：ok/checking/error，tooltip 放完整健康訊息。"""
        self._engine_dot.set_state(state)
        self._engine_dot.setToolTip(tooltip)
        self._engine_dot.setAccessibleName(f"引擎狀態：{tooltip}")

    def _apply_toolbar_icons(self) -> None:
        self._settings_button.setIcon(
            icons.icon("gear", theme.secondary_text_color(), 18)
        )

    def _on_color_scheme_changed(self, *_args) -> None:  # noqa: ANN002
        self._apply_toolbar_icons()
        self._engine_dot.update()
        secondary = theme.secondary_text_color()
        self._health_label.setStyleSheet(f"color: {secondary};")
        self._queue_count_label.setStyleSheet(f"color: {secondary};")

    # ---- 目前 UI 選項 ----

    def _current_engine(self) -> str:
        """引擎選擇存在 QSettings（由設定對話框寫入），不再佔主畫面。"""
        engine = str(self._settings_store.value("engine", "embedded"))
        return engine if engine in dict(ENGINE_OPTIONS) else "embedded"

    def _current_lang(self) -> str:
        return LANG_OPTIONS[self._lang_combo.currentIndex()][0]

    # ---- QSettings ----

    def _load_settings(self) -> None:
        lang = str(self._settings_store.value("source_lang", "auto"))
        bilingual = self._settings_store.value("bilingual", False, type=bool)
        burn_in = self._settings_store.value("burn_in", False, type=bool)

        lang_idx = next((i for i, (v, _) in enumerate(LANG_OPTIONS) if v == lang), 0)
        # 先擋 signal，避免載入時觸發重複儲存/健康檢查
        self._lang_combo.blockSignals(True)
        self._lang_combo.setCurrentIndex(lang_idx)
        self._lang_combo.blockSignals(False)
        self._bilingual_check.blockSignals(True)
        self._bilingual_check.setChecked(bool(bilingual))
        self._bilingual_check.blockSignals(False)
        self._burn_check.blockSignals(True)
        self._burn_check.setChecked(bool(burn_in))
        self._burn_check.blockSignals(False)

    def _save_settings(self, *_args) -> None:  # noqa: ANN002
        # engine 由設定對話框寫入，這裡只管 header 上的任務選項
        self._settings_store.setValue("source_lang", self._current_lang())
        self._settings_store.setValue("bilingual", self._bilingual_check.isChecked())
        self._settings_store.setValue("burn_in", self._burn_check.isChecked())

    # ---- 設定對話框 ----

    def _open_settings_dialog(self) -> None:
        dialog = SettingsDialog(self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            # 設定已寫入 QSettings/keyring，重載並重新健康檢查；
            # 引擎/whisper 模型變了的話歡迎頁的顯示條件也要重算
            self._engine_settings = settings_dialog.load_engine_settings()
            self._update_scene()
            self._start_health_check()

    # ---- 佇列變動 → UI 同步 ----

    def _on_model_rows_changed(self, *_args) -> None:  # noqa: ANN002
        self._update_scene()
        self._update_clear_button()
        self._update_window_title()

    def _on_model_data_changed(self, *_args) -> None:  # noqa: ANN002
        self._update_scene()
        self._update_clear_button()
        self._update_window_title()

    def _needs_first_run_setup(self) -> bool:
        """是否處於首次設定情境：內置引擎、非中文直通、任一模型缺失。"""
        if self._current_engine() != "embedded" or self._current_lang() == "zh":
            return False
        return not model_store.has_gguf(
            self._engine_settings.embedded_filename
        ) or not asr.is_whisper_cached(self._engine_settings.whisper_model)

    def _refresh_welcome_requirements(self) -> None:
        needed = 0
        if not model_store.has_gguf(self._engine_settings.embedded_filename):
            needed += model_store.GGUF_SIZE_ESTIMATE
        if not asr.is_whisper_cached(self._engine_settings.whisper_model):
            needed += model_store.WHISPER_SIZE_ESTIMATES.get(
                self._engine_settings.whisper_model, 3_100_000_000
            )
        free = shutil.disk_usage(Path.home()).free
        self._welcome_stage.set_requirements(needed, free)

    def _update_scene(self) -> None:
        """中央舞台場景切換：首次見面＝歡迎頁；空＝拖放區撐滿；
        有活動＝環形進度；全部結束＝收尾。"""
        items = [self._model.item(row) for row in range(self._model.rowCount())]
        if not items:
            self._stage.hide()
            self._update_sidebar(items)
            if (
                self._needs_first_run_setup()
                and not self._setup_consent
                and not self._setup_declined
            ):
                self._refresh_welcome_requirements()
                self._drop_zone.hide()
                self._welcome_stage.show()
            else:
                self._welcome_stage.hide()
                self._drop_zone.show()
            return

        self._welcome_stage.hide()
        self._drop_zone.hide()
        active = [it for it in items if it.status in ("running", "queued")]
        if active:
            running = next((it for it in items if it.status == "running"), None)
            current_item = running if running is not None else active[0]
            total = len(items)
            current = total - len(active) + 1
            waiting = sum(1 for it in items if it.status == "queued")
            stage_text = current_item.stage_text
            # total<=0 時 stage_text 已含 detail，別重複
            if (
                current_item.detail
                and current_item.status == "running"
                and current_item.total > 0
            ):
                stage_text = f"{stage_text}　{current_item.detail}"
            self._active_stage.update_progress(
                current_item.job.video_path.name,
                current_item.percent,
                stage_text,
                current,
                total,
                waiting,
            )
            self._stage.setCurrentWidget(self._active_stage)
        else:
            self._done_stage.update_summary(
                done=sum(1 for it in items if it.status == "done"),
                failed=sum(1 for it in items if it.status == "error"),
                cancelled=sum(1 for it in items if it.status == "cancelled"),
            )
            self._stage.setCurrentWidget(self._done_stage)
        self._stage.show()

        running_n = sum(1 for it in items if it.status == "running")
        queued_n = sum(1 for it in items if it.status == "queued")
        text = f"佇列 {len(items)} 支"
        if running_n:
            text += f" · {running_n} 處理中"
        self._queue_count_label.setText(text)
        # 「全部取消」只在有排隊中的工作時出現（單一進行中由場景的取消鈕負責）
        self._cancel_all_button.setVisible(queued_n >= 1)
        self._update_sidebar(items)

    # ---- 佇列側欄（auto：≥2 支才出現；失敗列強制顯示；Ctrl+L 手動切換）----

    def _sidebar_should_show(self, items) -> bool:  # noqa: ANN001
        if not items:
            return False
        # error/cancelled 的逐檔重試（與移除）只存在側欄列上——
        # DoneStage 只有「重試全部失敗」，cancelled 更是無路可達，強制顯示
        if any(it.status in ("error", "cancelled") for it in items):
            return True
        if self._sidebar_pref == "shown":
            return True
        if self._sidebar_pref == "hidden":
            return False
        return len(items) >= 2  # auto：單支維持單焦點，批次才出工作台

    def _update_sidebar(self, items) -> None:  # noqa: ANN001
        visible = self._sidebar_should_show(items)
        self._sidebar.setVisible(visible)
        self._sidebar_action.setChecked(visible)

    def _toggle_sidebar(self) -> None:
        items = [self._model.item(row) for row in range(self._model.rowCount())]
        self._sidebar_pref = "hidden" if self._sidebar.isVisible() else "shown"
        self._settings_store.setValue("sidebar", self._sidebar_pref)
        self._update_sidebar(items)

    def _update_clear_button(self) -> None:
        """佇列標頭的「清除已完成」只在有 done 列且仍有活動工作時顯示
        （全部結束時由完成場景的同名按鈕負責，避免同畫面兩顆）。

        按下它就會清掉最後的 done 列而讓自己消失——隱藏前若持有焦點，
        轉給旁邊的設定鈕，避免焦點無聲丟失。
        """
        items = [self._model.item(row) for row in range(self._model.rowCount())]
        has_done = any(it.status == "done" for it in items)
        has_active = any(it.status in ("running", "queued") for it in items)
        visible = has_done and has_active
        if not visible and self._clear_button.hasFocus():
            self._settings_button.setFocus()
        self._clear_button.setVisible(visible)

    def _update_window_title(self) -> None:
        """視窗標題帶總進度：處理中 k/n（目前工作 percent%）；全部結束還原。

        Dock 圖示 badge 同步顯示未完成件數（Qt 6.5+，macOS 原生預期）。
        """
        items = [self._model.item(row) for row in range(self._model.rowCount())]
        active = [it for it in items if it.status in ("running", "queued")]
        app = QGuiApplication.instance()
        if app is not None and hasattr(app, "setBadgeNumber"):
            app.setBadgeNumber(len(active))
        if not active:
            if self._title_state is not None:
                self._title_state = None
                self.setWindowTitle(WINDOW_TITLE)
            return
        total = len(items)
        current = total - len(active) + 1  # 完成數 + 1 ＝ 正在處理第幾件
        running = next((it for it in items if it.status == "running"), None)
        percent = running.percent if running is not None else 0
        state = (current, total, percent)
        if state == self._title_state:
            return  # 節流：數字沒變不重設標題
        self._title_state = state
        self.setWindowTitle(f"{WINDOW_TITLE} — 處理中 {current}/{total}（{percent}%）")

    # ---- 拖入檔案 → 建 Job ----

    def dragEnterEvent(self, event) -> None:  # noqa: ANN001
        """佇列非空時 DropZone 不在畫面上，整個視窗仍接受拖入加檔。"""
        if _extract_video_paths(event.mimeData()):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event) -> None:  # noqa: ANN001
        paths = _extract_video_paths(event.mimeData())
        if paths:
            event.acceptProposedAction()
            self._on_files_dropped(paths)
        else:
            event.ignore()

    def _on_files_dropped(self, paths: list[Path]) -> None:
        self._engine_settings = settings_dialog.load_engine_settings()
        glossary = settings_dialog.load_glossary_path()
        fmt = settings_dialog.load_output_format()
        suffix = ".zh-TW.vtt" if fmt == "vtt" else ".zh-TW.srt"
        # 去重：同批重複與「已在排隊/處理中」的不重排（兩份工作寫同一個
        # 輸出檔）；已結束（done/error/cancelled）的允許重新加入
        active = {
            self._model.item(row).job.video_path
            for row in range(self._model.rowCount())
            if self._model.item(row).status in ("running", "queued")
        }
        deduped: list[Path] = []
        skipped = 0
        for p in paths:
            if p in active:
                skipped += 1
                continue
            active.add(p)
            deduped.append(p)
        jobs = [
            Job(
                video_path=p,
                source_lang=self._current_lang(),
                engine=self._current_engine(),
                bilingual=self._bilingual_check.isChecked(),
                burn_in=self._burn_check.isChecked(),
                output_path=p.with_name(p.stem + suffix),
                glossary_path=glossary,
            )
            for p in deduped
        ]
        if skipped:
            self._show_transient_banner(f"已略過 {skipped} 支已在佇列中的影片")
        if not jobs:
            return
        job_ids = self._model.add_jobs(jobs)
        for job_id, job in zip(job_ids, jobs):
            self._worker.enqueue(job_id, job, self._engine_settings)
        # 本批選項確認條：把「這批用了什麼設定」攤在眼前，還能後悔
        self._last_batch_ids = job_ids
        self._show_batch_bar()

    # ---- 佇列持久化：關窗暫停、開窗續跑 ----

    def _restore_pending_jobs(self) -> None:
        jobs = queue_store.load_pending()
        queue_store.clear()
        if not jobs:
            return
        job_ids = self._model.add_jobs(jobs)
        for job_id, job in zip(job_ids, jobs):
            self._worker.enqueue(job_id, job, self._engine_settings)
        self._show_transient_banner(f"已恢復上次未完成的 {len(jobs)} 支影片，繼續處理中")

    def _show_transient_banner(self, message: str, timeout_ms: int = 10000) -> None:
        """插入自動關閉的一次性訊息橫幅（插在 header 分隔線之後）。"""
        bar = widgets.InlineBanner(message, self.centralWidget(), tone="info")
        bar.closed.connect(self._on_transient_banner_closed)
        self._root_layout.insertWidget(2, bar)
        timer = QTimer(bar)
        timer.setSingleShot(True)
        timer.timeout.connect(bar._on_close_clicked)
        timer.start(timeout_ms)

    def _on_transient_banner_closed(self) -> None:
        bar = self.sender()
        if isinstance(bar, QWidget):
            self._root_layout.removeWidget(bar)
            bar.deleteLater()

    # ---- 本批選項確認條 ----

    def _batch_summary_text(self) -> str:
        items = [self._model.item_by_id(i) for i in self._last_batch_ids]
        items = [it for it in items if it is not None]
        if not items:
            return ""
        job = items[0].job
        parts = [dict(LANG_OPTIONS).get(job.source_lang, job.source_lang)]
        if job.bilingual:
            parts.append("雙語")
        if job.burn_in:
            parts.append("燒錄")
        return f"已加入 {len(items)} 支影片：{' · '.join(parts)}"

    def _show_batch_bar(self) -> None:
        self._close_batch_bar()
        bar = widgets.InlineBanner(self._batch_summary_text(), self.centralWidget(), tone="info")
        bar.add_action("更改本批選項…", self._change_batch_options)
        bar.closed.connect(self._on_batch_bar_closed)
        # 插在 header 分隔線之後（index 0=header、1=分隔線）
        self._root_layout.insertWidget(2, bar)
        self._batch_bar = bar
        # 十餘秒後自動收起（timer 掛在 bar 上，bar 銷毀即失效）
        timer = QTimer(bar)
        timer.setSingleShot(True)
        timer.timeout.connect(lambda b=bar: self._close_batch_bar_if(b))
        timer.start(12000)

    def _on_batch_bar_closed(self) -> None:
        bar = self.sender()
        if self._batch_bar is bar:
            self._batch_bar = None
        if isinstance(bar, QWidget):
            self._root_layout.removeWidget(bar)
            bar.deleteLater()

    def _close_batch_bar_if(self, bar: widgets.InlineBanner) -> None:
        if self._batch_bar is bar:
            self._close_batch_bar()

    def _close_batch_bar(self) -> None:
        bar, self._batch_bar = self._batch_bar, None
        if bar is not None:
            self._root_layout.removeWidget(bar)
            bar.deleteLater()

    def _change_batch_options(self) -> None:
        """重排這批仍在等待中的影片：以新選項移除→重建（重用既有安全原語）。"""
        items = [
            it
            for i in self._last_batch_ids
            if (it := self._model.item_by_id(i)) is not None and it.status == "queued"
        ]
        if not items:
            return  # 全部已開始或結束，來不及改
        dialog = BatchOptionsDialog(items[0].job, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        # 對話框是 modal、可能開著很久，期間 worker 持續 dequeue——
        # 用開啟前的快照會把「已開始跑」的工作移除又重排（隱形續跑＋
        # 重複處理）。套用前依「最新」狀態重新過濾一次
        items = [
            it
            for it in items
            if (fresh := self._model.item_by_id(it.job_id)) is not None
            and fresh.status == "queued"
        ]
        if not items:
            return  # 對話框開著期間全部已開始或結束，來不及改
        lang, bilingual, burn = dialog.values()
        engine_settings = settings_dialog.load_engine_settings()
        new_jobs = []
        for it in items:
            self._worker.request_cancel(it.job_id)
            self._model.remove_job(it.job_id)
            new_jobs.append(
                dataclasses.replace(
                    it.job, source_lang=lang, bilingual=bilingual, burn_in=burn
                )
            )
        ids = self._model.add_jobs(new_jobs)
        for job_id, job in zip(ids, new_jobs):
            self._worker.enqueue(job_id, job, engine_settings)
        self._last_batch_ids = ids
        if self._batch_bar is not None:
            self._batch_bar.set_message(self._batch_summary_text())

    # ---- 佇列列操作 ----

    def _on_remove_requested(self, job_id: int) -> None:
        """移除佇列列：queued 需通知 worker 取消；cancelled 只清 UI
        （已結束的 id 不進 worker 的略過集合，避免集合殘留）。"""
        item = self._model.item_by_id(job_id)
        if item is not None and item.status == "queued":
            self._worker.request_cancel(job_id)
        self._model.remove_job(job_id)

    def _on_cancel_requested(self, job_id: int) -> None:
        item = self._model.item_by_id(job_id)
        if item is not None and item.status == "running":
            self._worker.request_cancel(job_id)

    def _on_retry_requested(self, job_id: int) -> None:
        """重試：換發新 job_id 後以原 Job 重新排入佇列。"""
        item = self._model.item_by_id(job_id)
        if item is None or item.status not in ("error", "cancelled"):
            return
        new_id = self._model.reset_for_retry(job_id)
        if new_id is not None:
            self._worker.enqueue(new_id, item.job, settings_dialog.load_engine_settings())

    def _retry_all_failed(self) -> None:
        """完成場景的「重試全部失敗」：逐一重排所有 error 列。"""
        failed_ids = [
            self._model.item(row).job_id
            for row in range(self._model.rowCount())
            if self._model.item(row).status == "error"
        ]
        for job_id in failed_ids:
            self._on_retry_requested(job_id)

    def _on_cancel_current(self) -> None:
        """處理中場景的「取消目前工作」：以 job_id 指名，不誤傷下一支。"""
        for row in range(self._model.rowCount()):
            item = self._model.item(row)
            if item.status == "running":
                self._worker.request_cancel(item.job_id)
                return

    def _cancel_all(self) -> None:
        """佇列標頭的「全部取消」：排隊中與進行中的都以 job_id 指名取消。"""
        for row in range(self._model.rowCount()):
            item = self._model.item(row)
            if item.status == "queued":
                self._worker.request_cancel(item.job_id)
                self._model.set_status(item.job_id, "cancelled")
            elif item.status == "running":
                self._worker.request_cancel(item.job_id)

    # ---- 系統通知與播報 ----

    def _notify(self, title: str, message: str, icon: QSystemTrayIcon.MessageIcon) -> None:
        """視窗非作用中才發系統通知並要求注意（Dock 跳動）；人在看著就不吵。"""
        app = QApplication.instance()
        watching = (
            app is not None
            and app.applicationState() == Qt.ApplicationState.ApplicationActive
            and self.isActiveWindow()
        )
        if watching:
            return
        self._tray.showMessage(title, message, icon)
        QApplication.alert(self)

    def _announce(self, text: str) -> None:
        """VoiceOver 播報（PySide6 版本沒有播報事件時靜默略過）。"""
        if QAccessibleAnnouncementEvent is None or QAccessible is None:
            return
        QAccessible.updateAccessibility(QAccessibleAnnouncementEvent(self, text))

    # ---- worker signal handlers（皆以 job_id 對應）----

    def _on_job_started(self, job_id: int) -> None:
        self._model.set_status(job_id, "running")

    def _on_job_progress(self, job_id: int, stage: str, done: int, total: int, detail: str) -> None:
        self._model.update_progress(job_id, stage, done, total, detail)

    def _on_job_finished(self, job_id: int, output_path: str) -> None:
        item = self._model.item_by_id(job_id)
        self._model.set_status(job_id, "done", output_path=Path(output_path))
        if item is not None:
            name = item.job.video_path.name
            self._notify(
                "字幕完成", f"{name} 的字幕已輸出", QSystemTrayIcon.MessageIcon.Information
            )
            self._announce(f"{name} 字幕完成")

    def _on_job_failed(self, job_id: int, message: str) -> None:
        item = self._model.item_by_id(job_id)
        self._model.set_status(job_id, "error", error_message=message)
        if item is not None:
            name = item.job.video_path.name
            self._notify("處理失敗", f"{name}：{message}", QSystemTrayIcon.MessageIcon.Critical)
            self._announce(f"{name} 處理失敗：{message}")

    def _on_job_cancelled(self, job_id: int) -> None:
        item = self._model.item_by_id(job_id)
        # 「全部取消」已先標過 cancelled：worker 稍後 dequeue 的補發事件不重複播報
        already_cancelled = item is not None and item.status == "cancelled"
        self._model.set_status(job_id, "cancelled")
        # 取消可能不是使用者親手按的（例如關窗中止），播報但不發系統通知
        if item is not None and not already_cancelled:
            self._announce(f"{item.job.video_path.name} 已取消")

    # ---- 首次設定：歡迎頁同意 → GGUF + whisper 合併下載 ----

    def _on_setup_start(self) -> None:
        """歡迎頁「下載並開始使用」：這是模型下載唯一的同意入口。"""
        self._setup_consent = True
        gguf_missing = not model_store.has_gguf(self._engine_settings.embedded_filename)
        whisper_missing = not asr.is_whisper_cached(self._engine_settings.whisper_model)
        self._setup_two_steps = gguf_missing and whisper_missing
        self._close_health_infobar()
        self._update_scene()  # 歡迎頁 → 拖放區（下載期間可以先排隊）
        if gguf_missing:
            self._maybe_download_gguf()
        elif whisper_missing:
            self._start_whisper_download()

    def _on_setup_later(self) -> None:
        """歡迎頁「稍後再說」：回到空狀態；引擎未就緒改由 banner 承載
        （附「下載模型」入口，之後隨時可以開始）。"""
        self._setup_declined = True
        self._update_scene()
        if self._last_health_ok is False:
            self._close_health_infobar()
            self._show_health_infobar(self._last_health_message)

    def _retry_setup_download(self) -> None:
        """下載失敗後的重試入口（卡片與 banner 共用）：依缺哪個模型續跑。"""
        self._setup_consent = True
        self._close_health_infobar()
        self._last_health_ok = None  # 下次健康結果重新評估是否要彈
        if not model_store.has_gguf(self._engine_settings.embedded_filename):
            self._gguf_attempted.discard(
                (self._engine_settings.embedded_repo, self._engine_settings.embedded_filename)
            )
            self._maybe_download_gguf()
        elif not asr.is_whisper_cached(self._engine_settings.whisper_model):
            self._whisper_attempted.discard(self._engine_settings.whisper_model)
            self._start_whisper_download()

    # ---- 引擎健康檢查（背景 thread，不阻擋加入佇列）----

    def _on_lang_changed(self, *_args) -> None:  # noqa: ANN002
        self._save_settings()
        self._update_scene()  # 歡迎頁與否取決於語言（中文直通不需模型）
        if self._current_lang() == "zh":
            self._close_health_infobar()  # 中文直通用不到引擎，收掉警示
        elif self._last_health_ok is False:
            # 切到需要翻譯的語言：引擎未就緒的話補跑健康檢查
            self._start_health_check()

    def _start_health_check(self) -> None:
        self._health_token += 1
        token = self._health_token
        engine_name = self._current_engine()
        label = dict(ENGINE_OPTIONS).get(engine_name, engine_name)
        self._health_label.setText(f"檢查引擎「{label}」狀態…")
        self._set_engine_dot("checking", f"檢查引擎「{label}」狀態…")

        checker = HealthCheckWorker(engine_name, self._engine_settings, self)
        checker.result.connect(lambda ok, msg, t=token, name=label: self._on_health_result(t, name, ok, msg))
        checker.finished.connect(lambda c=checker: self._cleanup_health_worker(c))
        self._health_workers.append(checker)
        checker.start()

    def _on_health_result(self, token: int, engine_label: str, ok: bool, message: str) -> None:
        if token != self._health_token:
            return  # 過期結果（使用者已切換引擎）
        # header 只放簡短結論（就緒訊息去掉括號細節；異常細節走 banner），
        # 完整訊息在色點 tooltip
        display = message.split("（", 1)[0] if ok else "引擎未就緒"
        self._health_label.setText(display)
        self._set_engine_dot("ok" if ok else "error", f"{engine_label}：{message}")
        self._last_health_message = message
        self._update_health_infobar(ok, message)
        # 來源選「中文」時不會用到翻譯引擎，別為此自動下載模型；
        # 內置模型下載必須經使用者同意（歡迎頁/banner 的下載按鈕）
        if not ok and self._current_lang() != "zh":
            if self._current_engine() == "local":
                self._maybe_auto_pull()
            elif self._current_engine() == "embedded" and self._setup_consent:
                self._maybe_download_gguf()

    # ---- 引擎未就緒橫幅（嵌在版面最上方，不飄浮）----

    def _update_health_infobar(self, ok: bool, message: str) -> None:
        """異常時顯示常駐橫幅，恢復時關掉；同一狀態不重複彈。"""
        if ok == self._last_health_ok:
            return
        self._last_health_ok = ok
        self._close_health_infobar()
        if not ok:
            self._show_health_infobar(message)

    def _show_health_infobar(self, message: str, *, retry_download: bool = False) -> None:
        """顯示「翻譯引擎未就緒」橫幅；retry_download 時附「重試下載」按鈕。

        歡迎頁或下載卡片在場時它們就是主要訊息，不再疊加警示；
        中文直通用不到引擎，也不彈（修「四重訊息互相矛盾」）。
        """
        if (
            not self._welcome_stage.isHidden()
            or not self._setup_card.isHidden()
            or self._current_lang() == "zh"
        ):
            return
        banner = widgets.InlineBanner(f"翻譯引擎未就緒——{message}", self.centralWidget())
        if retry_download:
            banner.add_action("重試下載", self._retry_setup_download)
        elif self._current_engine() == "embedded" and not self._setup_consent:
            # 「稍後再說」之後隨時可以從這裡開始下載
            banner.add_action("下載模型", self._on_setup_start)
        # 使用者手動關掉：移除橫幅並清 reference
        banner.closed.connect(self._on_health_infobar_closed)
        self._root_layout.insertWidget(0, banner)
        self._health_infobar = banner

    def _on_health_infobar_closed(self) -> None:
        banner = self.sender()
        if self._health_infobar is banner:
            self._health_infobar = None
        if isinstance(banner, QWidget):
            self._root_layout.removeWidget(banner)
            banner.deleteLater()

    def _close_health_infobar(self) -> None:
        banner, self._health_infobar = self._health_infobar, None
        if banner is not None:
            self._root_layout.removeWidget(banner)
            banner.deleteLater()

    # ---- Ollama 自動下載模型 ----

    def _maybe_auto_pull(self) -> None:
        key = (self._engine_settings.local_base_url, self._engine_settings.local_model)
        if self._pull_worker is not None or key in self._pull_attempted:
            return
        self._pull_attempted.add(key)
        worker = ModelPullWorker(self._engine_settings, self)
        worker.progress.connect(self._on_pull_progress)
        worker.done.connect(self._on_pull_done)
        worker.finished.connect(lambda w=worker: self._cleanup_pull_worker(w))
        self._pull_worker = worker
        worker.start()

    def _on_pull_progress(self, text: str) -> None:
        # 下載中使用者可能切去別的引擎，別蓋掉那邊的健康訊息；
        # header 只放短句，完整進度在色點 tooltip
        if self._current_engine() == "local":
            self._health_label.setText("正在下載模型…")
            self._engine_dot.setToolTip(text)

    def _on_pull_done(self, pulled: bool, message: str) -> None:
        if pulled:
            self._start_health_check()  # 重新檢查 → 顯示「本地引擎就緒」
        elif message and self._current_engine() == "local":
            self._health_label.setText("模型下載失敗")
            self._engine_dot.setToolTip(message)
        # pulled=False 且 message 為空＝不適用（非 Ollama／已有模型／取消），保留原訊息

    def _cleanup_pull_worker(self, worker: ModelPullWorker) -> None:
        if self._pull_worker is worker:
            self._pull_worker = None
        # 同 health worker：不 deleteLater，交由父物件（視窗）銷毀
        worker.wait(3000)

    # ---- 內置引擎自動下載 GGUF 模型 ----

    def _maybe_download_gguf(self) -> None:
        key = (self._engine_settings.embedded_repo, self._engine_settings.embedded_filename)
        if self._gguf_worker is not None or key in self._gguf_attempted:
            return
        self._gguf_attempted.add(key)
        # 模型真的缺才顯示首次設定卡片（健康檢查失敗可能另有原因）
        if not model_store.has_gguf(self._engine_settings.embedded_filename):
            prefix = "步驟 1/2：" if self._setup_two_steps else ""
            self._setup_card.show_progress(
                f"{prefix}準備下載 {self._engine_settings.embedded_filename}…"
            )
            self._setup_card.show()
        worker = GgufDownloadWorker(self._engine_settings, self)
        worker.progress.connect(self._on_gguf_progress)
        worker.done.connect(self._on_gguf_done)
        worker.finished.connect(lambda w=worker: self._cleanup_gguf_worker(w))
        self._gguf_worker = worker
        worker.start()

    def _on_gguf_progress(self, text: str) -> None:
        # 首次設定卡片吃同一份進度（從文字抓百分比）；header 只放短句
        prefix = "步驟 1/2：" if self._setup_two_steps else ""
        self._setup_card.show_progress(f"{prefix}{text}")
        if self._current_engine() == "embedded":
            self._health_label.setText("正在下載翻譯模型…")
            self._engine_dot.setToolTip(text)

    def _on_gguf_done(self, downloaded: bool, message: str) -> None:
        if downloaded:
            self._start_health_check()  # 重新檢查 → 顯示「內置引擎就緒」
            # 合併下載敘事：翻譯模型完成後接著語音辨識模型（步驟 2/2）
            if not asr.is_whisper_cached(self._engine_settings.whisper_model):
                self._start_whisper_download()
            else:
                self._setup_card.hide()
                self._notify(
                    "模型準備完成", "可以開始翻譯影片了",
                    QSystemTrayIcon.MessageIcon.Information,
                )
                self._announce("模型準備完成，可以開始翻譯影片了")
        elif message:
            # 下載失敗：卡片顯示錯誤與「重試」；InfoBar 帶「重試下載」入口。
            # 下載動輒數十分鐘，使用者多半已走開——補系統通知與 VoiceOver 播報
            self._setup_card.show_failure(message)
            self._notify("模型下載失敗", message, QSystemTrayIcon.MessageIcon.Critical)
            self._announce(f"模型下載失敗：{message}")
            if self._current_engine() == "embedded":
                self._health_label.setText("模型下載失敗")
                self._close_health_infobar()
                self._last_health_ok = False
                self._show_health_infobar(message, retry_download=True)
        else:
            # 不適用（已有模型／取消）：保留原訊息，卡片也不用留著
            self._setup_card.hide()

    def _cleanup_gguf_worker(self, worker: GgufDownloadWorker) -> None:
        if self._gguf_worker is worker:
            self._gguf_worker = None
        # 同 health worker：不 deleteLater，交由父物件（視窗）銷毀
        worker.wait(3000)

    # ---- 語音辨識模型預下載（首次設定步驟 2）----

    def _start_whisper_download(self) -> None:
        model_name = self._engine_settings.whisper_model
        if self._whisper_worker is not None or model_name in self._whisper_attempted:
            return
        self._whisper_attempted.add(model_name)
        prefix = "步驟 2/2：" if self._setup_two_steps else ""
        self._setup_card.show_progress(f"{prefix}準備下載語音辨識模型 {model_name}…")
        self._setup_card.show()
        worker = WhisperDownloadWorker(self._engine_settings, self)
        worker.progress.connect(self._on_whisper_progress)
        worker.done.connect(self._on_whisper_done)
        worker.finished.connect(lambda w=worker: self._cleanup_whisper_worker(w))
        self._whisper_worker = worker
        worker.start()

    def _on_whisper_progress(self, text: str) -> None:
        prefix = "步驟 2/2：" if self._setup_two_steps else ""
        self._setup_card.show_progress(f"{prefix}{text}")
        if self._current_engine() == "embedded":
            self._health_label.setText("正在下載語音辨識模型…")
            self._engine_dot.setToolTip(text)

    def _on_whisper_done(self, downloaded: bool, message: str) -> None:
        if downloaded:
            self._setup_card.hide()
            self._start_health_check()  # header 短句還原成引擎就緒
            self._notify(
                "模型準備完成", "可以開始翻譯影片了",
                QSystemTrayIcon.MessageIcon.Information,
            )
            self._announce("模型準備完成，可以開始翻譯影片了")
        elif message:
            # 失敗：卡片顯示錯誤與「重試」；下載常發生在使用者走開時，補通知
            self._setup_card.show_failure(message)
            self._notify("模型下載失敗", message, QSystemTrayIcon.MessageIcon.Critical)
            self._announce(f"模型下載失敗：{message}")
        else:
            self._setup_card.hide()  # 不適用（已有快取／取消）

    def _cleanup_whisper_worker(self, worker: WhisperDownloadWorker) -> None:
        if self._whisper_worker is worker:
            self._whisper_worker = None
        worker.wait(3000)

    def _cleanup_health_worker(self, checker: HealthCheckWorker) -> None:
        if checker in self._health_workers:
            self._health_workers.remove(checker)
        # finished 發出時 thread 可能尚未完全退出，先 wait 到真正結束。
        # 注意：不可 deleteLater——若視窗（父物件）先被銷毀，殘留的
        # DeferredDelete 事件會對 QThread 造成懸掛刪除而 segfault；
        # checker 以視窗為 parent，交由父物件銷毀即可。
        checker.wait(3000)

    # ---- 關閉 ----

    def _confirm_close(self) -> bool:
        """有處理中/排隊中的工作時詢問是否結束；測試可 monkeypatch 此方法。

        關窗＝暫停：未完成的工作會保存，下次開啟自動繼續（佇列持久化）。
        """
        n = sum(
            1
            for row in range(self._model.rowCount())
            if self._model.item(row).status in ("running", "queued")
        )
        if n == 0:
            return True
        reply = QMessageBox.question(
            self,
            "暫停並結束？",
            f"還有 {n} 個工作未完成。\n結束後會先暫停，下次開啟 App 時自動繼續。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return reply == QMessageBox.StandardButton.Yes

    def closeEvent(self, event) -> None:  # noqa: ANN001
        if self._closing:
            # 收尾期間（下方 pump event loop 時）使用者再按關閉 → 忽略
            event.ignore()
            return
        if not self._confirm_close():
            event.ignore()
            return
        self._closing = True
        # 先記下要續跑的工作 id：收尾期間跑完的，存檔時以最終狀態剔除，
        # 避免「收尾 30 秒內完成的工作下次開啟又整支重跑」
        pending_ids = {
            self._model.item(row).job_id
            for row in range(self._model.rowCount())
            if self._model.item(row).status in ("running", "queued")
        }
        self._tray.hide()
        # 0) 讓晚到的健康檢查結果失效：關窗後才送達的結果不得再啟動
        #    自動下載 worker（否則視窗銷毀時 thread 還在跑）
        self._health_token += 1
        # 1) 先通知所有背景執行緒停止（取消旗標／停止迴圈），再一起等
        self._worker.stop()
        for downloader in (self._pull_worker, self._gguf_worker, self._whisper_worker):
            if downloader is not None:
                downloader.cancel()
        # 2) 邊處理事件邊等執行緒退出。whisper 模型載入／GPU 初始化本身
        #    無法中斷（可達十數秒），在 GUI 執行緒同步 wait() 超過 5 秒
        #    Windows 就顯示「沒有回應」，使用者強制結束反而觸發想避免的
        #    0xC0000409。改在此 pump event loop：UI 保持回應、進度與最終
        #    狀態照常送達 model；30 秒仍未退出才放棄等待（風險同舊行為）。
        self.setEnabled(False)  # 收尾期間擋掉一切互動
        threads = [self._worker, *self._health_workers]
        threads += [
            w
            for w in (self._pull_worker, self._gguf_worker, self._whisper_worker)
            if w is not None
        ]
        deadline = time.monotonic() + 30.0
        while any(t.isRunning() for t in threads) and time.monotonic() < deadline:
            QApplication.processEvents()
            for t in threads:
                if t.wait(50):
                    break  # 有執行緒剛退出 → 立刻回頭重驗全部
        # 3) 執行緒都停了（或逾時放棄）才斷線：先前殘留的 queued signal
        #    已在上方 pump 時送達，不會打到銷毀後的視窗
        _disconnect_all(
            self._worker.jobStarted,
            self._worker.progress,
            self._worker.jobFinished,
            self._worker.jobFailed,
            self._worker.jobCancelled,
        )
        for checker in list(self._health_workers):
            _disconnect_all(checker.result, checker.finished)
        self._health_workers.clear()
        for downloader in (self._pull_worker, self._gguf_worker, self._whisper_worker):
            if downloader is not None:
                _disconnect_all(downloader.progress, downloader.done, downloader.finished)
        self._pull_worker = None
        self._gguf_worker = None
        self._whisper_worker = None
        # 4) 依「最終」狀態寫入待續跑佇列：收尾期間完成的不再存（done），
        #    被關窗中斷的（cancelled/仍 running）與排隊中的照存，下次自動繼續
        queue_store.save_pending(
            [
                self._model.item(row).job
                for row in range(self._model.rowCount())
                if self._model.item(row).job_id in pending_ids
                and self._model.item(row).status != "done"
            ]
        )
        super().closeEvent(event)
