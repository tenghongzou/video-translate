"""模型準備 controller：引擎健康檢查、首次設定與模型自動下載（拆自 main_window）。

承接三件互相糾纏的事：
- 引擎健康檢查（背景 thread、token 失效機制）
- 首次設定狀態機（歡迎頁同意 → GGUF + whisper 合併下載敘事）
- 模型自動下載（Ollama pull、GGUF、whisper）與「引擎未就緒」橫幅

與主視窗是緊密協作關係：controller 持有下載/健檢的全部狀態與 worker
生命週期，UI 呈現（header 標籤、狀態點、首次設定卡片、通知/播報、
場景切換）仍透過 window 的既有介面操作。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import QObject
from PySide6.QtWidgets import QSystemTrayIcon, QWidget

if TYPE_CHECKING:
    from video_translate.app.main_window import MainWindow

from video_translate.app import widgets
from video_translate.app.qt_utils import disconnect_all
from video_translate.app.settings_dialog import ENGINE_OPTIONS
from video_translate.app.worker import (
    GgufDownloadWorker,
    GpuRuntimeDownloadWorker,
    HealthCheckWorker,
    ModelPullWorker,
    WhisperDownloadWorker,
)
from video_translate.core import asr, gpu_runtime, model_store


class ModelSetupController(QObject):
    """健康檢查 ＋ 首次設定 ＋ 模型下載的狀態與 worker 生命週期。"""

    def __init__(self, window: MainWindow) -> None:
        super().__init__(window)
        self._window = window
        self.health_workers: list[HealthCheckWorker] = []
        self.health_token = 0
        self.pull_worker: ModelPullWorker | None = None
        self.pull_attempted: set[tuple[str, str]] = set()  # (base_url, model) 每會話只自動 pull 一次
        self.gguf_worker: GgufDownloadWorker | None = None
        self.gguf_attempted: set[tuple[str, str]] = set()  # (repo, filename) 每會話只自動下載一次
        self.gpu_worker: GpuRuntimeDownloadWorker | None = None
        self.gpu_attempted = False  # 每會話只自動下載一次（重試時重設）
        self.whisper_worker: WhisperDownloadWorker | None = None
        self.whisper_attempted: set[str] = set()  # 每會話只自動下載一次
        self.health_infobar: widgets.InlineBanner | None = None  # 引擎未就緒的常駐橫幅
        self._showing_gpu_error = False  # 目前橫幅為 GPU 元件下載失敗的可重試提示
        self.last_health_ok: bool | None = None  # 上次健康結果；同一狀態不重複彈 InfoBar
        self.last_health_message = ""  # 最近一次健康訊息（稍後再說時餵給 banner）
        # 首次設定同意狀態：模型下載必須經使用者明確同意才開始
        self.consent = False
        self.declined = False
        self.two_steps = False  # 多步驟下載敘事（進度文案帶「步驟 k/n」）
        self._download_steps: list[str] = []

    # ---- 首次設定：歡迎頁同意 → GGUF + GPU 元件 + whisper 合併下載 ----

    @property
    def _settings(self):  # noqa: ANN202 - EngineSettings（永遠讀 window 的最新值）
        return self._window._engine_settings

    def _gpu_runtime_needed(self) -> bool:
        """內置引擎啟用 GPU 且本機有 NVIDIA GPU 但缺元件時回 True；例外視為沒有 GPU。"""
        if self._window._current_engine() != "embedded":
            return False
        if not self._settings.embedded_gpu:
            return False
        try:
            return bool(gpu_runtime.runtime_needed())
        except Exception:  # noqa: BLE001
            return False

    def _step_prefix(self, step: str) -> str:
        total = len(self._download_steps)
        if total >= 2 and step in self._download_steps:
            idx = self._download_steps.index(step) + 1
            return f"步驟 {idx}/{total}："
        return ""

    def on_setup_start(self) -> None:
        """歡迎頁「下載並開始使用」：這是模型下載唯一的同意入口。"""
        self.consent = True
        gguf_missing = not model_store.has_gguf(self._settings.embedded_filename)
        gpu_missing = self._gpu_runtime_needed()
        whisper_missing = not asr.is_whisper_cached(self._settings.whisper_model)
        self._download_steps = [
            name
            for name, missing in (
                ("gguf", gguf_missing),
                ("gpu", gpu_missing),
                ("whisper", whisper_missing),
            )
            if missing
        ]
        self.two_steps = len(self._download_steps) >= 2
        self.close_infobar()
        self._window._update_scene()  # 歡迎頁 → 拖放區（下載期間可以先排隊）
        if gguf_missing:
            self._maybe_download_gguf()
        elif gpu_missing:
            self._maybe_download_gpu_runtime()
        elif whisper_missing:
            self._start_whisper_download()

    def on_setup_later(self) -> None:
        """歡迎頁「稍後再說」：回到空狀態；引擎未就緒改由 banner 承載
        （附「下載模型」入口，之後隨時可以開始）。"""
        self.declined = True
        self._window._update_scene()
        if self.last_health_ok is False:
            self.close_infobar()
            self.show_infobar(self.last_health_message)

    def retry_download(self) -> None:
        """下載失敗後的重試入口（卡片與 banner 共用）：依缺哪個項目續跑。"""
        self.consent = True
        self.close_infobar()
        self.last_health_ok = None  # 下次健康結果重新評估是否要彈
        if not model_store.has_gguf(self._settings.embedded_filename):
            self.gguf_attempted.discard(
                (self._settings.embedded_repo, self._settings.embedded_filename)
            )
            self._maybe_download_gguf()
        elif self._gpu_runtime_needed():
            self.gpu_attempted = False
            self._maybe_download_gpu_runtime()
        elif not asr.is_whisper_cached(self._settings.whisper_model):
            self.whisper_attempted.discard(self._settings.whisper_model)
            self._start_whisper_download()

    # ---- 引擎健康檢查（背景 thread，不阻擋加入佇列）----

    def start_health_check(self) -> None:
        self.health_token += 1
        token = self.health_token
        engine_name = self._window._current_engine()
        label = dict(ENGINE_OPTIONS).get(engine_name, engine_name)
        self._window._health_label.setText(f"檢查引擎「{label}」狀態…")
        self._window._set_engine_dot("checking", f"檢查引擎「{label}」狀態…")

        # checker 以視窗為 parent：thread 生命週期與視窗銷毀語意不變
        checker = HealthCheckWorker(engine_name, self._settings, self._window)
        checker.result.connect(
            lambda ok, msg, t=token, name=label: self._on_health_result(t, name, ok, msg)
        )
        checker.finished.connect(lambda c=checker: self._cleanup_health_worker(c))
        self.health_workers.append(checker)
        checker.start()

    def _on_health_result(self, token: int, engine_label: str, ok: bool, message: str) -> None:
        if token != self.health_token:
            return  # 過期結果（使用者已切換引擎）
        # header 只放簡短結論（就緒訊息去掉括號細節；異常細節走 banner），
        # 完整訊息在色點 tooltip
        display = message.split("（", 1)[0] if ok else "引擎未就緒"
        self._window._health_label.setText(display)
        self._window._set_engine_dot("ok" if ok else "error", f"{engine_label}：{message}")
        self.last_health_message = message
        self._update_infobar(ok, message)
        # 來源選「中文」時不會用到翻譯引擎，別為此自動下載模型；
        # 內置模型／GPU 元件下載必須經使用者同意（歡迎頁/banner 的下載按鈕）
        if self._window._current_lang() != "zh":
            if not ok:
                if self._window._current_engine() == "local":
                    self._maybe_auto_pull()
                elif self._window._current_engine() == "embedded" and self.consent:
                    if not model_store.has_gguf(self._settings.embedded_filename):
                        self._maybe_download_gguf()
                    elif self._gpu_runtime_needed():
                        self._maybe_download_gpu_runtime()
            elif (
                self._window._current_engine() == "embedded"
                and self.consent
                and self._gpu_runtime_needed()
            ):
                self._maybe_download_gpu_runtime()

    # ---- 引擎未就緒橫幅（嵌在版面最上方，不飄浮）----

    def _update_infobar(self, ok: bool, message: str) -> None:
        """異常時顯示常駐橫幅，恢復時關掉；同一狀態不重複彈。"""
        if ok == self.last_health_ok:
            return
        self.last_health_ok = ok
        if ok and self._showing_gpu_error:
            # GPU 加速元件失敗時引擎仍可以 CPU 就緒，保留可重試提示
            return
        self.close_infobar()
        if not ok:
            self.show_infobar(message)

    def _show_gpu_error_infobar(self, message: str) -> None:
        """顯示 GPU 加速元件下載失敗的可重試橫幅（降級 CPU 仍可正常翻譯）。"""
        window = self._window
        if not window._welcome_stage.isHidden() or window._current_lang() == "zh":
            return
        self.close_infobar()
        self._showing_gpu_error = True
        banner = widgets.InlineBanner(
            f"{message}（可先以 CPU 模式翻譯）", window.centralWidget()
        )
        banner.add_action("重試下載", self.retry_download)
        banner.closed.connect(self._on_infobar_closed)
        window._root_layout.insertWidget(0, banner)
        self.health_infobar = banner

    def show_infobar(self, message: str, *, retry_download: bool = False) -> None:
        """顯示「翻譯引擎未就緒」橫幅；retry_download 時附「重試下載」按鈕。

        歡迎頁或下載卡片在場時它們就是主要訊息，不再疊加警示；
        中文直通用不到引擎，也不彈（修「四重訊息互相矛盾」）。
        """
        window = self._window
        if (
            not window._welcome_stage.isHidden()
            or not window._setup_card.isHidden()
            or window._current_lang() == "zh"
        ):
            return
        banner = widgets.InlineBanner(f"翻譯引擎未就緒——{message}", window.centralWidget())
        if retry_download:
            banner.add_action("重試下載", self.retry_download)
        elif window._current_engine() == "embedded" and not self.consent:
            # 「稍後再說」之後隨時可以從這裡開始下載
            banner.add_action("下載模型", self.on_setup_start)
        # 使用者手動關掉：移除橫幅並清 reference
        banner.closed.connect(self._on_infobar_closed)
        window._root_layout.insertWidget(0, banner)
        self.health_infobar = banner

    def _on_infobar_closed(self) -> None:
        banner = self.sender()
        if self.health_infobar is banner:
            self.health_infobar = None
            self._showing_gpu_error = False
        if isinstance(banner, QWidget):
            self._window._root_layout.removeWidget(banner)
            banner.deleteLater()

    def close_infobar(self) -> None:
        banner, self.health_infobar = self.health_infobar, None
        self._showing_gpu_error = False
        if banner is not None:
            self._window._root_layout.removeWidget(banner)
            banner.deleteLater()

    # ---- Ollama 自動下載模型 ----

    def _maybe_auto_pull(self) -> None:
        key = (self._settings.local_base_url, self._settings.local_model)
        if self.pull_worker is not None or key in self.pull_attempted:
            return
        self.pull_attempted.add(key)
        worker = ModelPullWorker(self._settings, self._window)
        worker.progress.connect(self._on_pull_progress)
        worker.done.connect(self._on_pull_done)
        worker.finished.connect(lambda w=worker: self._cleanup_pull_worker(w))
        self.pull_worker = worker
        worker.start()

    def _on_pull_progress(self, text: str) -> None:
        # 下載中使用者可能切去別的引擎，別蓋掉那邊的健康訊息；
        # header 只放短句，完整進度在色點 tooltip
        if self._window._current_engine() == "local":
            self._window._health_label.setText("正在下載模型…")
            self._window._engine_dot.setToolTip(text)

    def _on_pull_done(self, pulled: bool, message: str) -> None:
        if pulled:
            self.start_health_check()  # 重新檢查 → 顯示「本地引擎就緒」
        elif message and self._window._current_engine() == "local":
            self._window._health_label.setText("模型下載失敗")
            self._window._engine_dot.setToolTip(message)
        # pulled=False 且 message 為空＝不適用（非 Ollama／已有模型／取消），保留原訊息

    def _cleanup_pull_worker(self, worker: ModelPullWorker) -> None:
        if self.pull_worker is worker:
            self.pull_worker = None
        # 同 health worker：不 deleteLater，交由父物件（視窗）銷毀
        worker.wait(3000)

    # ---- 內置引擎自動下載 GGUF 模型 ----

    def _maybe_download_gguf(self) -> None:
        key = (self._settings.embedded_repo, self._settings.embedded_filename)
        if self.gguf_worker is not None or key in self.gguf_attempted:
            return
        self.gguf_attempted.add(key)
        # 模型真的缺才顯示首次設定卡片（健康檢查失敗可能另有原因）
        if not model_store.has_gguf(self._settings.embedded_filename):
            prefix = self._step_prefix("gguf")
            self._window._setup_card.show_progress(
                f"{prefix}準備下載 {self._settings.embedded_filename}…"
            )
            self._window._setup_card.show()
        worker = GgufDownloadWorker(self._settings, self._window)
        worker.progress.connect(self._on_gguf_progress)
        worker.done.connect(self._on_gguf_done)
        worker.finished.connect(lambda w=worker: self._cleanup_gguf_worker(w))
        self.gguf_worker = worker
        worker.start()

    def _on_gguf_progress(self, percent: int, text: str) -> None:
        # 首次設定卡片吃同一份進度（結構化百分比）；header 只放短句
        prefix = self._step_prefix("gguf")
        self._window._setup_card.show_progress(f"{prefix}{text}", percent)
        if self._window._current_engine() == "embedded":
            self._window._health_label.setText("正在下載翻譯模型…")
            self._window._engine_dot.setToolTip(text)

    def _on_gguf_done(self, downloaded: bool, message: str) -> None:
        window = self._window
        if downloaded:
            self.start_health_check()  # 重新檢查 → 顯示「內置引擎就緒」
            # 合併下載敘事：翻譯模型完成後依序接 GPU 加速元件（若需要）與語音辨識模型
            if self._gpu_runtime_needed():
                self._maybe_download_gpu_runtime()
            elif not asr.is_whisper_cached(self._settings.whisper_model):
                self._start_whisper_download()
            else:
                window._setup_card.hide()
                window._notify(
                    "模型準備完成", "可以開始翻譯影片了",
                    QSystemTrayIcon.MessageIcon.Information,
                )
                window._announce("模型準備完成，可以開始翻譯影片了")
        elif message:
            # 下載失敗：卡片顯示錯誤與「重試」；InfoBar 帶「重試下載」入口。
            # 下載動輒數十分鐘，使用者多半已走開——補系統通知與 VoiceOver 播報
            window._setup_card.show_failure(message)
            window._notify("模型下載失敗", message, QSystemTrayIcon.MessageIcon.Critical)
            window._announce(f"模型下載失敗：{message}")
            if window._current_engine() == "embedded":
                window._health_label.setText("模型下載失敗")
                self.close_infobar()
                self.last_health_ok = False
                self.show_infobar(message, retry_download=True)
        else:
            # 不適用（已有模型／取消）：保留原訊息，卡片也不用留著
            window._setup_card.hide()

    def _cleanup_gguf_worker(self, worker: GgufDownloadWorker) -> None:
        if self.gguf_worker is worker:
            self.gguf_worker = None
        # 同 health worker：不 deleteLater，交由父物件（視窗）銷毀
        worker.wait(3000)

    # ---- 內置引擎自動下載 GPU 加速元件 ----

    def _maybe_download_gpu_runtime(self) -> None:
        if self.gpu_worker is not None or self.gpu_attempted:
            return
        if not self._gpu_runtime_needed():
            return
        self.gpu_attempted = True
        prefix = self._step_prefix("gpu")
        self._window._setup_card.show_progress(f"{prefix}準備下載 GPU 加速元件…")
        self._window._setup_card.show()
        worker = GpuRuntimeDownloadWorker(self._window)
        worker.progress.connect(self._on_gpu_progress)
        worker.done.connect(self._on_gpu_done)
        worker.finished.connect(lambda w=worker: self._cleanup_gpu_worker(w))
        self.gpu_worker = worker
        worker.start()

    def _on_gpu_progress(self, percent: int, text: str) -> None:
        prefix = self._step_prefix("gpu")
        self._window._setup_card.show_progress(f"{prefix}{text}", percent)
        if self._window._current_engine() == "embedded":
            self._window._health_label.setText("正在下載 GPU 加速元件…")
            self._window._engine_dot.setToolTip(text)

    def _on_gpu_done(self, downloaded: bool, message: str) -> None:
        window = self._window
        if downloaded:
            self.close_infobar()
            self.start_health_check()
            if not asr.is_whisper_cached(self._settings.whisper_model):
                self._start_whisper_download()
            else:
                window._setup_card.hide()
                window._notify(
                    "模型準備完成", "可以開始翻譯影片了",
                    QSystemTrayIcon.MessageIcon.Information,
                )
                window._announce("模型準備完成，可以開始翻譯影片了")
        elif message:
            # GPU 加速元件下載失敗不影響使用（降級為 CPU）：
            # infobar 顯示可重試的錯誤即可；若 whisper 尚未下載則繼續下載
            self._show_gpu_error_infobar(message)
            if not asr.is_whisper_cached(self._settings.whisper_model):
                self._start_whisper_download()
            else:
                window._setup_card.hide()
                self.start_health_check()
        else:
            # 不適用（已有元件／取消）：保留原訊息，卡片收起
            window._setup_card.hide()

    def _cleanup_gpu_worker(self, worker: GpuRuntimeDownloadWorker) -> None:
        if self.gpu_worker is worker:
            self.gpu_worker = None
        worker.wait(3000)

    # ---- 語音辨識模型預下載（首次設定最後步驟）----

    def _start_whisper_download(self) -> None:
        model_name = self._settings.whisper_model
        if self.whisper_worker is not None or model_name in self.whisper_attempted:
            return
        self.whisper_attempted.add(model_name)
        prefix = self._step_prefix("whisper")
        self._window._setup_card.show_progress(f"{prefix}準備下載語音辨識模型 {model_name}…")
        self._window._setup_card.show()
        worker = WhisperDownloadWorker(self._settings, self._window)
        worker.progress.connect(self._on_whisper_progress)
        worker.done.connect(self._on_whisper_done)
        worker.finished.connect(lambda w=worker: self._cleanup_whisper_worker(w))
        self.whisper_worker = worker
        worker.start()

    def _on_whisper_progress(self, percent: int, text: str) -> None:
        prefix = self._step_prefix("whisper")
        self._window._setup_card.show_progress(f"{prefix}{text}", percent)
        if self._window._current_engine() == "embedded":
            self._window._health_label.setText("正在下載語音辨識模型…")
            self._window._engine_dot.setToolTip(text)

    def _on_whisper_done(self, downloaded: bool, message: str) -> None:
        window = self._window
        if downloaded:
            window._setup_card.hide()
            self.start_health_check()  # header 短句還原成引擎就緒
            window._notify(
                "模型準備完成", "可以開始翻譯影片了",
                QSystemTrayIcon.MessageIcon.Information,
            )
            window._announce("模型準備完成，可以開始翻譯影片了")
        elif message:
            # 失敗：卡片顯示錯誤與「重試」；下載常發生在使用者走開時，補通知
            window._setup_card.show_failure(message)
            window._notify("模型下載失敗", message, QSystemTrayIcon.MessageIcon.Critical)
            window._announce(f"模型下載失敗：{message}")
        else:
            window._setup_card.hide()  # 不適用（已有快取／取消）

    def _cleanup_whisper_worker(self, worker: WhisperDownloadWorker) -> None:
        if self.whisper_worker is worker:
            self.whisper_worker = None
        worker.wait(3000)

    def _cleanup_health_worker(self, checker: HealthCheckWorker) -> None:
        if checker in self.health_workers:
            self.health_workers.remove(checker)
        # finished 發出時 thread 可能尚未完全退出，先 wait 到真正結束。
        # 注意：不可 deleteLater——即使 thread 已結束、甚至先 setParent(None)
        # 脫鉤，殘留的 DeferredDelete 事件仍會造成懸掛刪除 access violation
        # （實測兩種寫法都會炸）；checker 以視窗為 parent，交由父物件銷毀。
        checker.wait(3000)

    # ---- 關窗收尾（由 MainWindow.closeEvent 呼叫）----

    def invalidate_pending_results(self) -> None:
        """讓晚到的健康檢查結果失效：關窗後才送達的結果不得再啟動下載 worker。"""
        self.health_token += 1

    def cancel_downloads(self) -> None:
        for downloader in (
            self.pull_worker,
            self.gguf_worker,
            self.gpu_worker,
            self.whisper_worker,
        ):
            if downloader is not None:
                downloader.cancel()

    def live_threads(self) -> list:  # noqa: ANN202 - list[QThread]
        return [
            *self.health_workers,
            *(
                w
                for w in (
                    self.pull_worker,
                    self.gguf_worker,
                    self.gpu_worker,
                    self.whisper_worker,
                )
                if w is not None
            ),
        ]

    def disconnect_and_clear(self) -> None:
        """執行緒都停了（或逾時放棄）後斷開全部 signal 並清掉 reference。"""
        for checker in list(self.health_workers):
            disconnect_all(checker.result, checker.finished)
        self.health_workers.clear()
        for downloader in (
            self.pull_worker,
            self.gguf_worker,
            self.gpu_worker,
            self.whisper_worker,
        ):
            if downloader is not None:
                disconnect_all(downloader.progress, downloader.done, downloader.finished)
        self.pull_worker = None
        self.gguf_worker = None
        self.gpu_worker = None
        self.whisper_worker = None
