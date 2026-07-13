"""翻譯引擎套件：factory 與介面 re-export。"""

from __future__ import annotations

from ..types import EngineSettings
from .base import TranslationEngine, TranslationError

__all__ = ["TranslationEngine", "TranslationError", "create_engine"]


def create_engine(name: str, settings: EngineSettings) -> TranslationEngine:
    """依名稱建立引擎："local" | "claude" | "claude-cli"，未知名稱 raise ValueError。

    Claude 系引擎自動掛本地引擎當備援：沒翻出來的句子（拒譯等）補翻，
    本地引擎不可用時行為與未掛備援相同。
    """
    if name == "local":
        from .local import LocalEngine

        return LocalEngine(settings)
    if name == "claude":
        from .claude import ClaudeEngine

        return _with_local_fallback(ClaudeEngine(settings), settings)
    if name == "claude-cli":
        from .claude_cli import ClaudeCliEngine

        return _with_local_fallback(ClaudeCliEngine(settings), settings)
    raise ValueError(f"未知的翻譯引擎：{name!r}（可用：local、claude、claude-cli）")


def _with_local_fallback(primary: TranslationEngine, settings: EngineSettings) -> TranslationEngine:
    from .fallback import FallbackEngine
    from .local import LocalEngine

    return FallbackEngine(primary, LocalEngine(settings))
