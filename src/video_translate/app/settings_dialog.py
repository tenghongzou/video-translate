"""設定對話框：語音辨識、翻譯引擎、輸出等設定的讀寫（QSettings + keyring）。"""

from __future__ import annotations

from pathlib import Path

import keyring
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from video_translate.app import theme
from video_translate.core.types import EngineSettings

SETTINGS_ORG = "VideoTranslate"
SETTINGS_APP = "VideoTranslate"
KEYRING_SERVICE = "VideoTranslate"
KEYRING_API_KEY_NAME = "claude_api_key"

WHISPER_MODELS = ["tiny", "base", "small", "medium", "large-v3"]
CLAUDE_CLI_MODELS = ["haiku", "sonnet", "opus"]
OUTPUT_FORMATS = ["srt", "vtt"]

# (內部值, 顯示文字)——預設 embedded 對一般使用者是唯一正解，
# 引擎切換屬進階決策，收在設定而不佔主畫面（uiux-redesign-v2 Phase 2）
ENGINE_OPTIONS: list[tuple[str, str]] = [
    ("embedded", "內置引擎（免安裝）"),
    ("local", "本地 Hunyuan"),
    ("claude", "Claude API"),
    ("claude-cli", "Claude CLI（免 API key）"),
]


def open_settings() -> QSettings:
    """開啟共用 QSettings 命名空間（測試可 monkeypatch 此函式）。"""
    return QSettings(SETTINGS_ORG, SETTINGS_APP)


def _read_api_key() -> str | None:
    """讀系統金鑰圈的 API Key；任何 keyring 例外一律視為未設定。"""
    try:
        return keyring.get_password(KEYRING_SERVICE, KEYRING_API_KEY_NAME)
    except Exception:  # noqa: BLE001
        return None


def _write_api_key(key: str) -> None:
    """寫入 API Key；空字串代表刪除。keyring 例外一律容忍（不阻斷儲存）。"""
    try:
        if key:
            keyring.set_password(KEYRING_SERVICE, KEYRING_API_KEY_NAME, key)
        else:
            keyring.delete_password(KEYRING_SERVICE, KEYRING_API_KEY_NAME)
    except Exception:  # noqa: BLE001
        pass


