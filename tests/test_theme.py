"""theme/tokens 模組單元測試：狀態色雙主題、卡片 QSS 變體、WCAG 對比驗收。"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")

from video_translate.app import theme, tokens  # noqa: E402


@pytest.fixture()
def light_theme(monkeypatch):
    monkeypatch.setattr(tokens, "is_dark", lambda: False)


@pytest.fixture()
def dark_theme(monkeypatch):
    monkeypatch.setattr(tokens, "is_dark", lambda: True)


def test_status_color_maps_complete() -> None:
    """深淺兩套狀態色鍵集一致且涵蓋全部狀態。
    （舊別名 STATUS_COLORS 已移除——深色模式下讀它必然拿到錯色）"""
    assert not hasattr(theme, "STATUS_COLORS")
    assert set(theme.STATUS_COLORS_LIGHT) == set(theme.STATUS_COLORS_DARK)
    assert set(theme.STATUS_COLORS_LIGHT) == {"queued", "running", "done", "error", "cancelled"}


def test_status_color_follows_theme(light_theme) -> None:
    assert theme.status_color("error") == theme.STATUS_COLORS_LIGHT["error"]


def test_status_color_dark(dark_theme) -> None:
    assert theme.status_color("error") == theme.STATUS_COLORS_DARK["error"]


def test_status_color_unknown_falls_back_to_grey(light_theme) -> None:
    assert theme.status_color("no-such-status") == theme.STATUS_COLORS_LIGHT["queued"]


def test_job_row_qss_plain_status_uses_surface(light_theme) -> None:
    for status in ("queued", "running", "cancelled"):
        assert theme.job_row_qss(status) == theme.surface_card_qss("jobRow")


def test_job_row_qss_error_done_have_accent_bar(light_theme) -> None:
    error_qss = theme.job_row_qss("error")
    assert f"border-left: 3px solid {theme.STATUS_COLORS_LIGHT['error']}" in error_qss
    assert "rgba(196, 43, 28, 0.05)" in error_qss  # 微染背景由狀態色算出（淺色 5%）

    done_qss = theme.job_row_qss("done")
    assert f"border-left: 3px solid {theme.STATUS_COLORS_LIGHT['done']}" in done_qss


def test_job_row_qss_dark_variant(dark_theme) -> None:
    error_qss = theme.job_row_qss("error")
    assert f"border-left: 3px solid {theme.STATUS_COLORS_DARK['error']}" in error_qss
    assert "rgba(255, 115, 105, 0.08)" in error_qss  # 深色 8%


def test_detail_text_color(light_theme) -> None:
    assert theme.detail_text_color("error") == theme.STATUS_COLORS_LIGHT["error"]
    assert theme.detail_text_color("running") == "#595959"


def test_detail_text_color_dark(dark_theme) -> None:
    assert theme.detail_text_color("error") == theme.STATUS_COLORS_DARK["error"]
    assert theme.detail_text_color("queued") == "#9E9E9E"


# ---- WCAG 對比驗收：色票改版不得退步（上一輪審查的驗收基準）----


def _luminance(hexcolor: str) -> float:
    r, g, b = (int(hexcolor[i : i + 2], 16) / 255 for i in (1, 3, 5))

    def f(c: float) -> float:
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b)


def _contrast(fg: str, bg: str) -> float:
    hi, lo = sorted([_luminance(fg), _luminance(bg)], reverse=True)
    return (hi + 0.05) / (lo + 0.05)


# 文字色 token：對 surface（卡片）與 window（視窗底）都必須 ≥ 4.5:1
_TEXT_TOKENS = [
    "text-primary",
    "text-secondary",
    "accent",
    "status-running",
    "status-done",
    "status-error",
    "status-warning",
    "status-queued",
]


@pytest.mark.parametrize("token", _TEXT_TOKENS)
def test_light_palette_contrast_aa(token: str) -> None:
    palette = tokens._LIGHT
    for bg in ("bg-surface", "bg-window"):
        ratio = _contrast(palette[token], palette[bg])
        assert ratio >= 4.5, f"{token} 對 {bg} 僅 {ratio:.2f}:1"


@pytest.mark.parametrize("token", _TEXT_TOKENS)
def test_dark_palette_contrast_aa(token: str) -> None:
    palette = tokens._DARK
    for bg in ("bg-surface", "bg-window"):
        ratio = _contrast(palette[token], palette[bg])
        assert ratio >= 4.5, f"{token} 對 {bg} 僅 {ratio:.2f}:1"


def test_no_word_wrap_in_queue_rows() -> None:
    """佇列列（queue_widgets）禁止 setWordWrap：列在 widgetResizable 的
    QScrollArea 裡，換行 label 讓列高隨寬度回饋，垂直捲軸出現/消失改變
    內容寬度時會寬→高→捲軸無窮振盪，同步重排直接堆疊溢位
    （Qt6Gui 0xC00000FD；crash dump 實證，起動與開跑時都炸過）。
    長訊息一律單行省略＋tooltip。"""
    from pathlib import Path

    src = (
        Path(__file__).resolve().parents[1]
        / "src" / "video_translate" / "app" / "queue_widgets.py"
    )
    offenders = [
        f"queue_widgets.py:{lineno}"
        for lineno, line in enumerate(
            src.read_text(encoding="utf-8").splitlines(), start=1
        )
        if "setWordWrap(" in line
    ]
    assert not offenders, offenders
