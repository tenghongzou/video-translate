"""字階單元測試：六級定義、tabular figures、以及「字級只能從字階取用」的守門。

字階是全 app 唯一允許的六個字級（見 CONTEXT.md「字階」）。守門測試掃 app 層
原始碼，字階以外的裸數字字級／字重設定不得存在於 tokens 之外——先例是
theme 測試以 `not hasattr` 守住 STATUS_COLORS 的移除。
"""

from __future__ import annotations

import os
import re
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")

from PySide6.QtGui import QFont  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel  # noqa: E402

from video_translate.app import tokens  # noqa: E402

_TNUM = QFont.Tag("tnum")


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


# ---- 六級字階：值符合規格 ----


def test_six_levels_match_spec() -> None:
    """Title 20 Semibold／Headline 13 Semibold／Body 13／
    Callout 12 Semibold／Footnote 12／Caption 11。"""
    semibold = QFont.Weight.DemiBold
    normal = QFont.Weight.Normal
    assert (tokens.TITLE.size, tokens.TITLE.weight) == (20, semibold)
    assert (tokens.HEADLINE.size, tokens.HEADLINE.weight) == (13, semibold)
    assert (tokens.BODY.size, tokens.BODY.weight) == (13, normal)
    assert (tokens.CALLOUT.size, tokens.CALLOUT.weight) == (12, semibold)
    assert (tokens.FOOTNOTE.size, tokens.FOOTNOTE.weight) == (12, normal)
    assert (tokens.CAPTION.size, tokens.CAPTION.weight) == (11, normal)


def test_type_scale_is_exactly_six_levels() -> None:
    """字階嚴格六級——多宣告一級就是又冒出一個 magic number。

    直接掃 tokens 模組裡所有 TypeStyle，第七級藏不住。
    """
    declared = {
        name for name, value in vars(tokens).items() if isinstance(value, tokens.TypeStyle)
    }
    assert declared == {"TITLE", "HEADLINE", "BODY", "CALLOUT", "FOOTNOTE", "CAPTION"}


# ---- type_font / apply_type ----


def test_type_font_carries_size_and_weight(qapp) -> None:
    font = tokens.type_font(tokens.HEADLINE)
    assert font.pointSize() == 13
    assert font.weight() == QFont.Weight.DemiBold


def test_type_font_keeps_base_family(qapp) -> None:
    """字階只管字級與字重，字體家族沿用元件既有（系統）字體。"""
    base = QFont("Menlo")
    font = tokens.type_font(tokens.BODY, base)
    assert font.family() == "Menlo"


def test_type_font_tabular_opt_in(qapp) -> None:
    """等寬數字要明確要求；預設不套（一般文字不需要）。"""
    assert not tokens.type_font(tokens.BODY).isFeatureSet(_TNUM)
    assert tokens.type_font(tokens.BODY, tabular=True).isFeatureSet(_TNUM)


def test_apply_type_sets_widget_font(qapp) -> None:
    label = QLabel("x")
    tokens.apply_type(label, tokens.TITLE, tabular=True)
    assert label.font().pointSize() == 20
    assert label.font().weight() == QFont.Weight.DemiBold
    assert label.font().isFeatureSet(_TNUM)


# ---- 場景字級：規格點名的兩處歸級 ----


def test_drop_zone_title_is_title_level(qapp) -> None:
    """空投遞場景標題與其他場景標題同級（現役 16pt 歸入 Title）。"""
    from video_translate.app.drop_zone import DropZone

    zone = DropZone()
    assert zone._title_label.font().pointSize() == tokens.TITLE.size
    assert zone._title_label.font().weight() == tokens.TITLE.weight


def test_active_stage_file_name_is_headline(qapp) -> None:
    """檔名歸入 Headline（現役 15pt）。"""
    from video_translate.app.scenes import ActiveStage

    stage = ActiveStage()
    assert stage._name_label.font().pointSize() == tokens.HEADLINE.size
    assert stage._name_label.font().weight() == tokens.HEADLINE.weight


