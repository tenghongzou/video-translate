"""佇列側欄的列 widget 與清單容器（拆自 main_window）。

worker 事件一律以穩定 job_id 對應（見 job_model / worker 模組說明），
列 widget 只知道自己目前的 row，點按鈕時即時查出該列的 job_id。
"""

from __future__ import annotations

from PySide6.QtCore import QModelIndex, QSize, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from video_translate.app import icons, theme, tokens, widgets
from video_translate.app.dialogs import SubtitlePreviewDialog
from video_translate.app.job_model import STATUS_LABELS, JobQueueModel
from video_translate.core import subtitle


def _ignore_width(label: QLabel) -> None:
    """讓 label 的文字寬度不參與版面計算（版面配多寬就多寬）。

    省略型 label 的鐵律：文字是版面的「輸出」不是「輸入」——
    否則 setText（省略重算）→ 最小寬變動 → 版面重排 → resizeEvent →
    再 setText 的回饋圈，遇上捲軸出現/消失就振盪成堆疊溢位。
    """
    policy = label.sizePolicy()
    policy.setHorizontalPolicy(QSizePolicy.Policy.Ignored)
    label.setSizePolicy(policy)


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
        tokens.apply_type(self._name_label, tokens.HEADLINE)
        # 寬度策略 Ignored：省略字串在 resizeEvent 重算（setText），若文字
        # 寬度回饋成版面最小寬，會與捲軸出現/消失互相追逐成無窮遞迴
        # （堆疊溢位 0xC00000FD，crash dump 循環裡的 totalMinimumSize/
        # setMinimumSize 即此回饋）。label 寬度一律由版面配給、文字只出不進。
        _ignore_width(self._name_label)
        top.addWidget(self._name_label, 1)
        self._status_label = QLabel(self)
        # 狀態標籤帶百分比（「處理中 45%」），等寬數字避免右緣抽動
        tokens.apply_type(self._status_label, tokens.CALLOUT, tabular=True)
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

        # 狀態/錯誤訊息一律「單行省略」，嚴禁 setWordWrap：換行會讓列高
        # 隨寬度回饋，QScrollArea 捲軸出現/消失改變內容寬度時就會
        # 寬→高→捲軸→寬 無窮振盪，同步重排直接堆疊溢位（0xC00000FD，
        # 實際在起動與開跑時都炸過）。完整訊息在 tooltip 與輔助描述。
        self._stage_full = ""
        self._stage_label = QLabel(self)
        # 階段文字帶 k/n 與剩餘時間（「42/120 句 · 約剩 3 分鐘」），套等寬數字
        tokens.apply_type(self._stage_label, tokens.FOOTNOTE, tabular=True)
        _ignore_width(self._stage_label)  # 同 name label：寬度只出不進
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
        # 只換顏色——字級／字重由字階（Callout）在 __init__ 決定
        self._status_label.setStyleSheet(f"color: {theme.status_color(item.status)};")

        self._progress_bar.setValue(item.percent)
        # 非 running 不掛 0%/100% 空條（等待、錯誤、完成卡片都不需要）
        self._progress_bar.setVisible(item.status == "running")

        text = item.stage_text
        # total<=0 時 stage_text 已含 detail（見 format_stage_progress），別重複
        if item.detail and item.status == "running" and item.total > 0:
            text = f"{text}　{item.detail}"
        self._stage_full = text
        self._stage_label.setToolTip(text)  # 顯示可能被截斷，tooltip 永遠完整
        self._update_stage_elide()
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
        elided = metrics.elidedText(self._full_name, Qt.TextElideMode.ElideMiddle, width)
        if elided != self._name_label.text():  # 沒變就不 setText，少一次重排
            self._name_label.setText(elided)

    def _update_stage_elide(self) -> None:
        """狀態/錯誤訊息單行尾端截斷（…）；resizeEvent 時重算。"""
        metrics = self._stage_label.fontMetrics()
        width = max(self._stage_label.width(), 0)
        elided = metrics.elidedText(self._stage_full, Qt.TextElideMode.ElideRight, width)
        if elided != self._stage_label.text():
            self._stage_label.setText(elided)

    def resizeEvent(self, event) -> None:  # noqa: ANN001
        super().resizeEvent(event)
        self._update_name_elide()
        self._update_stage_elide()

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
        # 側欄固定寬（SIZE_SIDEBAR），水平捲軸沒有存在意義；禁用同時
        # 斬斷「內容最小寬 → 水平捲軸 → 視口高 → 垂直捲軸 → 內容寬」
        # 的振盪路徑（見 _ignore_width 的說明）
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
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
