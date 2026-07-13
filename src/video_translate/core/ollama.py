"""Ollama 原生 API 輔助：偵測伺服器、查模型、拉取模型（含串流進度）。

自動 pull 只對 Ollama 做——LM Studio / llama.cpp server 沒有 /api/pull，
因此先以 /api/version 是否回應來辨識 Ollama。
"""

from __future__ import annotations

import json
from collections.abc import Callable

import httpx

_CONNECT_TIMEOUT = 3.0
_PULL_READ_TIMEOUT = 600.0  # pull 串流兩個 chunk 之間的逾時


class OllamaError(RuntimeError):
    """Ollama API 錯誤（含 pull 失敗）。"""


class PullCancelled(Exception):
    """模型下載被取消。"""


def api_root(base_url: str) -> str:
    """OpenAI-compatible base_url（…/v1）→ Ollama 原生 API root。"""
    return base_url.rstrip("/").removesuffix("/v1")


def _get_json(url: str, transport: httpx.BaseTransport | None = None) -> dict:
    with httpx.Client(timeout=_CONNECT_TIMEOUT, transport=transport) as client:
        resp = client.get(url)
        resp.raise_for_status()
        return resp.json()


def is_ollama(base_url: str, transport: httpx.BaseTransport | None = None) -> bool:
    """endpoint 是否為運作中的 Ollama（其他本地引擎沒有 /api/version）。"""
    try:
        return "version" in _get_json(f"{api_root(base_url)}/api/version", transport)
    except (httpx.HTTPError, ValueError):
        return False


def has_model(base_url: str, model: str, transport: httpx.BaseTransport | None = None) -> bool:
    """模型是否已在本機（/api/tags）。"""
    try:
        data = _get_json(f"{api_root(base_url)}/api/tags", transport)
    except (httpx.HTTPError, ValueError):
        return False
    return any(_matches(m.get("name", ""), model) for m in data.get("models", []))


def _matches(name: str, wanted: str) -> bool:
    # 未指定 tag 時「hunyuan-mt」要能對到「hunyuan-mt:latest」；有 tag 則精確比對
    return name == wanted or (":" not in wanted and name.split(":")[0] == wanted)


def format_progress(status: str, completed: int | None, total: int | None) -> str:
    """pull 進度事件 → 給狀態列的人類可讀文字。"""
    if completed is not None and total:
        pct = completed * 100 // total
        return f"{status} {pct}%（{_size(completed)} / {_size(total)}）"
    return status


def _size(n: int) -> str:
    if n >= 1 << 30:
        return f"{n / (1 << 30):.1f} GB"
    return f"{n / (1 << 20):.0f} MB"


def pull_model(
    base_url: str,
    model: str,
    on_progress: Callable[[str, int | None, int | None], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
    transport: httpx.BaseTransport | None = None,
) -> None:
    """POST /api/pull 下載模型並串流進度。

    失敗丟 OllamaError；should_cancel 回 True 時丟 PullCancelled
    （取消檢查在進度事件之間，網路停滯時最長等到 read timeout）。
    """
    timeout = httpx.Timeout(_CONNECT_TIMEOUT, read=_PULL_READ_TIMEOUT)
    try:
        with httpx.Client(timeout=timeout, transport=transport) as client:
            with client.stream(
                "POST", f"{api_root(base_url)}/api/pull", json={"model": model}
            ) as resp:
                resp.raise_for_status()
                for line in resp.iter_lines():
                    if should_cancel is not None and should_cancel():
                        raise PullCancelled()
                    if not line.strip():
                        continue
                    try:
                        data = json.loads(line)
                    except ValueError:
                        continue
                    if "error" in data:
                        raise OllamaError(str(data["error"]))
                    if on_progress is not None:
                        on_progress(
                            data.get("status", ""), data.get("completed"), data.get("total")
                        )
    except httpx.HTTPError as exc:
        raise OllamaError(f"下載模型 {model} 失敗：{exc}") from exc
