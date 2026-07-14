"""asr 純函式與解碼防護測試（不載入 whisper 模型）。"""

import wave

import pytest

from video_translate.core.asr import _CHUNK_SECONDS, _SAMPLE_RATE, chunk_offsets, decode_media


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
