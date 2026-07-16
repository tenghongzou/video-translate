"""燒錄字幕模組測試（monkeypatch 假 ffmpeg，不實際轉檔）。"""

from __future__ import annotations

import io
from pathlib import Path
from types import SimpleNamespace

import pytest

from video_translate.core import burn
from video_translate.core.audio import FfmpegNotFoundError
from video_translate.core.burn import _escape_filter_path, burn_skip_reason, burn_subtitles


# ---- 路徑跳脫（兩層：filter 選項值 → filtergraph）----


def test_escape_plain_path_unchanged():
    assert _escape_filter_path("/a/b.srt") == "/a/b.srt"


def test_escape_colon():
    assert _escape_filter_path("/a/b:c.srt") == r"/a/b\\:c.srt"


def test_escape_single_quote():
    assert _escape_filter_path("/a/it's.srt") == r"/a/it\\\'s.srt"


def test_escape_comma():
    assert _escape_filter_path("/a/x,y.srt") == r"/a/x\,y.srt"


def test_escape_brackets_and_semicolon():
    assert _escape_filter_path("/a/[x];y.srt") == r"/a/\[x\]\;y.srt"


def test_escape_backslash():
    # \ → 選項值層 \\ → filtergraph 層 \\\\
    assert _escape_filter_path("a\\b") == "a\\\\\\\\b"


def test_escape_mixed():
    assert _escape_filter_path("a:b,'c'") == r"a\\:b\,\\\'c\\\'"


# ---- vtt 略過判斷（純函式）----


def test_skip_reason_srt_is_none():
    assert burn_skip_reason(Path("/v/movie.zh-TW.srt")) is None


def test_skip_reason_vtt_returns_message():
    reason = burn_skip_reason(Path("/v/movie.zh-TW.vtt"))
    assert reason is not None
    assert "略過" in reason


# ---- burn_subtitles：命令組裝與進度（假 ffmpeg）----


def _install_fake_popen(monkeypatch, captured: dict, *, stdout_text: str = "", returncode: int = 0):
    def fake_popen(cmd, **kwargs):
        captured["cmd"] = cmd
        return SimpleNamespace(
            stdout=io.StringIO(stdout_text),
            stderr=io.StringIO("boom" if returncode else ""),
            wait=lambda: returncode,
        )

    monkeypatch.setattr(burn.subprocess, "Popen", fake_popen)


def test_burn_command_assembly_macos(monkeypatch, tmp_path):
    captured: dict = {}
    monkeypatch.setattr(burn, "find_burn_ffmpeg", lambda: "/fake/ffmpeg")
    monkeypatch.setattr(burn, "_probe_duration", lambda _: 10.0)
    monkeypatch.setattr(burn.sys, "platform", "darwin")
    _install_fake_popen(monkeypatch, captured)

    video = tmp_path / "movie.mp4"
    srt = tmp_path / "movie.zh-TW.srt"
    out = tmp_path / "movie.zh-TW.mp4"
    result = burn_subtitles(video, srt, out)

    cmd = captured["cmd"]
    assert result == out
    assert cmd[0] == "/fake/ffmpeg"
    assert "-y" in cmd
    assert cmd[cmd.index("-i") + 1] == str(video)
    vf = cmd[cmd.index("-vf") + 1]
    assert vf.startswith("subtitles=")
    assert _escape_filter_path(str(srt)) in vf
    assert "force_style='FontName=PingFang TC'" in vf
    assert cmd[cmd.index("-c:a") + 1] == "copy"
    assert cmd[cmd.index("-progress") + 1] == "pipe:1"
    assert cmd[-1] == str(out)


def test_burn_no_fontname_on_non_macos(monkeypatch, tmp_path):
    captured: dict = {}
    monkeypatch.setattr(burn, "find_burn_ffmpeg", lambda: "/fake/ffmpeg")
    monkeypatch.setattr(burn, "_probe_duration", lambda _: 10.0)
    monkeypatch.setattr(burn.sys, "platform", "linux")
    _install_fake_popen(monkeypatch, captured)

    srt = tmp_path / "movie.zh-TW.srt"
    burn_subtitles(tmp_path / "movie.mp4", srt, tmp_path / "out.mp4")

    vf = captured["cmd"][captured["cmd"].index("-vf") + 1]
    assert vf == f"subtitles={_escape_filter_path(str(srt))}"
    assert "force_style" not in vf


def test_burn_reports_progress_from_out_time_us(monkeypatch, tmp_path):
    captured: dict = {}
    monkeypatch.setattr(burn, "find_burn_ffmpeg", lambda: "/fake/ffmpeg")
    monkeypatch.setattr(burn, "_probe_duration", lambda _: 10.0)
    stdout_text = (
        "frame=1\n"
        "out_time_us=1500000\n"
        "out_time_us=N/A\n"  # 解析失敗要容忍
        "out_time_us=99000000\n"  # 超過總長要夾住
        "progress=end\n"
    )
    _install_fake_popen(monkeypatch, captured, stdout_text=stdout_text)

    calls: list[tuple] = []
    burn_subtitles(
        tmp_path / "movie.mp4",
        tmp_path / "movie.zh-TW.srt",
        tmp_path / "out.mp4",
        on_progress=lambda *args: calls.append(args),
    )
    assert calls == [("burn", 1, 10, ""), ("burn", 10, 10, "")]


