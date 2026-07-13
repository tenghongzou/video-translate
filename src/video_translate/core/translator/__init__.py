"""翻譯引擎套件：factory 與介面 re-export。"""

from __future__ import annotations

from ..types import EngineSettings
from .base import TranslationEngine, TranslationError

__all__ = ["TranslationEngine", "TranslationError", "create_engine"]


def create_engine(name: str, settings: EngineSettings) -> TranslationEngine:
    """依名稱建立引擎："local" | "claude"，未知名稱 raise ValueError。"""
    if name == "local":
        from .local import LocalEngine

        return LocalEngine(settings)
    if name == "claude":
        from .claude import ClaudeEngine

        return ClaudeEngine(settings)
    if name == "claude-cli":
        from .claude_cli import ClaudeCliEngine

        return ClaudeCliEngine(settings)
    raise ValueError(f"未知的翻譯引擎：{name!r}（可用：local、claude、claude-cli）")
