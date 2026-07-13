"""asr 純函式測試（不載入 whisper 模型）。"""

from video_translate.core.asr import _CHUNK_SECONDS, _SAMPLE_RATE, chunk_offsets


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
