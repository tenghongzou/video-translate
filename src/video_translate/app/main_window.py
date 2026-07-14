"""主視窗：DropZone + 工作佇列 + 工具列 + 引擎健康狀態列。

worker 事件一律以穩定 job_id 對應（見 job_model / worker 模組說明），
列 widget 只知道自己目前的 row，點按鈕時即時查出該列的 job_id。
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QModelIndex, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QProgressBar,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import CheckBox, ComboBox, PushButton

from video_translate.app import settings_dialog, theme
from video_translate.app.drop_zone import DropZone
from video_translate.app.job_model import STATUS_LABELS, JobQueueModel
from video_translate.app.settings_dialog import SettingsDialog
from video_translate.app.worker import (
    GgufDownloadWorker,
    HealthCheckWorker,
    ModelPullWorker,
    PipelineWorker,
)
from video_translate.core.types import Job

# (內部值, 顯示文字)
ENGINE_OPTIONS: list[tuple[str, str]] = [
    ("embedded", "內置引擎（免安裝）"),
    ("local", "本地 Hunyuan"),
    ("claude", "Claude API"),
    ("claude-cli", "Claude CLI（免 API key）"),
]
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
        self.setObjectName("jobRow")
        self.setStyleSheet(theme.JOB_ROW_QSS)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(4)

        top = QHBoxLayout()
        self._name_label = QLabel(self)
        self._name_label.setStyleSheet("font-weight: bold;")
        top.addWidget(self._name_label, 1)
        self._status_label = QLabel(self)
        top.addWidget(self._status_label, 0)

        self._remove_button = PushButton("移除", self)
        self._remove_button.clicked.connect(lambda: self.removeClicked.emit(self._job_id()))
        top.addWidget(self._remove_button, 0)

        self._cancel_button = PushButton("取消", self)
        self._cancel_button.clicked.connect(lambda: self.cancelClicked.emit(self._job_id()))
        top.addWidget(self._cancel_button, 0)

        self._retry_button = PushButton("重試", self)
        self._retry_button.clicked.connect(lambda: self.retryClicked.emit(self._job_id()))
        top.addWidget(self._retry_button, 0)

        self._reveal_button = PushButton("在資料夾顯示", self)
        self._reveal_button.clicked.connect(self._reveal_in_folder)
        top.addWidget(self._reveal_button, 0)
        layout.addLayout(top)

        self._progress_bar = QProgressBar(self)
        self._progress_bar.setRange(0, 100)
        self._progress_bar.setTextVisible(True)
        layout.addWidget(self._progress_bar)

        self._stage_label = QLabel(self)
        self._stage_label.setStyleSheet("color: palette(mid);")
        layout.addWidget(self._stage_label)

        self.refresh()

    def set_row(self, row: int) -> None:
        """列移除後由 panel 重新編號。"""
        self._row = row

    def _job_id(self) -> int:
        return self._model.item(self._row).job_id

    def refresh(self) -> None:
        item = self._model.item(self._row)
        self._name_label.setText(item.job.video_path.name)
        color = theme.STATUS_COLORS.get(item.status, "#8a8a8a")
        self._status_label.setText(STATUS_LABELS.get(item.status, item.status))
        self._status_label.setStyleSheet(f"color: {color}; font-weight: bold;")
        self._progress_bar.setValue(item.percent)
        text = item.stage_text
        if item.detail and item.status == "running":
            text = f"{text}　{item.detail}"
        self._stage_label.setText(text)
        # 依狀態切換操作按鈕
        self._remove_button.setVisible(item.status == "queued")
        self._cancel_button.setVisible(item.status == "running")
        self._retry_button.setVisible(item.status in ("error", "cancelled"))
        self._reveal_button.setVisible(item.status == "done" and item.output_path is not None)

    def _reveal_in_folder(self) -> None:
        item = self._model.item(self._row)
        if item.output_path is not None:
            # 開啟輸出檔所在資料夾（跨平台）
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(item.output_path.parent)))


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
        container = QWidget(self)
        self._layout = QVBoxLayout(container)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(6)
        self._layout.addStretch(1)
        self.setWidget(container)

        model.rowsInserted.connect(self._on_rows_inserted)
        model.rowsAboutToBeRemoved.connect(self._on_rows_about_to_be_removed)
        model.dataChanged.connect(self._on_data_changed)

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


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("影片自動字幕翻譯")
        self.resize(760, 640)

        self._settings_store = settings_dialog.open_settings()
        self._engine_settings = settings_dialog.load_engine_settings()
        self._health_workers: list[HealthCheckWorker] = []
        self._health_token = 0
        self._pull_worker: ModelPullWorker | None = None
        self._pull_attempted: set[tuple[str, str]] = set()  # (base_url, model) 每會話只自動 pull 一次
        self._gguf_worker: GgufDownloadWorker | None = None
        self._gguf_attempted: set[tuple[str, str]] = set()  # (repo, filename) 每會話只自動下載一次

        # ---- 資料模型與 worker ----
        self._model = JobQueueModel(self)
        self._worker = PipelineWorker(self)
        self._worker.jobStarted.connect(self._on_job_started)
        self._worker.progress.connect(self._on_job_progress)
        self._worker.jobFinished.connect(self._on_job_finished)
        self._worker.jobFailed.connect(self._on_job_failed)
        self._worker.jobCancelled.connect(self._on_job_cancelled)
        self._worker.start()

        # ---- 版面 ----
        central = QWidget(self)
        root = QVBoxLayout(central)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(10)

        self._drop_zone = DropZone(central)
        self._drop_zone.filesDropped.connect(self._on_files_dropped)
        root.addWidget(self._drop_zone, 0)

        self._job_list = JobListPanel(self._model, central)
        self._job_list.removeRequested.connect(self._on_remove_requested)
        self._job_list.cancelRequested.connect(self._on_cancel_requested)
        self._job_list.retryRequested.connect(self._on_retry_requested)
        root.addWidget(self._job_list, 1)

        root.addLayout(self._build_toolbar(central))
        self.setCentralWidget(central)

        # ---- 狀態列 ----
        self._health_label = QLabel("", self)
        self.statusBar().addWidget(self._health_label)

        self._load_settings()
        self._start_health_check()

    # ---- 工具列 ----

    def _build_toolbar(self, parent: QWidget) -> QHBoxLayout:
        bar = QHBoxLayout()
        bar.setSpacing(8)

        bar.addWidget(QLabel("引擎：", parent))
        self._engine_combo = ComboBox(parent)
        for _, label in ENGINE_OPTIONS:
            self._engine_combo.addItem(label)
        self._engine_combo.currentIndexChanged.connect(self._on_engine_changed)
        bar.addWidget(self._engine_combo)

        bar.addWidget(QLabel("來源語言：", parent))
        self._lang_combo = ComboBox(parent)
        for _, label in LANG_OPTIONS:
            self._lang_combo.addItem(label)
        self._lang_combo.currentIndexChanged.connect(self._save_settings)
        bar.addWidget(self._lang_combo)

        self._bilingual_check = CheckBox("雙語字幕", parent)
        self._bilingual_check.stateChanged.connect(self._save_settings)
        bar.addWidget(self._bilingual_check)

        self._burn_check = CheckBox("燒錄影片", parent)
        self._burn_check.stateChanged.connect(self._save_settings)
        bar.addWidget(self._burn_check)

        bar.addStretch(1)

        self._clear_button = PushButton("清除已完成", parent)
        self._clear_button.clicked.connect(self._model.clear_finished)
        bar.addWidget(self._clear_button)

        self._settings_button = PushButton("設定", parent)
        self._settings_button.clicked.connect(self._open_settings_dialog)
        bar.addWidget(self._settings_button)
        return bar

    # ---- 目前 UI 選項 ----

    def _current_engine(self) -> str:
        return ENGINE_OPTIONS[self._engine_combo.currentIndex()][0]

    def _current_lang(self) -> str:
        return LANG_OPTIONS[self._lang_combo.currentIndex()][0]

    # ---- QSettings ----

    def _load_settings(self) -> None:
        engine = str(self._settings_store.value("engine", "embedded"))
        lang = str(self._settings_store.value("source_lang", "auto"))
        bilingual = self._settings_store.value("bilingual", False, type=bool)
        burn_in = self._settings_store.value("burn_in", False, type=bool)

        engine_idx = next((i for i, (v, _) in enumerate(ENGINE_OPTIONS) if v == engine), 0)
        lang_idx = next((i for i, (v, _) in enumerate(LANG_OPTIONS) if v == lang), 0)
        # 先擋 signal，避免載入時觸發重複儲存/健康檢查
        self._engine_combo.blockSignals(True)
        self._engine_combo.setCurrentIndex(engine_idx)
        self._engine_combo.blockSignals(False)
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
        self._settings_store.setValue("engine", self._current_engine())
        self._settings_store.setValue("source_lang", self._current_lang())
        self._settings_store.setValue("bilingual", self._bilingual_check.isChecked())
        self._settings_store.setValue("burn_in", self._burn_check.isChecked())

    # ---- 設定對話框 ----

    def _open_settings_dialog(self) -> None:
        dialog = SettingsDialog(self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            # 設定已寫入 QSettings/keyring，重載並重新健康檢查
            self._engine_settings = settings_dialog.load_engine_settings()
            self._start_health_check()

    # ---- 拖入檔案 → 建 Job ----

    def _on_files_dropped(self, paths: list[Path]) -> None:
        self._engine_settings = settings_dialog.load_engine_settings()
        glossary = settings_dialog.load_glossary_path()
        fmt = settings_dialog.load_output_format()
        suffix = ".zh-TW.vtt" if fmt == "vtt" else ".zh-TW.srt"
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
            for p in paths
        ]
        if not jobs:
            return
        job_ids = self._model.add_jobs(jobs)
        for job_id, job in zip(job_ids, jobs):
            self._worker.enqueue(job_id, job, self._engine_settings)

    # ---- 佇列列操作 ----

    def _on_remove_requested(self, job_id: int) -> None:
        """移除排隊中的工作：worker 端標記略過，UI 立即標為已取消。"""
        self._worker.remove_queued(job_id)
        self._model.set_status(job_id, "cancelled")

    def _on_cancel_requested(self, job_id: int) -> None:
        item = self._model.item_by_id(job_id)
        if item is not None and item.status == "running":
            self._worker.request_cancel_current()

    def _on_retry_requested(self, job_id: int) -> None:
        """重試：換發新 job_id 後以原 Job 重新排入佇列。"""
        item = self._model.item_by_id(job_id)
        if item is None or item.status not in ("error", "cancelled"):
            return
        new_id = self._model.reset_for_retry(job_id)
        if new_id is not None:
            self._worker.enqueue(new_id, item.job, settings_dialog.load_engine_settings())

    # ---- worker signal handlers（皆以 job_id 對應）----

    def _on_job_started(self, job_id: int) -> None:
        self._model.set_status(job_id, "running")

    def _on_job_progress(self, job_id: int, stage: str, done: int, total: int, detail: str) -> None:
        self._model.update_progress(job_id, stage, done, total, detail)

    def _on_job_finished(self, job_id: int, output_path: str) -> None:
        self._model.set_status(job_id, "done", output_path=Path(output_path))

    def _on_job_failed(self, job_id: int, message: str) -> None:
        self._model.set_status(job_id, "error", error_message=message)

    def _on_job_cancelled(self, job_id: int) -> None:
        self._model.set_status(job_id, "cancelled")

    # ---- 引擎健康檢查（背景 thread，不阻擋加入佇列）----

    def _on_engine_changed(self, *_args) -> None:  # noqa: ANN002
        self._save_settings()
        self._start_health_check()

    def _start_health_check(self) -> None:
        self._health_token += 1
        token = self._health_token
        engine_name = self._current_engine()
        label = ENGINE_OPTIONS[self._engine_combo.currentIndex()][1]
        self._health_label.setText(f"⏳ 檢查引擎「{label}」狀態…")

        checker = HealthCheckWorker(engine_name, self._engine_settings, self)
        checker.result.connect(lambda ok, msg, t=token, name=label: self._on_health_result(t, name, ok, msg))
        checker.finished.connect(lambda c=checker: self._cleanup_health_worker(c))
        self._health_workers.append(checker)
        checker.start()

    def _on_health_result(self, token: int, engine_label: str, ok: bool, message: str) -> None:
        if token != self._health_token:
            return  # 過期結果（使用者已切換引擎）
        icon = "✅" if ok else "⚠️"
        self._health_label.setText(f"{icon} {engine_label}：{message}")
        # 來源選「中文」時不會用到翻譯引擎，別為此自動下載模型
        if not ok and self._current_lang() != "zh":
            if self._current_engine() == "local":
                self._maybe_auto_pull()
            elif self._current_engine() == "embedded":
                self._maybe_download_gguf()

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
        # 下載中使用者可能切去別的引擎，別蓋掉那邊的健康訊息
        if self._current_engine() == "local":
            self._health_label.setText(text)

    def _on_pull_done(self, pulled: bool, message: str) -> None:
        if pulled:
            self._start_health_check()  # 重新檢查 → 顯示「本地引擎就緒」
        elif message and self._current_engine() == "local":
            self._health_label.setText(f"⚠️ {message}")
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
        worker = GgufDownloadWorker(self._engine_settings, self)
        worker.progress.connect(self._on_gguf_progress)
        worker.done.connect(self._on_gguf_done)
        worker.finished.connect(lambda w=worker: self._cleanup_gguf_worker(w))
        self._gguf_worker = worker
        worker.start()

    def _on_gguf_progress(self, text: str) -> None:
        # 下載中使用者可能切去別的引擎，別蓋掉那邊的健康訊息
        if self._current_engine() == "embedded":
            self._health_label.setText(text)

    def _on_gguf_done(self, downloaded: bool, message: str) -> None:
        if downloaded:
            self._start_health_check()  # 重新檢查 → 顯示「內置引擎就緒」
        elif message and self._current_engine() == "embedded":
            self._health_label.setText(f"⚠️ {message}")
        # downloaded=False 且 message 為空＝不適用（已有模型／取消），保留原訊息

    def _cleanup_gguf_worker(self, worker: GgufDownloadWorker) -> None:
        if self._gguf_worker is worker:
            self._gguf_worker = None
        # 同 health worker：不 deleteLater，交由父物件（視窗）銷毀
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

    def closeEvent(self, event) -> None:  # noqa: ANN001
        # 0) 讓晚到的健康檢查結果失效：關窗後才送達的結果不得再啟動
        #    自動下載 worker（否則視窗銷毀時 thread 還在跑）
        self._health_token += 1
        # 1) 停掉 pipeline worker：等 thread 完全退出後再斷線，
        #    避免關窗後殘留的 queued signal 打到已銷毀的視窗
        self._worker.stop()
        self._worker.wait(3000)
        _disconnect_all(
            self._worker.jobStarted,
            self._worker.progress,
            self._worker.jobFinished,
            self._worker.jobFailed,
            self._worker.jobCancelled,
        )
        # 2) 健康檢查 thread：先斷線再等到真正結束（health check 很短）
        for checker in list(self._health_workers):
            _disconnect_all(checker.result, checker.finished)
            checker.wait(3000)
        self._health_workers.clear()
        # 3) 模型下載 thread：設取消旗標（pull 會在下一個進度事件間中止）
        if self._pull_worker is not None:
            _disconnect_all(
                self._pull_worker.progress, self._pull_worker.done, self._pull_worker.finished
            )
            self._pull_worker.cancel()
            self._pull_worker.wait(5000)
            self._pull_worker = None
        # 4) GGUF 下載 thread：比照 pull worker 收尾
        if self._gguf_worker is not None:
            _disconnect_all(
                self._gguf_worker.progress, self._gguf_worker.done, self._gguf_worker.finished
            )
            self._gguf_worker.cancel()
            self._gguf_worker.wait(5000)
            self._gguf_worker = None
        super().closeEvent(event)
