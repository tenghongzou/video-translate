"""內置引擎：llama-cpp-python 進程內載入 Hunyuan-MT GGUF，免安裝 Ollama。

與 LocalEngine 相同走逐段翻譯（Hunyuan-MT 特性），prompt 組裝與
回應清理直接重用 local.py。llama_cpp 一律 lazy import——測試環境
與未安裝 llama-cpp-python 時，模組本身仍可載入。
"""

from __future__ import annotations

from ..types import EngineSettings
from .base import TranslationEngine, TranslationError
from .local import build_prompt, sanitize_translation

# Hunyuan-MT 官方建議推論參數
_SAMPLING = {"temperature": 0.7, "top_k": 20, "top_p": 0.6, "repeat_penalty": 1.05}
_N_CTX = 2048


def _llama_cpp_available() -> bool:
    try:
        import llama_cpp  # noqa: F401
    except Exception:  # noqa: BLE001 - 原生庫載入失敗不只 ImportError
        return False
    return True


class EmbeddedEngine(TranslationEngine):
    """進程內 GGUF 推論引擎（模型與 llama_cpp 皆延遲載入）。"""

    name = "embedded"

    def __init__(self, settings: EngineSettings) -> None:
        self._settings = settings
        self._llama = None  # 首次 translate_chunk 才載入

    def translate_chunk(
        self,
        lines: list[str],
        *,
        source_lang: str,
        context: str = "",
        glossary: dict[str, str] | None = None,
    ) -> list[str]:
        # 逐段模型：一行一次推論；context/glossary 保留於介面但不使用
        llama = self._ensure_loaded()
        return [self._translate_line(llama, line) for line in lines]

    def _translate_line(self, llama, line: str) -> str:  # noqa: ANN001
        try:
            resp = llama.create_chat_completion(
                messages=[{"role": "user", "content": build_prompt(line)}],
                **_SAMPLING,
            )
            content = resp["choices"][0]["message"]["content"] or ""
        except Exception as exc:  # noqa: BLE001 - llama.cpp 例外型別不穩定
            raise TranslationError(f"內置引擎翻譯失敗：{exc}") from exc
        return sanitize_translation(content, line)  # 空回應/離題以原文 fallback

    def _ensure_loaded(self):  # noqa: ANN202
        if self._llama is None:
            from .. import model_store

            try:
                from llama_cpp import Llama
            except Exception as exc:  # noqa: BLE001
                raise TranslationError(
                    f"內置引擎不可用：llama-cpp-python 未安裝或載入失敗（{exc}）"
                ) from exc
            # 最後防線：模型檔不在就先下載。正常流程 pipeline/GUI 會在
            # 翻譯前先帶進度下載好，走到這裡代表前面被略過（如直接以
            # 程式呼叫引擎），僅為保險。download_gguf 內部有檔案鎖，
            # 即使與 GUI 背景下載同時執行也只會有一方實際下載。
            path = model_store.download_gguf(
                self._settings.embedded_repo, self._settings.embedded_filename
            )
            try:
                self._llama = Llama(
                    model_path=str(path), n_ctx=_N_CTX, n_gpu_layers=-1, verbose=False
                )
            except Exception as exc:  # noqa: BLE001
                raise TranslationError(f"內置引擎載入模型失敗：{exc}") from exc
        return self._llama

    def health_check(self) -> tuple[bool, str]:
        from .. import model_store

        if not _llama_cpp_available():
            return False, "內置引擎不可用：llama-cpp-python 未安裝"
        filename = self._settings.embedded_filename
        if not model_store.has_gguf(filename):
            return False, f"模型 {filename} 尚未下載（約 4.3 GB）"
        return True, f"內置引擎就緒（模型：{filename}）"
