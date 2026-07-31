"""測試共用工具：等動效跑完。

動效全域 ≤250ms（見 CONTEXT.md「動效」），但 offscreen 測試裡動畫仍由
事件迴圈驅動——斷言終態前得先把迴圈轉到收斂。用「轉到條件成立」而非
固定睡眠：條件成立即返回（快），逾時則報出等的是什麼（好除錯）。
"""

from __future__ import annotations

import os
import time
from typing import Callable

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest


@pytest.fixture(scope="session")
def qapp():
    """全測試共用一個 QApplication（Qt 本來就只允許一個）。"""
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def spin_for(qapp, seconds: float) -> None:
    """轉滿一段時間——用於證明「某件事不該發生」（動畫沒被觸發）。

    這種斷言不能用 spin_until：一個永遠成立的述詞會立刻返回，
    分不出「沒有動畫」與「動畫還沒跑第一格」。
    """
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.005)


def spin_until(
    qapp, predicate: Callable[[], bool], *, timeout: float = 2.0, what: str = "動效收斂"
) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError(f"等不到{what}（逾時 {timeout}s）")
        qapp.processEvents()
        time.sleep(0.005)
    qapp.processEvents()
