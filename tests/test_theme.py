"""theme 模組單元測試：狀態色雙主題、卡片 QSS 變體、次要文字色。"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")
pytest.importorskip("qfluentwidgets")

import qfluentwidgets  # noqa: E402

from video_translate.app import theme  # noqa: E402


@pytest.fixture()
def light_theme(monkeypatch):
    monkeypatch.setattr(qfluentwidgets, "isDarkTheme", lambda: False)


@pytest.fixture()
def dark_theme(monkeypatch):
    monkeypatch.setattr(qfluentwidgets, "isDarkTheme", lambda: True)


def test_status_colors_backward_compat() -> None:
    """舊介面 STATUS_COLORS 必須存在且等於淺色那套（main_window 仍在用）。"""
    assert theme.STATUS_COLORS is theme.STATUS_COLORS_LIGHT
    assert set(theme.STATUS_COLORS_LIGHT) == set(theme.STATUS_COLORS_DARK)
    assert set(theme.STATUS_COLORS_LIGHT) == {"queued", "running", "done", "error", "cancelled"}


def test_status_color_follows_theme(light_theme) -> None:
    assert theme.status_color("error") == theme.STATUS_COLORS_LIGHT["error"]


def test_status_color_dark(dark_theme) -> None:
    assert theme.status_color("error") == theme.STATUS_COLORS_DARK["error"]


def test_status_color_unknown_falls_back_to_grey(light_theme) -> None:
    assert theme.status_color("no-such-status") == theme.STATUS_COLORS_LIGHT["queued"]


def test_job_row_qss_plain_status_uses_base(light_theme) -> None:
    for status in ("queued", "running", "cancelled"):
        assert theme.job_row_qss(status) == theme.JOB_ROW_QSS


def test_job_row_qss_error_done_have_accent_bar(light_theme) -> None:
    error_qss = theme.job_row_qss("error")
    assert f"border-left: 3px solid {theme.STATUS_COLORS_LIGHT['error']}" in error_qss
    assert "rgba(196, 43, 28, 0.05)" in error_qss

    done_qss = theme.job_row_qss("done")
    assert f"border-left: 3px solid {theme.STATUS_COLORS_LIGHT['done']}" in done_qss


def test_job_row_qss_dark_variant(dark_theme) -> None:
    error_qss = theme.job_row_qss("error")
    assert f"border-left: 3px solid {theme.STATUS_COLORS_DARK['error']}" in error_qss
    assert "rgba(255, 153, 164, 0.08)" in error_qss


def test_detail_text_color(light_theme) -> None:
    assert theme.detail_text_color("error") == theme.STATUS_COLORS_LIGHT["error"]
    assert theme.detail_text_color("running") == "#595959"


def test_detail_text_color_dark(dark_theme) -> None:
    assert theme.detail_text_color("error") == theme.STATUS_COLORS_DARK["error"]
    assert theme.detail_text_color("queued") == "#9E9E9E"