def test_burn_cancel_terminates_and_removes_partial_output(monkeypatch, tmp_path):
    """燒錄途中取消：terminate ffmpeg、刪半成品、丟 JobCancelled。"""
    from video_translate.core.types import JobCancelled

    terminated: list[bool] = []
    monkeypatch.setattr(burn, "find_burn_ffmpeg", lambda: "/fake/ffmpeg")
    monkeypatch.setattr(burn, "_probe_duration", lambda _: 10.0)

    out = tmp_path / "out.mp4"
    out.write_bytes(b"partial")  # 模擬 ffmpeg 已寫出的半成品

    def fake_popen(cmd, **kwargs):
        return SimpleNamespace(
            stdout=io.StringIO("out_time_us=1500000\nout_time_us=3000000\n"),
            stderr=io.StringIO(""),
            wait=lambda: 255,
            terminate=lambda: terminated.append(True),
        )

    monkeypatch.setattr(burn.subprocess, "Popen", fake_popen)

    cancel_flags = iter([False, True])  # 第一個進度事件不取消、第二個取消
    with pytest.raises(JobCancelled):
        burn_subtitles(
            tmp_path / "movie.mp4",
            tmp_path / "movie.zh-TW.srt",
            out,
            should_cancel=lambda: next(cancel_flags),
        )
    assert terminated == [True]
    assert not out.exists()


def test_burn_drains_large_stderr_without_deadlock(monkeypatch, tmp_path):
    """stderr 大量輸出時要能邊跑邊消化（迴歸：等 stdout EOF 才讀會死鎖）。"""
    monkeypatch.setattr(burn, "find_burn_ffmpeg", lambda: "/fake/ffmpeg")
    monkeypatch.setattr(burn, "_probe_duration", lambda _: 10.0)

    noise = "".join(f"warning line {i}\n" for i in range(1000)) + "final error\n"

    def fake_popen(cmd, **kwargs):
        return SimpleNamespace(
            stdout=io.StringIO("progress=end\n"),
            stderr=io.StringIO(noise),
            wait=lambda: 1,
        )

    monkeypatch.setattr(burn.subprocess, "Popen", fake_popen)
    # 只保留 stderr 尾段：報錯訊息含最後一行、不含最早的行
    with pytest.raises(RuntimeError, match="final error"):
        burn_subtitles(tmp_path / "a.mp4", tmp_path / "a.srt", tmp_path / "o.mp4")


def test_burn_raises_on_ffmpeg_failure(monkeypatch, tmp_path):
    monkeypatch.setattr(burn, "find_burn_ffmpeg", lambda: "/fake/ffmpeg")
    monkeypatch.setattr(burn, "_probe_duration", lambda _: 10.0)
    _install_fake_popen(monkeypatch, {}, returncode=1)

    with pytest.raises(RuntimeError, match="boom"):
        burn_subtitles(tmp_path / "a.mp4", tmp_path / "a.srt", tmp_path / "o.mp4")


def test_burn_raises_when_ffmpeg_missing(monkeypatch, tmp_path):
    monkeypatch.setattr(burn, "find_ffmpeg", lambda: None)
    monkeypatch.setattr(burn, "_FFMPEG_FULL_CANDIDATES", ())
    monkeypatch.setattr(burn, "_burn_ffmpeg_cache", None)
    with pytest.raises(FfmpegNotFoundError):
        burn_subtitles(tmp_path / "a.mp4", tmp_path / "a.srt", tmp_path / "o.mp4")


def test_burn_raises_when_ffmpeg_lacks_libass(monkeypatch, tmp_path):
    """PATH 上有 ffmpeg 但沒有 subtitles filter（Homebrew 精簡版）→ 明確報錯。"""
    monkeypatch.setattr(burn, "find_ffmpeg", lambda: "/fake/slim-ffmpeg")
    monkeypatch.setattr(burn, "_supports_subtitles", lambda _binary: False)
    monkeypatch.setattr(burn, "_FFMPEG_FULL_CANDIDATES", ())
    monkeypatch.setattr(burn, "_burn_ffmpeg_cache", None)
    with pytest.raises(FfmpegNotFoundError, match="libass"):
        burn.find_burn_ffmpeg()


def test_find_burn_ffmpeg_prefers_capable_candidate(monkeypatch):
    """精簡版排前面時要跳過它，選到有 libass 的候選。"""
    monkeypatch.setattr(burn, "find_ffmpeg", lambda: "/fake/slim-ffmpeg")
    monkeypatch.setattr(burn, "_supports_subtitles", lambda b: b == "/fake/full/ffmpeg")
    monkeypatch.setattr(burn, "_FFMPEG_FULL_CANDIDATES", ("/fake/full/ffmpeg",))
    monkeypatch.setattr(burn.Path, "exists", lambda self: self.as_posix() == "/fake/full/ffmpeg")
    monkeypatch.setattr(burn, "_burn_ffmpeg_cache", None)
    assert burn.find_burn_ffmpeg() == "/fake/full/ffmpeg"
