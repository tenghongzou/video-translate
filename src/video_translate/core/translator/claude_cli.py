"""Claude CLI 引擎：透過本機 `claude -p`（print 模式）翻譯，不需 ANTHROPIC_API_KEY。

適合已安裝 Claude Code（訂閱制）的使用者；品質同 Claude 模型，走訂閱額度。
"""

from __future__ import annotations

import re
import shutil
import subprocess

from ..types import EngineSettings
from .base import TranslationEngine, TranslationError

_NUMBERED = re.compile(r"^\s*(\d+)[.、]\s*(.+)$", re.MULTILINE)

_RULES = (
    "你是專業影視字幕翻譯師。把以下編號字幕逐句翻成臺灣正體中文（zh-TW），"
    "嚴禁簡體字與中國大陸用語（例：视频→影片、软件→軟體、信息→資訊、通过→透過），"
    "每句不超過18個全形字，保持原文語氣。"
    "只輸出編號與譯文（格式：`1. 譯文`），行數必須與輸入相同，不得輸出任何其他文字。"
)


def build_prompt(
    lines: list[str],
    source_lang: str,
    context: str = "",
    glossary: dict[str, str] | None = None,
) -> str:
    numbered = "\n".join(f"{i}. {line}" for i, line in enumerate(lines, 1))
    parts = [_RULES]
    if glossary:
        terms = "\n".join(f"- {src} → {dst}" for src, dst in glossary.items())
        parts.append(f"術語表（必須遵守）：\n{terms}")
    if context:
        parts.append(f"前文脈絡：\n{context}")
    parts.append(f"原文（{source_lang}）：\n{numbered}")
    return "\n\n".join(parts)


def parse_numbered(output: str, lines: list[str]) -> list[str]:
    """解析編號譯文；缺漏編號以原文 fallback，保證回傳行數與輸入相等。"""
    found = {int(m.group(1)): m.group(2).strip() for m in _NUMBERED.finditer(output)}
    return [found.get(i, lines[i - 1]) for i in range(1, len(lines) + 1)]


class ClaudeCliEngine(TranslationEngine):
    name = "claude-cli"
    # 每批一個獨立子行程，並發安全；訂閱制有速率上限，保守開 2
    chunk_concurrency = 2

    def __init__(self, settings: EngineSettings) -> None:
        self._model = settings.claude_cli_model

    def translate_chunk(
        self,
        lines: list[str],
        *,
        source_lang: str,
        context: str = "",
        glossary: dict[str, str] | None = None,
    ) -> list[str]:
        prompt = build_prompt(lines, source_lang, context, glossary)
        # Windows 上 npm 裝的是 claude.cmd shim：which 找得到，但 CreateProcess
        # 不替裸名解析 .cmd，必須以完整路徑執行，否則健檢通過、執行卻報找不到
        cli = shutil.which("claude")
        if cli is None:
            raise TranslationError("找不到 claude CLI，請先安裝 Claude Code 或改用其他引擎")
        try:
            result = subprocess.run(
                [cli, "-p", "--model", self._model],
                # prompt 走 stdin：字幕文字屬半不可信輸入，不能進 .cmd 的參數解析；
                # 也避開行程列表曝露與 Windows 32KB 命令列上限
                input=prompt,
                capture_output=True,
                text=True,
                # Windows 預設 locale 編碼（如 cp950）解不了 CLI 的 UTF-8 輸出
                encoding="utf-8",
                errors="replace",
                timeout=600,
            )
        except FileNotFoundError as exc:
            raise TranslationError(
                "找不到 claude CLI，請先安裝 Claude Code 或改用其他引擎"
            ) from exc
        except subprocess.TimeoutExpired as exc:
            raise TranslationError("claude CLI 逾時（600 秒）") from exc
        if result.returncode != 0:
            raise TranslationError(f"claude CLI 執行失敗：{result.stderr.strip()[:300]}")
        return parse_numbered(result.stdout, lines)

    def health_check(self) -> tuple[bool, str]:
        if shutil.which("claude") is None:
            return False, "找不到 claude CLI，請先安裝 Claude Code"
        return True, f"claude CLI 就緒（model={self._model}）"
