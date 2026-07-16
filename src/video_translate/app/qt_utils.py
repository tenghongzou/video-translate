"""Qt 小工具（app 層共用）。"""

from __future__ import annotations


def disconnect_all(*signals) -> None:  # noqa: ANN002
    """斷開 signal 的所有連線；沒有任何連線時 Qt 會丟例外，一律容忍。"""
    for sig in signals:
        try:
            sig.disconnect()
        except (RuntimeError, TypeError):
            pass
