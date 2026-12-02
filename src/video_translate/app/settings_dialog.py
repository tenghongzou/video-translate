"""設定對話框：語音辨識、翻譯引擎、輸出等設定的讀寫（QSettings + keyring）。"""

from __future__ import annotations

import logging
from pathlib import Path

import keyring
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from video_translate.app import theme, tokens
from video_translate.core.types import EngineSettings

SETTINGS_ORG = "VideoTranslate"
SETTINGS_APP = "VideoTranslate"
KEYRING_SERVICE = "VideoTranslate"
KEYRING_API_KEY_NAME = "claude_api_key"

_logger = logging.getLogger(__name__)

WHISPER_MODELS = ["tiny", "base", "small", "medium", "large-v3"]
CLAUDE_CLI_MODELS = ["haiku", "sonnet", "opus"]
OUTPUT_FORMATS = ["srt", "vtt"]

# 下拉選單的人話標籤（值仍是上面兩張表，順序一一對應）
WHISPER_CHOICE_LABELS: dict[str, str] = {
    "tiny": "最快（品質最低）",
    "base": "快",
    "small": "平衡",
    "medium": "較準",
    "large-v3": "最準（預設，較慢）",
}
OUTPUT_FORMAT_LABELS: dict[str, str] = {
    "srt": "SRT（通用，預設）",
    "vtt": "WebVTT（網頁播放器用）",
}

# (內部值, 顯示文字)——預設 embedded 對一般使用者是唯一正解，
# 引擎切換屬進階決策，收在設定而不佔主畫面（uiux-redesign-v2 Phase 2）。
# "local" 的語意是「自訂 OpenAI 相容端點」（Ollama/LM Studio/vLLM…），
# 內部值不改以相容既有設定
ENGINE_OPTIONS: list[tuple[str, str]] = [
    ("embedded", "內置引擎（免安裝）"),
    ("local", "自訂（OpenAI 相容 API）"),
    ("claude", "Claude API"),
    ("claude-cli", "Claude CLI（免 API key）"),
]


def open_settings() -> QSettings:
    """開啟共用 QSettings 命名空間（測試可 monkeypatch 此函式）。"""
    return QSettings(SETTINGS_ORG, SETTINGS_APP)


def _read_api_key() -> tuple[str | None, bool]:
    """讀系統金鑰圈的 API Key，回傳 (key, 讀取是否成功)。

    讀取失敗（keyring 後端暫時不可用）≠ 未設定：呼叫端不得把失敗時的
    空欄位存回去，否則會把使用者原本好好的 key 無聲刪掉。
    """
    try:
        return keyring.get_password(KEYRING_SERVICE, KEYRING_API_KEY_NAME), True
    except Exception:  # noqa: BLE001
        _logger.warning("系統金鑰圈讀取失敗", exc_info=True)
        return None, False


def _write_api_key(key: str) -> bool:
    """寫入 API Key（空字串代表刪除），回傳是否成功；例外不外拋。"""
    try:
        if key:
            keyring.set_password(KEYRING_SERVICE, KEYRING_API_KEY_NAME, key)
        else:
            existing, ok = _read_api_key()
            if not ok:
                return False  # 後端不可用，無從得知有沒有 key，不能宣稱刪除成功
            if existing:
                keyring.delete_password(KEYRING_SERVICE, KEYRING_API_KEY_NAME)
        return True
    except Exception:  # noqa: BLE001
        _logger.warning("系統金鑰圈寫入失敗", exc_info=True)
        return False


def _read_bool(settings: QSettings, key: str, default: bool) -> bool:
    """從 QSettings 讀回布林值（相容 INI 讀成字串 'true'/'false'）。"""
    raw = settings.value(key, default)
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str):
        lower = raw.strip().lower()
        if lower in ("true", "1", "yes", "on"):
            return True
        if lower in ("false", "0", "no", "off"):
            return False
        return default
    if raw is None:
        return default
    return bool(raw)


def load_engine_settings() -> EngineSettings:
    """從 QSettings + keyring 組出 EngineSettings（缺值取 dataclass 預設）。"""
    s = open_settings()
    d = EngineSettings()
    return EngineSettings(
        local_base_url=str(s.value("local_base_url", d.local_base_url)) or d.local_base_url,
        local_model=str(s.value("local_model", d.local_model)) or d.local_model,
        claude_model=str(s.value("claude_model", d.claude_model)) or d.claude_model,
        claude_api_key=_read_api_key()[0] or None,
        claude_cli_model=str(s.value("claude_cli_model", d.claude_cli_model)) or d.claude_cli_model,
        whisper_model=str(s.value("whisper_model", d.whisper_model)) or d.whisper_model,
        embedded_repo=str(s.value("embedded_repo", d.embedded_repo)) or d.embedded_repo,
        embedded_filename=str(s.value("embedded_filename", d.embedded_filename)) or d.embedded_filename,
        embedded_gpu=_read_bool(s, "embedded_gpu", d.embedded_gpu),
    )


