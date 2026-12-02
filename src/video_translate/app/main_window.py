"""主視窗：DropZone + 工作佇列 + 工具列 + 引擎健康狀態列。

worker 事件一律以穩定 job_id 對應（見 job_model / worker 模組說明），
列 widget 只知道自己目前的 row，點按鈕時即時查出該列的 job_id。
"""

from __future__ import annotations

import time
from pathlib import Path

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QAction, QGuiApplication, QIcon, QKeySequence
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

from video_translate.app import (
    dock,
    icons,
    motion,
    queue_store,
    scenes,
    settings_dialog,
    theme,
    tokens,
    widgets,
)
from video_translate.core import asr, model_store
from video_translate.app.batch_bar import BatchBarController
from video_translate.app.constants import LANG_OPTIONS, WINDOW_TITLE
from video_translate.app.drop_zone import DropZone, _extract_video_paths
from video_translate.app.job_model import JobQueueModel
from video_translate.app.model_setup import ModelSetupController
from video_translate.app.qt_utils import disconnect_all
from video_translate.app.queue_widgets import JobListPanel
from video_translate.app.settings_dialog import ENGINE_OPTIONS, SettingsDialog
from video_translate.app.setup_card import SetupCard
from video_translate.app.worker import PipelineWorker
from video_translate.core.types import Job

