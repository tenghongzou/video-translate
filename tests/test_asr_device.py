"""asr.load_whisper_model：CUDA 函式庫缺失時退回 CPU；GPU 元件目錄登記為 DLL 搜尋路徑。"""

from __future__ import annotations

import sys
import types

import pytest

from video_translate.core import asr, gpu_runtime


class _FakeModel:
    """模仿 faster_whisper.WhisperModel：model.device 與 transcribe（generator）。"""

    instances: list[_FakeModel] = []
    fail_on_cuda: Exception | None = None

    def __init__(self, ref, device="auto", compute_type="auto", download_root=None):  # noqa: ANN001
        self.ref = ref
        self.requested = device
        self.model = types.SimpleNamespace(device="cuda" if device == "auto" else device)
        _FakeModel.instances.append(self)

    def transcribe(self, audio, **kwargs):  # noqa: ANN001
        def gen():
            if self.model.device == "cuda" and _FakeModel.fail_on_cuda is not None:
                raise _FakeModel.fail_on_cuda
            yield from ()

        return gen(), None


@pytest.fixture(autouse=True)
def _fake_whisper(monkeypatch):
    _FakeModel.instances = []
    _FakeModel.fail_on_cuda = None
    monkeypatch.setitem(sys.modules, "faster_whisper", types.SimpleNamespace(WhisperModel=_FakeModel))
    monkeypatch.setattr(asr, "_register_cuda_dlls", lambda: None)


def test_keeps_gpu_when_cuda_works():
    model = asr.load_whisper_model("large-v3")
    assert model.model.device == "cuda"
    assert len(_FakeModel.instances) == 1


def test_falls_back_to_cpu_when_cublas_missing():
    _FakeModel.fail_on_cuda = RuntimeError("Library cublas64_12.dll is not found or cannot be loaded")
    messages: list[str] = []
    model = asr.load_whisper_model("large-v3", lambda stage, d, t, msg: messages.append(msg))
    assert model.model.device == "cpu"
    assert [m.requested for m in _FakeModel.instances] == ["auto", "cpu"]
    assert any("改用 CPU" in m for m in messages)


def test_unrelated_runtime_error_is_not_swallowed():
    _FakeModel.fail_on_cuda = RuntimeError("model file corrupted")
    with pytest.raises(RuntimeError, match="corrupted"):
        asr.load_whisper_model("large-v3")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows DLL 預載")
def test_preloads_runtime_cublas_by_full_path_when_system_lacks_it(monkeypatch, tmp_path):
    import ctypes

    monkeypatch.undo()  # 取消 autouse 對 _register_cuda_dlls 的替換
    for name in asr._CUDA_PRELOAD:
        (tmp_path / name).write_bytes(b"")
    loaded: list[str] = []

    def fake_windll(name):  # noqa: ANN001
        if name == asr._CUDA_PRELOAD[-1]:
            raise OSError("not found")  # 系統解析不到（沒裝 Toolkit）
        loaded.append(name)
        return object()

    monkeypatch.setattr(ctypes, "WinDLL", fake_windll)
    monkeypatch.setattr(asr, "_cuda_dlls", None)
    monkeypatch.setattr(gpu_runtime, "has_runtime", lambda: True)
    monkeypatch.setattr(gpu_runtime, "runtime_dir", lambda: tmp_path)
    asr._register_cuda_dlls()
    asr._register_cuda_dlls()  # 第二次不重複載入
    assert loaded == [str(tmp_path / n) for n in asr._CUDA_PRELOAD]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows DLL 預載")
def test_does_not_preload_when_system_already_resolves_cublas(monkeypatch, tmp_path):
    import ctypes

    monkeypatch.undo()
    loaded: list[str] = []
    monkeypatch.setattr(ctypes, "WinDLL", lambda name: loaded.append(name) or object())
    monkeypatch.setattr(asr, "_cuda_dlls", None)
    monkeypatch.setattr(gpu_runtime, "has_runtime", lambda: True)
    monkeypatch.setattr(gpu_runtime, "runtime_dir", lambda: tmp_path)
    asr._register_cuda_dlls()
    assert loaded == ["cublas64_12.dll"]  # 只探測，不從元件目錄預載