def load_output_format() -> str:
    """輸出格式（srt / vtt），不合法值回退 srt。"""
    fmt = str(open_settings().value("output_format", "srt"))
    return fmt if fmt in OUTPUT_FORMATS else "srt"


def load_glossary_path() -> Path | None:
    """術語表路徑（未設定回 None）。"""
    raw = str(open_settings().value("glossary_path", "") or "")
    return Path(raw) if raw else None


class SettingsDialog(QDialog):
    """macOS 偏好設定式分頁對話框：「一般」與「翻譯引擎」。

    一般＝使用者心智模型的決策（辨識精準度、輸出、術語表）；
    翻譯引擎＝進階參數，且只顯示所選引擎那一組（QStackedWidget），
    不再把四個引擎的工程參數全部攤在臉上。
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("設定")
        self.setMinimumWidth(540)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(12)

        tabs = QTabWidget(self)
        tabs.addTab(self._build_general_tab(), "一般")
        tabs.addTab(self._build_engine_tab(), "翻譯引擎")
        root.addWidget(tabs, 1)

        # ---- 按鈕列 ----
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel_button = QPushButton("取消", self)
        cancel_button.clicked.connect(self.reject)
        buttons.addWidget(cancel_button)
        self._save_button = QPushButton("儲存", self)
        self._save_button.setObjectName("primaryButton")  # 吃 tokens.app_qss 的主色樣式
        self._save_button.setDefault(True)  # Enter 直接儲存
        self._save_button.clicked.connect(self._on_save)
        buttons.addWidget(self._save_button)
        root.addLayout(buttons)

        # macOS 鍵盤導覽關閉時 Tab 會跳過按鈕/下拉，一律明確宣告可聚焦
        theme.ensure_keyboard_focus(cancel_button, self._save_button)

        self._load()

    # ---- 分頁 ----

    @staticmethod
    def _hint(text: str, parent: QWidget) -> QLabel:
        label = QLabel(text, parent)
        label.setWordWrap(True)
        tokens.apply_type(label, tokens.FOOTNOTE)
        label.setStyleSheet(f"color: {theme.secondary_text_color()};")
        return label

    @staticmethod
    def _configure_form(form: QFormLayout) -> None:
        """macOS 原生樣式的表單欄位預設 FieldsStayAtSizeHint（縮到最小），
        輸入框會被截斷——明確宣告欄位吃滿可用寬度。"""
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        form.setHorizontalSpacing(12)
        form.setVerticalSpacing(10)

    def _build_general_tab(self) -> QWidget:
        page = QWidget(self)
        form = QFormLayout(page)
        form.setContentsMargins(20, 20, 20, 20)
        self._configure_form(form)

        # 辨識精準度：人話標籤（值仍是 whisper 模型名，順序同 WHISPER_MODELS）
        self._whisper_combo = QComboBox(page)
        self._whisper_combo.addItems(
            [WHISPER_CHOICE_LABELS.get(m, m) for m in WHISPER_MODELS]
        )
        self._whisper_combo.setAccessibleName("語音辨識精準度")
        form.addRow("辨識精準度：", self._whisper_combo)
        form.addRow("", self._hint("越準確的模型速度越慢、越吃資源。", page))

        self._format_combo = QComboBox(page)
        self._format_combo.addItems(
            [OUTPUT_FORMAT_LABELS.get(f, f) for f in OUTPUT_FORMATS]
        )
        self._format_combo.setAccessibleName("字幕輸出格式")
        form.addRow("輸出格式：", self._format_combo)

        glossary_row = QHBoxLayout()
        self._glossary_edit = QLineEdit(page)
        self._glossary_edit.setReadOnly(True)
        self._glossary_edit.setPlaceholderText("未設定")
        self._glossary_edit.setAccessibleName("術語表路徑")
        glossary_row.addWidget(self._glossary_edit, 1)
        browse_button = QPushButton("選擇…", page)
        browse_button.setAccessibleName("選擇術語表檔案")
        browse_button.clicked.connect(self._pick_glossary)
        glossary_row.addWidget(browse_button, 0)
        clear_button = QPushButton("清除", page)
        clear_button.setAccessibleName("清除術語表")
        clear_button.clicked.connect(lambda: self._glossary_edit.setText(""))
        glossary_row.addWidget(clear_button, 0)
        form.addRow("術語表：", glossary_row)
        form.addRow("", self._hint("固定譯法的詞彙表（人名、專有名詞），選填。", page))

        # 辨識快取：逐字稿明文留存在快取目錄（重試免重付辨識成本），
        # 處理私密影片的使用者需要明確的清除出口
        self._clear_cache_button = QPushButton("清除辨識快取", page)
        self._clear_cache_button.setAccessibleName("清除語音辨識快取")
        self._clear_cache_button.clicked.connect(self._clear_asr_cache)
        form.addRow("辨識快取：", self._clear_cache_button)
        self._cache_hint = self._hint(
            "辨識結果（逐字稿）會暫存於本機，翻譯失敗重試時免重新辨識。", page
        )
        form.addRow("", self._cache_hint)

        theme.ensure_keyboard_focus(
            self._whisper_combo,
            self._format_combo,
            browse_button,
            clear_button,
            self._clear_cache_button,
        )
        return page

    def _clear_asr_cache(self) -> None:
        from video_translate.core import asr_cache

        removed = asr_cache.clear()
        self._cache_hint.setText(
            f"已清除 {removed} 份辨識快取。" if removed else "沒有可清除的辨識快取。"
        )

    def _build_engine_tab(self) -> QWidget:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(10)

        form = QFormLayout()
        self._configure_form(form)
        self._engine_combo = QComboBox(page)
        for _, label in ENGINE_OPTIONS:
            self._engine_combo.addItem(label)
        self._engine_combo.setAccessibleName("翻譯引擎")
        form.addRow("引擎：", self._engine_combo)
        form.addRow(
            "", self._hint("預設的內置引擎免安裝即可用；其他選項需自行架設或申請。", page)
        )
        layout.addLayout(form)

        # 只顯示所選引擎的參數（不再四組全部攤開）
        self._engine_stack = QStackedWidget(page)
        self._engine_stack.addWidget(self._build_embedded_page())  # embedded
        self._engine_stack.addWidget(self._build_local_page())  # local
        self._engine_stack.addWidget(self._build_claude_page())  # claude
        self._engine_stack.addWidget(self._build_cli_page())  # claude-cli
        self._engine_combo.currentIndexChanged.connect(self._engine_stack.setCurrentIndex)
        layout.addWidget(self._engine_stack)
        layout.addStretch(1)

        theme.ensure_keyboard_focus(self._engine_combo)
        return page

    def _build_embedded_page(self) -> QWidget:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 6, 0, 0)
        layout.setSpacing(6)
        layout.addWidget(
            self._hint("模型（約 4.3 GB）由 App 自動下載與管理，不需要任何設定。", page)
        )
        self._embedded_gpu_check = QCheckBox("使用 NVIDIA GPU 加速（建議）", page)
        self._embedded_gpu_check.setAccessibleName("使用 NVIDIA GPU 加速")
        layout.addWidget(self._embedded_gpu_check)
        self._gpu_status_label = self._hint("", page)
        layout.addWidget(self._gpu_status_label)
        layout.addStretch(1)
        theme.ensure_keyboard_focus(self._embedded_gpu_check)
        return page

    def _refresh_gpu_status(self) -> None:
        """偵測本機 NVIDIA GPU 與加速元件狀態；任何例外視為沒有 GPU。"""
        from video_translate.core import gpu_runtime, model_store

        try:
            has_gpu = bool(gpu_runtime.is_supported_platform()) and bool(
                gpu_runtime.has_nvidia_gpu()
            )
            ready = has_gpu and bool(gpu_runtime.has_runtime())
        except Exception:  # noqa: BLE001
            has_gpu = False
            ready = False

        self._embedded_gpu_check.setEnabled(has_gpu)
        if not has_gpu:
            self._gpu_status_label.setText("未偵測到 NVIDIA GPU")
        elif ready:
            self._gpu_status_label.setText("已就緒")
        else:
            size_text = model_store.format_size(gpu_runtime.RUNTIME_SIZE_ESTIMATE)
            self._gpu_status_label.setText(
                f"GPU 加速元件尚未下載（約 {size_text}，將於下次翻譯前自動下載）"
            )

    def _build_local_page(self) -> QWidget:
        page = QWidget(self)
        form = QFormLayout(page)
        form.setContentsMargins(0, 6, 0, 0)
        self._configure_form(form)
        self._local_url_edit = QLineEdit(page)
        self._local_url_edit.setPlaceholderText("http://localhost:11434/v1")
        form.addRow("Base URL：", self._local_url_edit)
        self._local_model_edit = QLineEdit(page)
        self._local_model_edit.setPlaceholderText("hf.co/mradermacher/Hunyuan-MT-7B-GGUF:Q4_K_M")
        form.addRow("模型名：", self._local_model_edit)
        form.addRow("", self._hint("任何 OpenAI 相容端點都可以：Ollama、LM Studio、vLLM 等，需自行架設。", page))
        theme.ensure_keyboard_focus(self._local_url_edit, self._local_model_edit)
        return page

    def _build_claude_page(self) -> QWidget:
        page = QWidget(self)
        form = QFormLayout(page)
        form.setContentsMargins(0, 6, 0, 0)
        self._configure_form(form)
        self._claude_model_edit = QLineEdit(page)
        self._claude_model_edit.setPlaceholderText("claude-opus-4-8")
        form.addRow("模型名：", self._claude_model_edit)
        self._api_key_edit = QLineEdit(page)
        self._api_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self._api_key_edit.setPlaceholderText("留空則改用 ANTHROPIC_API_KEY 環境變數")
        form.addRow("API Key：", self._api_key_edit)
        theme.ensure_keyboard_focus(self._claude_model_edit, self._api_key_edit)
        return page

    def _build_cli_page(self) -> QWidget:
        page = QWidget(self)
        form = QFormLayout(page)
        form.setContentsMargins(0, 6, 0, 0)
        self._configure_form(form)
        self._cli_model_combo = QComboBox(page)
        self._cli_model_combo.addItems(CLAUDE_CLI_MODELS)
        form.addRow("模型：", self._cli_model_combo)
        form.addRow("", self._hint("使用已登入的 Claude CLI（claude -p），免 API Key。", page))
        theme.ensure_keyboard_focus(self._cli_model_combo)
        return page

    # ---- 載入 / 儲存 ----

    def _load(self) -> None:
        s = open_settings()
        d = EngineSettings()

        engine = str(s.value("engine", "embedded"))
        engine_idx = next((i for i, (v, _) in enumerate(ENGINE_OPTIONS) if v == engine), 0)
        self._engine_combo.setCurrentIndex(engine_idx)
        self._embedded_gpu_check.setChecked(_read_bool(s, "embedded_gpu", d.embedded_gpu))
        self._refresh_gpu_status()

        whisper = str(s.value("whisper_model", d.whisper_model))
        idx = WHISPER_MODELS.index(whisper) if whisper in WHISPER_MODELS else len(WHISPER_MODELS) - 1
        self._whisper_combo.setCurrentIndex(idx)

        self._local_url_edit.setText(str(s.value("local_base_url", d.local_base_url)))
        self._local_model_edit.setText(str(s.value("local_model", d.local_model)))
        self._claude_model_edit.setText(str(s.value("claude_model", d.claude_model)))
        key, key_ok = _read_api_key()
        self._api_key_readable = key_ok  # 讀取失敗時，儲存不得把空欄位當「要刪除」
        self._api_key_edit.setText(key or "")
        if not key_ok:
            self._api_key_edit.setPlaceholderText("金鑰圈暫時無法讀取——留空可保留原有 Key")

        cli_model = str(s.value("claude_cli_model", d.claude_cli_model))
        cli_idx = CLAUDE_CLI_MODELS.index(cli_model) if cli_model in CLAUDE_CLI_MODELS else 0
        self._cli_model_combo.setCurrentIndex(cli_idx)

        self._glossary_edit.setText(str(s.value("glossary_path", "") or ""))
        fmt = str(s.value("output_format", "srt"))
        self._format_combo.setCurrentIndex(OUTPUT_FORMATS.index(fmt) if fmt in OUTPUT_FORMATS else 0)

    def _on_save(self) -> None:
        d = EngineSettings()
        s = open_settings()
        s.setValue("engine", ENGINE_OPTIONS[self._engine_combo.currentIndex()][0])
        s.setValue("embedded_gpu", self._embedded_gpu_check.isChecked())
        s.setValue("whisper_model", WHISPER_MODELS[self._whisper_combo.currentIndex()])
        s.setValue("local_base_url", self._local_url_edit.text().strip() or d.local_base_url)
        s.setValue("local_model", self._local_model_edit.text().strip() or d.local_model)
        s.setValue("claude_model", self._claude_model_edit.text().strip() or d.claude_model)
        s.setValue("claude_cli_model", CLAUDE_CLI_MODELS[self._cli_model_combo.currentIndex()])
        s.setValue("glossary_path", self._glossary_edit.text().strip())
        s.setValue("output_format", OUTPUT_FORMATS[self._format_combo.currentIndex()])
        new_key = self._api_key_edit.text().strip()
        # 金鑰圈讀取失敗時欄位是空的，不能把「空」當成使用者要刪除：
        # 只有讀取成功（空值＝真的要刪）或使用者輸入了新值才寫入
        if self._api_key_readable or new_key:
            if not _write_api_key(new_key):
                QMessageBox.warning(
                    self,
                    "無法存取系統金鑰圈",
                    "API Key 沒有儲存成功（其他設定已儲存）。\n請稍後再試一次。",
                )
        self.accept()

    # ---- 術語表挑選 ----

    def _pick_glossary(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "選擇術語表", "", "術語表 (*.yaml *.yml *.json *.txt);;所有檔案 (*)"
        )
        if path:
            self._glossary_edit.setText(path)
