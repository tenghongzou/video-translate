"""內置引擎：Hunyuan-MT GGUF 本地推論，免安裝 Ollama。

支援兩種後端（於首次 translate_chunk 時延遲決定）：
- GPU 路徑：Windows + NVIDIA GPU + GPU 元件已下載且 embedded_gpu=True 時，
  透過行程級單例 llama-server（CUDA）以 OpenAI 相容端點委派給 LocalEngine。
  若 llama-server 啟動失敗則記警告、停用後續 GPU 嘗試並自動降級回 CPU。
- CPU 路徑：以 llama-cpp-python 行程內推論。

與 LocalEngine 相同走逐段翻譯（Hunyuan-MT 特性），prompt 組裝與
回應清理直接重用 local.py。llama_cpp／gpu_runtime／llama_server 一律
lazy import——測試環境與未安裝 llama-cpp-python 時，模組本身仍可載入。
"""

from __future__ import annotations

import logging
from dataclasses import replace
from pathlib import Path
from typing import Literal

import httpx

from ..types import EngineSettings
from .base import TranslationEngine, TranslationError
from .local import SAMPLING as _SAMPLING
from .local import LocalEngine, build_prompt, sanitize_translation

_N_CTX = 2048
_logger = logging.getLogger(__name__)
# GPU 啟動失敗後於本行程內停用 GPU 嘗試，避免佇列中每個工作都重試並白等逾時
_gpu_disabled_after_failure = False


def _llama_cpp_available() -> bool:
    try:
        import llama_cpp  # noqa: F401
    except Exception:  # noqa: BLE001 - 原生庫載入失敗不只 ImportError
        return False
    return True


class EmbeddedEngine(TranslationEngine):
    """內置 GGUF 推論引擎（GPU 走 llama-server 委派 LocalEngine，CPU 走 llama-cpp-python）。"""

    name = "embedded"
    # 維持 chunk_concurrency = 1：
    # - GPU 路徑委派 LocalEngine，批內已有 4 路並發對齊 llama-server parallel=4，
    #   批間再並發只會在伺服器端排隊而無助提速；
    # - CPU 路徑的 llama-cpp-python 實例非執行緒安全，且後端為延遲決定（可能降級回 CPU）。

    def __init__(self, settings: EngineSettings) -> None:
        self._settings = settings
        self._llama = None  # CPU 路徑：首次 translate_chunk 才載入
        self._local: LocalEngine | None = None  # GPU 路徑：委派給 LocalEngine
        self._backend: Literal["gpu", "cpu"] | None = None
        self._server_held = False  # 已向 llama_server 單例登記使用（close 時釋放）

    @property
    def backend(self) -> Literal["gpu", "cpu"] | None:
        """目前選用的推論後端："gpu"、"cpu" 或 None（尚未決定）。"""
        return self._backend

    def translate_chunk(
        self,
        lines: list[str],
        *,
        source_lang: str,
        context: str = "",
        glossary: dict[str, str] | None = None,
    ) -> list[str]:
        # 逐段模型：一行一次推論；context/glossary 保留於介面但不使用
        if self._backend is None:
            if self._llama is not None:
                self._backend = "cpu"
            else:
                self._init_backend()
        if self._local is not None:
            return self._local.translate_chunk(
                lines, source_lang=source_lang, context=context, glossary=glossary
            )
        llama = self._ensure_loaded()
        return [self._translate_line(llama, line) for line in lines]

    def _init_backend(self) -> None:
        global _gpu_disabled_after_failure
        from .. import gpu_runtime, llama_server, model_store

        gguf_path: Path | None = None
        if (
            self._settings.embedded_gpu
            and not _gpu_disabled_after_failure
            and gpu_runtime.gpu_available()
        ):
            # 最後防線：確保 GGUF 模型已就位再啟動 llama-server
            gguf_path = model_store.download_gguf(
                self._settings.embedded_repo, self._settings.embedded_filename
            )
            try:
                server = llama_server.get_server(gguf_path)
            except llama_server.LlamaServerError as exc:
                _gpu_disabled_after_failure = True
                _logger.warning("GPU 加速（llama-server）啟動失敗，降級為 CPU 執行：%s", exc)
            else:
                local_settings = replace(
                    self._settings,
                    local_base_url=server.base_url,
                    local_model="hunyuan-mt",
                )
                # 明確給 transport：httpx 便不套用系統 HTTP(S)_PROXY，
                # 避免連本機 127.0.0.1 的請求被 proxy／VPN 軟體導走
                self._local = LocalEngine(local_settings, transport=httpx.HTTPTransport())
                self._server_held = True
                self._backend = "gpu"
                return

        self._ensure_loaded(gguf_path)
        self._backend = "cpu"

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

    def _ensure_loaded(self, gguf_path: Path | None = None):  # noqa: ANN202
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
            path = gguf_path or model_store.download_gguf(
                self._settings.embedded_repo, self._settings.embedded_filename
            )
            try:
                self._llama = Llama(
                    model_path=str(path), n_ctx=_N_CTX, n_gpu_layers=-1, verbose=False
                )
            except Exception as exc:  # noqa: BLE001
                raise TranslationError(f"內置引擎載入模型失敗：{exc}") from exc
        return self._llama

    def close(self) -> None:
        # 只關閉內部 LocalEngine 的 HTTP 連線；llama-server 是行程級單例，
        # 跨工作重用並由 App 結束或 atexit 收掉，此處不得停機。
        if self._local is not None:
            self._local.close()
            self._local = None
        if self._server_held:
            # 不立即停機（下一個工作可直接重用），由閒置計時關閉
            from .. import llama_server

            self._server_held = False
            llama_server.release_server()

    def health_check(self) -> tuple[bool, str]:
        from .. import gpu_runtime, model_store

        filename = self._settings.embedded_filename
        if (
            self._settings.embedded_gpu
            and not _gpu_disabled_after_failure
            and gpu_runtime.gpu_available()
        ):
            if not model_store.has_gguf(filename):
                return False, f"模型 {filename} 尚未下載（約 4.3 GB）"
            return True, "內置引擎就緒（NVIDIA GPU 加速）"

        if not _llama_cpp_available():
            return False, "內置引擎不可用：llama-cpp-python 未安裝"
        if not model_store.has_gguf(filename):
            return False, f"模型 {filename} 尚未下載（約 4.3 GB）"
        if self._settings.embedded_gpu and gpu_runtime.runtime_needed():
            return (
                True,
                f"內置引擎就緒（模型：{filename}；"
                "偵測到 NVIDIA GPU，GPU 加速元件尚未下載，暫以 CPU 執行）",
            )
        return True, f"內置引擎就緒（模型：{filename}）"