def test_done_stage_title_is_title_level(qapp) -> None:
    from video_translate.app.scenes import DoneStage

    stage = DoneStage()
    assert stage._title_label.font().pointSize() == tokens.TITLE.size


# ---- 等寬數字：進度數字、ETA、k/n 推進時版面不抖動 ----


def test_ring_progress_number_is_tabular(qapp) -> None:
    from video_translate.app import widgets

    ring = widgets.RingProgress()
    assert ring.font().isFeatureSet(_TNUM)
    assert ring.font().pointSize() == tokens.TITLE.size


def test_active_stage_progress_text_is_tabular(qapp) -> None:
    """階段文字帶 ETA、摘要帶批次 k/n——兩者都要等寬數字。"""
    from video_translate.app.scenes import ActiveStage

    stage = ActiveStage()
    assert stage._stage_label.font().isFeatureSet(_TNUM)
    assert stage._summary_label.font().isFeatureSet(_TNUM)


def test_job_row_progress_text_is_tabular(qapp) -> None:
    from pathlib import Path as _Path

    from video_translate.app.job_model import JobQueueModel
    from video_translate.app.queue_widgets import JobRowWidget
    from video_translate.core.types import Job

    model = JobQueueModel()
    model.add_jobs([Job(video_path=_Path("/tmp/a.mp4"))])
    row = JobRowWidget(model, 0)
    assert row._status_label.font().isFeatureSet(_TNUM)  # 「處理中 45%」
    assert row._stage_label.font().isFeatureSet(_TNUM)  # 「42/120 句 · 約剩 3 分鐘」


def test_tabular_figures_do_not_shift_layout(qapp) -> None:
    """等寬數字的驗收就是「同位數不同數字，寬度一致」。"""
    from PySide6.QtGui import QFontMetricsF

    metrics = QFontMetricsF(tokens.type_font(tokens.BODY, tabular=True))
    widths = {metrics.horizontalAdvance(f"{d}{d}%") for d in "0123456789"}
    assert len(widths) == 1, f"等寬數字仍有 {len(widths)} 種寬度：{sorted(widths)}"


# ---- 守門：app 層不得出現字階以外的裸字級／字重 ----

_APP_DIR = Path(tokens.__file__).parent

# setPointSize/setPixelSize/setWeight/setBold、QSS 的 font-size/font-weight
# 與 `font: 13pt ...` 簡寫、帶尺寸的 QFont(family, size) 建構——
# 一律只允許出現在 tokens.py
_NAKED_FONT_METRIC = re.compile(
    r"setPointSizeF?\s*\(|setPixelSize\s*\(|setWeight\s*\(|setBold\s*\(|"
    r"font-size\s*:|font-weight\s*:|font\s*:[^;\n]*\d|QFont\s*\([^)]*,\s*\d"
)


def test_no_naked_font_size_outside_tokens() -> None:
    offenders: list[str] = []
    # rglob：未來 app/ 長出子套件也逃不掉
    for path in sorted(_APP_DIR.rglob("*.py")):
        if path.name == "tokens.py":
            continue
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if _NAKED_FONT_METRIC.search(line):
                offenders.append(f"{path.name}:{lineno}: {line.strip()}")
    assert not offenders, "字級／字重只能經 tokens 字階取用：\n" + "\n".join(offenders)


def test_gate_actually_catches_a_naked_size() -> None:
    """守門正則本身的自我測試——別讓一個永遠綠燈的空守門矇混過關。"""
    assert _NAKED_FONT_METRIC.search("font.setPointSize(15)")
    assert _NAKED_FONT_METRIC.search("font.setBold(True)")
    assert _NAKED_FONT_METRIC.search('label.setStyleSheet("font-weight: bold;")')
    assert _NAKED_FONT_METRIC.search('setStyleSheet("font: 13pt \'PingFang TC\';")')
    assert _NAKED_FONT_METRIC.search('QFont("Menlo", 12)')
    assert not _NAKED_FONT_METRIC.search("tokens.apply_type(label, tokens.TITLE)")
    assert not _NAKED_FONT_METRIC.search('label.setStyleSheet("color: #FFF;")')
