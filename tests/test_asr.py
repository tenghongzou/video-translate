"""asr 純函式與解碼防護測試（不載入 whisper 模型）。"""

import wave

import pytest

from video_translate.core import asr
from video_translate.core.asr import (
    _CHUNK_SECONDS,
    _SAMPLE_RATE,
    chunk_offsets,
    decode_media,
    is_whisper_cached,
)


def test_chunk_offsets_short_audio_single_chunk():
    assert chunk_offsets(_SAMPLE_RATE * 30) == [0]


def test_chunk_offsets_exact_multiple():
    total = _CHUNK_SECONDS * _SAMPLE_RATE * 2
    assert chunk_offsets(total) == [0, _CHUNK_SECONDS * _SAMPLE_RATE]


def test_chunk_offsets_remainder_gets_own_chunk():
    total = _CHUNK_SECONDS * _SAMPLE_RATE + 1
    assert chunk_offsets(total) == [0, _CHUNK_SECONDS * _SAMPLE_RATE]


def test_chunk_offsets_empty():
    assert chunk_offsets(0) == []


def test_transcribe_cancelled_before_model_load(tmp_path, monkeypatch):
    """已取消的工作不得開始載模型（載入無法中斷，關窗收尾就靠這裡快跑）。"""
    from video_translate.core.types import EngineSettings, JobCancelled

    monkeypatch.setattr(
        asr, "_resolve_model", lambda *a: pytest.fail("已取消仍嘗試解析/載入模型")
    )
    with pytest.raises(JobCancelled):
        asr.transcribe(
            tmp_path / "x.mp4",
            "ja",
            EngineSettings(),
            lambda *a: None,
            should_cancel=lambda: True,
        )


class TestDecodeMedia:
    def test_valid_wav_decodes(self, tmp_path):
        path = tmp_path / "tone.wav"
        with wave.open(str(path), "wb") as f:
            f.setnchannels(1)
            f.setsampwidth(2)
            f.setframerate(16000)
            f.writeframes(b"\x00\x01" * 16000)  # 1 秒
        audio = decode_media(path)
        assert len(audio) == 16000

    def test_video_without_audio_track_clear_error(self, tmp_path):
        """沒有音軌的影片（如未開麥克風的螢幕錄影）要給人話錯誤，
        不能讓 decode_audio 的 IndexError（tuple index out of range）外洩。"""
        av = pytest.importorskip("av")

        path = tmp_path / "silent.mp4"
        with av.open(str(path), "w") as container:
            stream = container.add_stream("mpeg4", rate=10)
            stream.width, stream.height = 64, 64
            frame = av.VideoFrame(64, 64, "yuv420p")
            for packet in stream.encode(frame):
                container.mux(packet)
            for packet in stream.encode():
                container.mux(packet)

        with pytest.raises(RuntimeError, match="沒有音軌"):
            decode_media(path)

    def test_unreadable_file_clear_error(self, tmp_path):
        path = tmp_path / "not_media.mp4"
        path.write_text("這不是影片")
        with pytest.raises(RuntimeError, match="無法開啟影音檔"):
            decode_media(path)


class TestIsWhisperCached:
    """whisper 快取偵測：決定 UI 顯示「載入模型」還是「首次下載」文案。"""

    @pytest.fixture(autouse=True)
    def _tmp_model_dir(self, tmp_path, monkeypatch):
        from video_translate.core import model_store

        monkeypatch.setattr(asr, "_model_dir", lambda: str(tmp_path))
        # 自管目錄也導向 tmp：測試機真的下載過模型不得影響結果
        monkeypatch.setattr(
            model_store, "whisper_dir", lambda name: tmp_path / "whisper" / name
        )
        return tmp_path

    def test_false_when_dir_missing(self):
        assert is_whisper_cached("large-v3") is False

    def test_true_when_model_store_complete(self, _tmp_model_dir):
        """model_store 自管目錄的 .complete 標記也算已快取。"""
        dest = _tmp_model_dir / "whisper" / "large-v3"
        dest.mkdir(parents=True)
        (dest / ".complete").touch()
        assert is_whisper_cached("large-v3") is True

    def test_false_when_dir_empty(self, _tmp_model_dir):
        (_tmp_model_dir / "models--Systran--faster-whisper-large-v3").mkdir()
        assert is_whisper_cached("large-v3") is False

    def test_true_when_snapshot_present(self, _tmp_model_dir):
        repo = _tmp_model_dir / "models--Systran--faster-whisper-large-v3"
        (repo / "snapshots" / "abc123").mkdir(parents=True)
        assert is_whisper_cached("large-v3") is True

    def test_full_repo_id_maps_to_hf_cache_layout(self, _tmp_model_dir):
        """model_name 含 "/" 視為完整 repo id：models--{org}--{name}。"""
        repo = _tmp_model_dir / "models--myorg--my-whisper"
        (repo / "snapshots").mkdir(parents=True)
        assert is_whisper_cached("myorg/my-whisper") is True
        assert is_whisper_cached("otherorg/my-whisper") is False