def load_engine_settings() -> EngineSettings:
    """從 QSettings + keyring 組出 EngineSettings（缺值取 dataclass 預設）。"""
    s = open_settings()
    d = EngineSettings()
    return EngineSettings(
        local_base_url=str(s.value("local_base_url", d.local_base_url)) or d.local_base_url,
        local_model=str(s.value("local_model", d.local_model)) or d.local_model,
        claude_model=str(s.value("claude_model", d.claude_model)) or d.claude_model,
        claude_api_key=_read_api_key() or None,
        claude_cli_model=str(s.value("claude_cli_model", d.claude_cli_model)) or d.claude_cli_model,
        whisper_model=str(s.value("whisper_model", d.whisper_model)) or d.whisper_model,
        embedded_repo=str(s.value("embedded_repo", d.embedded_repo)) or d.embedded_repo,
        embedded_filename=str(s.value("embedded_filename", d.embedded_filename)) or d.embedded_filename,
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
    """分組設定對話框：語音辨識 / 本地引擎 / Claude API / Claude CLI / 輸出。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("設定")
        self.setMinimumWidth(500)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(10)

        # ---- 翻譯引擎 ----
        engine_group = QGroupBox("翻譯引擎", self)
        engine_form = QFormLayout(engine_group)
        self._engine_combo = QComboBox(engine_group)
        for _, label in ENGINE_OPTIONS:
            self._engine_combo.addItem(label)
        self._engine_combo.setAccessibleName("翻譯引擎")
        engine_form.addRow("引擎：", self._engine_combo)
        engine_hint = QLabel("預設的內置引擎免安裝即可用；其他選項需自行架設或申請。", engine_group)
        engine_hint.setStyleSheet(f"color: {theme.secondary_text_color()};")
        engine_form.addRow("", engine_hint)
        root.addWidget(engine_group)

        # ---- 語音辨識 ----
        asr_group = QGroupBox("語音辨識", self)
        asr_form = QFormLayout(asr_group)
        self._whisper_combo = QComboBox(asr_group)
        self._whisper_combo.addItems(WHISPER_MODELS)
        asr_form.addRow("Whisper 模型：", self._whisper_combo)
        hint = QLabel("模型越大越準確，但速度越慢、越吃資源。", asr_group)
        # palette(mid) 對比僅約 2.5:1，改用達標次要灰（WCAG 1.4.3）
        hint.setStyleSheet(f"color: {theme.secondary_text_color()};")
        asr_form.addRow("", hint)
        root.addWidget(asr_group)

        # ---- 本地引擎 ----
        local_group = QGroupBox("本地引擎（Ollama / LM Studio）", self)
        local_form = QFormLayout(local_group)
        self._local_url_edit = QLineEdit(local_group)
        self._local_url_edit.setPlaceholderText("http://localhost:11434/v1")
        local_form.addRow("Base URL：", self._local_url_edit)
        self._local_model_edit = QLineEdit(local_group)
        self._local_model_edit.setPlaceholderText("hf.co/mradermacher/Hunyuan-MT-7B-GGUF:Q4_K_M")
        local_form.addRow("模型名：", self._local_model_edit)
        root.addWidget(local_group)

        # ---- Claude API ----
        claude_group = QGroupBox("Claude API", self)
        claude_form = QFormLayout(claude_group)
        self._claude_model_edit = QLineEdit(claude_group)
        self._claude_model_edit.setPlaceholderText("claude-opus-4-8")
        claude_form.addRow("模型名：", self._claude_model_edit)
        self._api_key_edit = QLineEdit(claude_group)
        self._api_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self._api_key_edit.setPlaceholderText("留空則改用 ANTHROPIC_API_KEY 環境變數")
        claude_form.addRow("API Key：", self._api_key_edit)
        root.addWidget(claude_group)

        # ---- Claude CLI ----
        cli_group = QGroupBox("Claude CLI", self)
        cli_form = QFormLayout(cli_group)
        self._cli_model_combo = QComboBox(cli_group)
        self._cli_model_combo.addItems(CLAUDE_CLI_MODELS)
        cli_form.addRow("模型：", self._cli_model_combo)
        root.addWidget(cli_group)

        # ---- 輸出 ----
        out_group = QGroupBox("輸出", self)
        out_form = QFormLayout(out_group)
        glossary_row = QHBoxLayout()
        self._glossary_edit = QLineEdit(out_group)
        self._glossary_edit.setReadOnly(True)
        self._glossary_edit.setPlaceholderText("未設定")
        self._glossary_edit.setAccessibleName("術語表路徑")
        glossary_row.addWidget(self._glossary_edit, 1)
        browse_button = QPushButton("選擇…", out_group)
        browse_button.setAccessibleName("選擇術語表檔案")
        browse_button.clicked.connect(self._pick_glossary)
        glossary_row.addWidget(browse_button, 0)
        clear_button = QPushButton("清除", out_group)
        clear_button.setAccessibleName("清除術語表")
        clear_button.clicked.connect(lambda: self._glossary_edit.setText(""))
        glossary_row.addWidget(clear_button, 0)
        out_form.addRow("術語表：", glossary_row)
        self._format_combo = QComboBox(out_group)
        self._format_combo.addItems(OUTPUT_FORMATS)
        out_form.addRow("輸出格式：", self._format_combo)
        root.addWidget(out_group)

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
        theme.ensure_keyboard_focus(
            self._engine_combo,
            self._whisper_combo,
            self._local_url_edit,
            self._local_model_edit,
            self._claude_model_edit,
            self._api_key_edit,
            self._cli_model_combo,
            browse_button,
            clear_button,
            self._format_combo,
            cancel_button,
            self._save_button,
        )

        self._load()

    # ---- 載入 / 儲存 ----

    def _load(self) -> None:
        s = open_settings()
        d = EngineSettings()

        engine = str(s.value("engine", "embedded"))
        engine_idx = next((i for i, (v, _) in enumerate(ENGINE_OPTIONS) if v == engine), 0)
        self._engine_combo.setCurrentIndex(engine_idx)

        whisper = str(s.value("whisper_model", d.whisper_model))
        idx = WHISPER_MODELS.index(whisper) if whisper in WHISPER_MODELS else len(WHISPER_MODELS) - 1
        self._whisper_combo.setCurrentIndex(idx)

        self._local_url_edit.setText(str(s.value("local_base_url", d.local_base_url)))
        self._local_model_edit.setText(str(s.value("local_model", d.local_model)))
        self._claude_model_edit.setText(str(s.value("claude_model", d.claude_model)))
        self._api_key_edit.setText(_read_api_key() or "")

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
        s.setValue("whisper_model", WHISPER_MODELS[self._whisper_combo.currentIndex()])
        s.setValue("local_base_url", self._local_url_edit.text().strip() or d.local_base_url)
        s.setValue("local_model", self._local_model_edit.text().strip() or d.local_model)
        s.setValue("claude_model", self._claude_model_edit.text().strip() or d.claude_model)
        s.setValue("claude_cli_model", CLAUDE_CLI_MODELS[self._cli_model_combo.currentIndex()])
        s.setValue("glossary_path", self._glossary_edit.text().strip())
        s.setValue("output_format", OUTPUT_FORMATS[self._format_combo.currentIndex()])
        _write_api_key(self._api_key_edit.text().strip())
        self.accept()

    # ---- 術語表挑選 ----

    def _pick_glossary(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "選擇術語表", "", "術語表 (*.yaml *.yml *.json *.txt);;所有檔案 (*)"
        )
        if path:
            self._glossary_edit.setText(path)
