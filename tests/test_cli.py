"""CLI 進入點：參數映射、輸出路徑、退出碼（monkeypatch pipeline.run，不跑真管線）。"""

from __future__ import annotations

import sys

import pytest

from video_translate import __main__ as cli
from video_translate.core.types import JobCancelled


@pytest.fixture(autouse=True)
def _no_embedded_download(monkeypatch):
    monkeypatch.setattr(cli, "_ensure_embedded_model", lambda settings: None)


def _invoke(monkeypatch, argv: list[str], run_impl) -> None:
    monkeypatch.setattr(sys, "argv", ["video-translate", *argv])
    monkeypatch.setattr(cli.pipeline, "run", run_impl)
    cli.main()


def test_args_map_to_job_and_vtt_output(monkeypatch, tmp_path, capsys) -> None:
    captured: dict = {}

    def fake_run(job, settings, on_progress, should_cancel=None):  # noqa: ANN001, ANN202
        captured["job"] = job
        captured["settings"] = settings
        return job.output_path

    _invoke(
        monkeypatch,
        [
            str(tmp_path / "a.mp4"),
            "--format", "vtt",
            "--source", "ja",
            "--bilingual",
            "--whisper-model", "small",
        ],
        fake_run,
    )
    job = captured["job"]
    assert job.output_path == tmp_path / "a.zh-TW.vtt"  # vtt 在 CLI 層自組路徑
    assert job.source_lang == "ja"
    assert job.bilingual is True
    assert job.engine == "embedded"  # CLI 預設引擎
    assert captured["settings"].whisper_model == "small"
    assert "a.zh-TW.vtt" in capsys.readouterr().out  # 輸出路徑印到 stdout


def test_cancelled_exits_130(monkeypatch, tmp_path) -> None:
    def fake_run(job, settings, on_progress, should_cancel=None):  # noqa: ANN001, ANN202
        raise JobCancelled()

    with pytest.raises(SystemExit) as excinfo:
        _invoke(monkeypatch, [str(tmp_path / "a.mp4")], fake_run)
    assert excinfo.value.code == 130


def test_known_error_exits_1_with_human_message(monkeypatch, tmp_path, capsys) -> None:
    """已知例外（如引擎未就緒）→ 人話訊息＋exit 1，不噴 traceback。"""
    from video_translate.core.translator.base import TranslationError

    def fake_run(job, settings, on_progress, should_cancel=None):  # noqa: ANN001, ANN202
        raise TranslationError("找不到 Claude API key")

    with pytest.raises(SystemExit) as excinfo:
        _invoke(monkeypatch, [str(tmp_path / "a.mp4")], fake_run)
    assert excinfo.value.code == 1
    err = capsys.readouterr().err
    assert "處理失敗" in err
    assert "找不到 Claude API key" in err


def test_missing_video_exits_1(monkeypatch, tmp_path, capsys) -> None:
    def fake_run(job, settings, on_progress, should_cancel=None):  # noqa: ANN001, ANN202
        raise FileNotFoundError(f"找不到影片檔：{job.video_path}")

    with pytest.raises(SystemExit) as excinfo:
        _invoke(monkeypatch, [str(tmp_path / "nope.mp4")], fake_run)
    assert excinfo.value.code == 1
    assert "找不到影片檔" in capsys.readouterr().err


def test_progress_silent_when_stderr_redirected(monkeypatch, tmp_path, capsys) -> None:
    """stderr 非互動終端（重導向）→ 不灌單行覆寫進度，也沒有控制碼。"""

    def fake_run(job, settings, on_progress, should_cancel=None):  # noqa: ANN001, ANN202
        on_progress("translate", 1, 10, "字幕內容")
        return job.resolved_output_path()

    _invoke(monkeypatch, [str(tmp_path / "a.mp4")], fake_run)
    err = capsys.readouterr().err
    assert "\x1b" not in err  # 無 ANSI 控制碼
    assert "[translate]" not in err  # 非 tty 不輸出進度行


def test_cpu_flag_disables_embedded_gpu(monkeypatch, tmp_path) -> None:
    """預設 embedded_gpu=True；加上 --cpu 後設為 False。"""
    captured: list = []

    def fake_run(job, settings, on_progress, should_cancel=None):  # noqa: ANN001, ANN202
        captured.append(settings)
        return job.resolved_output_path()

    _invoke(monkeypatch, [str(tmp_path / "a.mp4")], fake_run)
    _invoke(monkeypatch, [str(tmp_path / "a.mp4"), "--cpu"], fake_run)

    assert captured[0].embedded_gpu is True
    assert captured[1].embedded_gpu is False


def test_cpu_flag_help_text() -> None:
    help_text = cli._build_parser().format_help()
    assert "--cpu" in help_text
    assert "內置引擎強制用 CPU（不使用 NVIDIA GPU）" in help_text