_SIDEBAR_WIDTH = 260  # 佇列側欄寬度（px）
_SIDEBAR_CONTENT_WIDTH = _SIDEBAR_WIDTH - 12  # 扣掉側欄的左內距


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(WINDOW_TITLE)
        self.resize(880, 640)  # 佇列側欄（260px）滑出後主舞台仍有餘裕
        self.setMinimumSize(720, 480)

        self._settings_store = settings_dialog.open_settings()
        self._engine_settings = settings_dialog.load_engine_settings()
        self._closing = False  # 關窗收尾中：擋掉重入的 closeEvent
        self._title_state: tuple[int, int, int] | None = None  # 標題節流：(第幾件, 總數, 百分比)
        # Dock 進度的底圖：全程只有這一張，還原＝畫回它本身。
        # 刻意不在啟動時就 setWindowIcon——沒有進度可畫時讓打包的 .icns
        #（macOS bundle icon）自己顯示，別用重繪版把它換掉
        self._base_icon = icons.app_icon_pixmap(dock.ICON_SIZE)
        # 健康檢查／首次設定／模型下載的狀態與 worker 生命週期（見 model_setup 模組）
        self._setup = ModelSetupController(self)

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
        # 本批選項確認條的完整生命週期（見 batch_bar 模組）
        self._batch = BatchBarController(self, self._model, self._worker, root)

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
        self._setup_card.retryRequested.connect(self._setup.retry_download)
        self._setup_card.hide()
        main_col.addWidget(self._setup_card, 0)

        # 中央舞台：首次見面＝歡迎頁；空佇列＝拖放區撐滿；
        # 有活動工作＝環形進度；全部結束＝收尾
        self._welcome_stage = scenes.WelcomeStage(central)
        self._welcome_stage.startRequested.connect(self._setup.on_setup_start)
        self._welcome_stage.laterRequested.connect(self._setup.on_setup_later)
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
        # 滑出＝逐步「揭露」固定寬的內容，而不是把內容擠成一條再撐開：
        # 動畫只推 maximumWidth（minimumWidth 固定 0），內容自己有固定寬度，
        # 側欄的 sizeHint 因此穩定在 _SIDEBAR_WIDTH，寬度就精準跟著上限走。
        # （每幀改 minimumWidth 會逼整棵版面重算約束——列增刪時撞上正在
        # 銷毀的列 widget，會偶發 segfault）
        self._sidebar.setMinimumWidth(0)
        self._sidebar.setMaximumWidth(0)
        self._sidebar_shown = False  # 意圖（動畫期間與 isVisible() 不一致）
        self._sidebar_animation = motion.animator(
            self._sidebar, b"maximumWidth", duration=motion.DURATION_SLIDE
        )
        self._sidebar_animation.finished.connect(self._on_sidebar_slide_finished)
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
        # 側欄標頭：件數會隨佇列增減跳動，套等寬數字
        tokens.apply_type(self._queue_count_label, tokens.CALLOUT, tabular=True)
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
        # 內容固定寬：滑動時被裁切而非重排（列不必每幀重算換行／截斷）
        self._job_list.setFixedWidth(_SIDEBAR_CONTENT_WIDTH)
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
        self._setup.start_health_check()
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
        tokens.apply_type(self._health_label, tokens.FOOTNOTE)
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
            self._setup.start_health_check()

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
        gpu_bytes = 0
        if self._engine_settings.embedded_gpu:
            try:
                from video_translate.core import gpu_runtime

                if gpu_runtime.runtime_needed():
                    gpu_bytes = gpu_runtime.RUNTIME_SIZE_ESTIMATE
            except Exception:  # noqa: BLE001
                gpu_bytes = 0
        free = shutil.disk_usage(Path.home()).free
        self._welcome_stage.set_requirements(needed, free, gpu_runtime_bytes=gpu_bytes)

    def _update_scene(self) -> None:
        """中央舞台場景切換：首次見面＝歡迎頁；空＝拖放區撐滿；
        有活動＝環形進度；全部結束＝收尾。"""
        items = [self._model.item(row) for row in range(self._model.rowCount())]
        if not items:
            self._stage.hide()
            self._update_sidebar(items)
            if (
                self._needs_first_run_setup()
                and not self._setup.consent
                and not self._setup.declined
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
        self._set_sidebar_visible(visible)
        self._sidebar_action.setChecked(visible)

    def _set_sidebar_visible(self, visible: bool) -> None:
        """側欄滑出／收合（寬度動畫）。

        `_sidebar_shown` 是「意圖」而非當下的 isVisible()——收合期間側欄
        還在畫面上滑動，拿 isVisible() 判斷會在動畫中途讀到相反的答案。
        每次 model 變動都會進來，意圖沒變就不重啟動畫。
        """
        if visible == self._sidebar_shown:
            return
        self._sidebar_shown = visible
        if visible:
            self._sidebar.show()
        started = motion.glide(
            self._sidebar_animation,
            self._sidebar.maximumWidth(),
            _SIDEBAR_WIDTH if visible else 0,
        )
        if not started:
            # 沒有可動的距離（例如滑出才剛開始就被切回來）：finished 不會
            # 發射，直接落終態，否則側欄會停在 0 寬卻沒真的隱藏
            self._on_sidebar_slide_finished()

    def _on_sidebar_slide_finished(self) -> None:
        if not self._sidebar_shown:
            self._sidebar.hide()

    def _toggle_sidebar(self) -> None:
        items = [self._model.item(row) for row in range(self._model.rowCount())]
        self._sidebar_pref = "hidden" if self._sidebar_shown else "shown"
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
        """視窗標題與 Dock 進度：處理中 k/n（目前工作 percent%）；全部結束還原。

        標題、Dock 進度條與件數 badge 都從同一組節流後的數字算出——
        兩邊不講不同故事（規劃書）。Dock badge 是 Qt 6.5+ 的 macOS 原生預期。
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
                self._set_dock_progress(None)  # 閒置：圖示還原，不留進度痕跡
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
        self._set_dock_progress(dock.batch_progress(current, total, percent))

    def _set_dock_progress(self, progress: float | None) -> None:
        """把批次總進度畫到 app icon（Dock／Windows 工作列）。"""
        app = QGuiApplication.instance()
        if app is None:
            return
        app.setWindowIcon(QIcon(dock.render_progress(self._base_icon, progress)))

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
        self._batch.show_for(job_ids)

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

    # ---- 本批選項確認條（邏輯在 batch_bar.BatchBarController）----

    @property
    def _batch_bar(self) -> widgets.InlineBanner | None:
        """測試觸點：暴露目前的確認條 widget。"""
        return self._batch.bar

    def _change_batch_options(self) -> None:
        self._batch.change_options()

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

    # ---- 模型準備（健檢／首次設定／下載，邏輯在 model_setup.ModelSetupController）----

    def _on_lang_changed(self, *_args) -> None:  # noqa: ANN002
        self._save_settings()
        self._update_scene()  # 歡迎頁與否取決於語言（中文直通不需模型）
        if self._current_lang() == "zh":
            self._setup.close_infobar()  # 中文直通用不到引擎，收掉警示
        elif self._setup.last_health_ok is False:
            # 切到需要翻譯的語言：引擎未就緒的話補跑健康檢查
            self._setup.start_health_check()

    @property
    def _setup_two_steps(self) -> bool:
        """測試觸點：首次設定是否為「步驟 k/2」的雙模型敘事。"""
        return self._setup.two_steps

    @property
    def _last_health_ok(self) -> bool | None:
        """測試觸點：最近一次引擎健康結果。"""
        return self._setup.last_health_ok

    @_last_health_ok.setter
    def _last_health_ok(self, value: bool | None) -> None:
        self._setup.last_health_ok = value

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
        # 關窗不留進度痕跡：收尾要等背景執行緒，期間 Dock 上不該還掛著
        # 一條停住的進度條
        if self._title_state is not None:
            self._set_dock_progress(None)
        # 0) 讓晚到的健康檢查結果失效：關窗後才送達的結果不得再啟動
        #    自動下載 worker（否則視窗銷毀時 thread 還在跑）
        self._setup.invalidate_pending_results()
        # 1) 先通知所有背景執行緒停止（取消旗標／停止迴圈），再一起等
        self._worker.stop()
        self._setup.cancel_downloads()
        # 2) 邊處理事件邊等執行緒退出。whisper 模型載入／GPU 初始化本身
        #    無法中斷（可達十數秒），在 GUI 執行緒同步 wait() 超過 5 秒
        #    Windows 就顯示「沒有回應」，使用者強制結束反而觸發想避免的
        #    0xC0000409。改在此 pump event loop：UI 保持回應、進度與最終
        #    狀態照常送達 model；30 秒仍未退出才放棄等待（風險同舊行為）。
        self.setEnabled(False)  # 收尾期間擋掉一切互動
        threads = [self._worker, *self._setup.live_threads()]
        deadline = time.monotonic() + 30.0
        while any(t.isRunning() for t in threads) and time.monotonic() < deadline:
            QApplication.processEvents()
            for t in threads:
                if t.wait(50):
                    break  # 有執行緒剛退出 → 立刻回頭重驗全部
        # 3) 執行緒都停了（或逾時放棄）才斷線：先前殘留的 queued signal
        #    已在上方 pump 時送達，不會打到銷毀後的視窗
        disconnect_all(
            self._worker.jobStarted,
            self._worker.progress,
            self._worker.jobFinished,
            self._worker.jobFailed,
            self._worker.jobCancelled,
        )
        self._setup.disconnect_and_clear()
        # 4) 所有 worker 都已收掉，關閉常駐的 GPU 推論子行程（llama-server），
        #    避免關窗後殘留孤兒行程；任何例外都不阻礙正常關窗
        try:
            from video_translate.core import llama_server

            llama_server.shutdown_server()
        except Exception:  # noqa: BLE001
            pass
        # 5) 依「最終」狀態寫入待續跑佇列：收尾期間完成的不再存（done），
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
