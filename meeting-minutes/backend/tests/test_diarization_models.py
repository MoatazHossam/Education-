"""Speaker-separation models are fetched on first use (observed on a new installation: transcription
downloaded its model by itself, then speaker separation stopped because its models were missing)."""

from __future__ import annotations

import io
import tarfile
import urllib.error
from pathlib import Path

import pytest

from mahdar.pipeline import diarization

SEG = "sherpa-onnx-pyannote-segmentation-3-0"
EMB = "wespeaker_en_voxceleb_resnet34_LM.onnx"


def _tar_bz2() -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:bz2") as t:
        data = b"fake segmentation model"
        info = tarfile.TarInfo(f"{SEG}/model.onnx")
        info.size = len(data)
        t.addfile(info, io.BytesIO(data))
    return buf.getvalue()


class _Opener:
    def __init__(self, fail_on: str | None = None):
        self.urls: list[str] = []
        self.fail_on = fail_on

    def __call__(self, url, timeout=None):
        self.urls.append(url)
        if self.fail_on and self.fail_on in url:
            raise urllib.error.URLError("network unreachable")
        return io.BytesIO(_tar_bz2() if url.endswith(".tar.bz2") else b"fake embedding model")


def test_missing_models_are_downloaded_once(tmp_path):
    opener = _Opener()
    assert diarization.ensure_sherpa_models(tmp_path, opener) == [SEG, EMB]
    assert (tmp_path / SEG / "model.onnx").read_bytes() == b"fake segmentation model"
    assert (tmp_path / EMB).read_bytes() == b"fake embedding model"
    assert diarization.ensure_sherpa_models(tmp_path, opener) == []  # present: nothing fetched again
    assert len(opener.urls) == 2
    assert not [p for p in tmp_path.iterdir() if p.name.startswith(".download-")]


def test_an_interrupted_download_is_not_taken_for_a_model(tmp_path):
    with pytest.raises(urllib.error.URLError):
        diarization.ensure_sherpa_models(tmp_path, _Opener(fail_on=".onnx"))
    assert (tmp_path / SEG / "model.onnx").exists()  # the first model completed
    assert not (tmp_path / EMB).exists()  # the failed one left nothing under its name
    assert diarization.ensure_sherpa_models(tmp_path, _Opener()) == [EMB]


def test_no_network_is_a_retryable_error_that_says_what_to_do(tmp_path, monkeypatch):
    monkeypatch.delenv("MAHDAR_SEGMENTATION_MODEL", raising=False)
    monkeypatch.delenv("MAHDAR_EMBEDDING_MODEL", raising=False)
    monkeypatch.setattr(diarization, "_sherpa_base", lambda: tmp_path)

    def offline(base: Path, opener=None):
        raise urllib.error.URLError("network unreachable")

    monkeypatch.setattr(diarization, "ensure_sherpa_models", offline)
    with pytest.raises(diarization.DiarizationError) as err:
        diarization.diarize_sherpa(tmp_path / "audio.wav", 2)
    assert err.value.retryable
    assert "could not download the speaker-separation models" in str(err.value)
    assert "models download" in str(err.value)
