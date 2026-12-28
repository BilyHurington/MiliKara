import shutil
import time

import numpy as np
import pytest
import soundfile as sf

from kara_align import service as S
from kara_align.audio.io import load_audio
from kara_align.audio.separation import SeparationOutput


@pytest.fixture
def range_project(tmp_path, monkeypatch):
    monkeypatch.setenv("KARA_ALIGN_HOME", str(tmp_path / "home"))
    sample_rate = 8000
    samples = sample_rate * 10
    h = S.create_dir(tmp_path / "project", "range test", "plain")
    for role, value in (("original", 0.05), ("vocals", 0.1), ("instrumental", 0.2)):
        path = tmp_path / f"{role}.wav"
        sf.write(path, np.full((samples, 2), value, dtype=np.float32), sample_rate, subtype="FLOAT")
        S.add_audio(h, path, role)
    return h, sample_rate


def test_preview_is_cropped_and_apply_obeys_order_and_source(range_project, monkeypatch, tmp_path):
    from kara_align.audio.io import write_stem

    h, sr = range_project

    def separate(input_path, out_dir, preset, **kwargs):
        input_audio, sample_rate = load_audio(input_path)
        value = 0.3 if preset == "melband-roformer" else 0.5
        vocals_path = write_stem(out_dir / "vocals", np.full((2, input_audio.shape[1]), value, dtype=np.float32), sample_rate)
        instrumental_path = write_stem(out_dir / "instrumental",
                                       np.full((2, input_audio.shape[1]), value + 0.1, dtype=np.float32), sample_rate)
        return SeparationOutput(vocals_path, instrumental_path, {"model_filename": preset, "config": {}})

    monkeypatch.setattr("kara_align.audio.separation.separate", separate)
    result = S.preview_separation_ranges(h, [
        {"start_ms": 1000, "end_ms": 4000, "source": "original", "preset": "melband-roformer"},
        {"start_ms": 2500, "end_ms": 5000, "source": "vocals", "preset": "bs-roformer"},
        {"start_ms": 4500, "end_ms": 6000, "source": "instrumental", "preset": "melband-roformer"},
    ])
    preview_path = S.separation_range_preview_file(h, result["preview_id"], 0, "vocals")
    preview_audio, preview_sr = load_audio(preview_path)
    assert preview_sr == sr
    assert preview_audio.shape == (2, 3 * sr)
    _, vocals_preview_sr = load_audio(S.separation_range_preview_file(h, result["preview_id"], 1, "vocals"))
    instrumental_preview, instrumental_preview_sr = load_audio(
        S.separation_range_preview_file(h, result["preview_id"], 1, "instrumental"))
    instrumental_vocals_preview, instrumental_vocals_preview_sr = load_audio(
        S.separation_range_preview_file(h, result["preview_id"], 2, "vocals"))
    assert vocals_preview_sr == instrumental_preview_sr == instrumental_vocals_preview_sr == sr
    assert np.allclose(instrumental_preview, 0.2, atol=1e-4)
    assert np.allclose(instrumental_vocals_preview, 0.1, atol=1e-4)

    applied = S.apply_separation_ranges(h, result["preview_id"])
    assert applied["ranges_applied"] == 3
    new_vocals, new_instrumental = h.project.asset("vocals"), h.project.asset("instrumental")
    assert new_vocals is not None and new_instrumental is not None
    vocals_audio, _ = load_audio(S.asset_path(h, new_vocals))
    instrumental_audio, _ = load_audio(S.asset_path(h, new_instrumental))
    assert vocals_audio.shape == instrumental_audio.shape == (2, 10 * sr)
    mix_path = tmp_path / "range-accompaniment.wav"
    S.export_mix(h, {"vocal_keep_pct": 0, "instrumental_pct": 100, "master": 1, "limiter": "none"},
                 mix_path, save=False)
    exported_audio, _ = load_audio(mix_path)
    assert np.allclose(exported_audio[:, int(4 * sr):int(4.5 * sr)],
                       instrumental_preview[:, int(1.5 * sr):int(2 * sr)], atol=1e-4)
    assert np.allclose(exported_audio[:, int(4.5 * sr):int(6 * sr)], 0.4, atol=1e-4)

    def assert_value(data, start_s, end_s, expected):
        span = data[:, start_s * sr:end_s * sr]
        assert np.allclose(span, expected, atol=1e-4)

    assert_value(vocals_audio, 0, 1, 0.1)
    assert_value(instrumental_audio, 0, 1, 0.2)
    assert_value(vocals_audio, 1, 2, 0.3)
    assert_value(instrumental_audio, 1, 2, 0.4)
    assert_value(vocals_audio, 3, 4, 0.5)
    assert_value(instrumental_audio, 3, 4, 0.4)
    assert np.allclose(vocals_audio[:, int(4.5 * sr):int(5 * sr)], 0.5, atol=1e-4)
    assert np.allclose(instrumental_audio[:, int(4.5 * sr):int(5 * sr)], 0.4, atol=1e-4)
    assert_value(vocals_audio, 5, 6, 0.1)
    assert_value(instrumental_audio, 5, 6, 0.4)
    assert_value(vocals_audio, 6, 7, 0.1)
    assert_value(instrumental_audio, 6, 7, 0.2)
    assert new_vocals.source.parent_sha256 == h.project.asset("original").sha256
    with pytest.raises(S.ServiceError, match="不存在或已过期"):
        S.separation_range_preview_file(h, result["preview_id"], 0, "vocals")


def test_apply_refuses_preview_when_base_stems_changed(range_project, monkeypatch, tmp_path):
    from kara_align.audio.io import write_stem

    h, sr = range_project

    def separate(input_path, out_dir, preset, **kwargs):
        input_audio, sample_rate = load_audio(input_path)
        silence = np.zeros((2, input_audio.shape[1]), dtype=np.float32)
        vocals_path = write_stem(out_dir / "vocals", silence, sample_rate)
        instrumental_path = write_stem(out_dir / "instrumental", silence, sample_rate)
        return SeparationOutput(vocals_path, instrumental_path, {"model_filename": preset, "config": {}})

    monkeypatch.setattr("kara_align.audio.separation.separate", separate)
    result = S.preview_separation_ranges(h, [
        {"start_ms": 1000, "end_ms": 3000, "source": "original", "preset": "melband-roformer"},
    ])
    replacement = tmp_path / "changed.wav"
    sf.write(replacement, np.zeros((sr * 10, 2), dtype=np.float32), sr, subtype="FLOAT")
    S.add_audio(h, replacement, "vocals")
    with pytest.raises(S.ServiceError, match="已变化"):
        S.apply_separation_ranges(h, result["preview_id"])


def test_preview_endpoint_starts_a_range_job(range_project, monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from kara_align.web.server import create_app

    h, _ = range_project
    root = tmp_path / "workspace"
    root.mkdir()
    pid = h.project.id
    shutil.move(str(h.dir), str(root / pid))

    def fake_preview(handle, items, cancel=None, progress=None, device="auto"):
        return {"preview_id": "a" * 32, "device": device, "entries": items}

    monkeypatch.setattr(S, "preview_separation_ranges", fake_preview)
    monkeypatch.setattr(S, "validate_separation_range_preview", lambda handle, preview_id: None)

    def fake_apply(handle, preview_id, cancel=None, progress=None):
        return {"ranges_applied": 1, "preview_id": preview_id}

    monkeypatch.setattr(S, "apply_separation_ranges", fake_apply)
    audition_path = tmp_path / "audition.wav"
    sf.write(audition_path, np.zeros((800, 2), dtype=np.float32), 8000, subtype="FLOAT")
    monkeypatch.setattr(S, "separation_range_preview_file",
                        lambda handle, preview_id, entry_index, role: audition_path)
    with TestClient(create_app(root)) as client:
        response = client.post(f"/api/projects/{pid}/separation-ranges/preview", json={
            "device": "cpu",
            "items": [{"start_ms": 1000, "end_ms": 3000, "source": "original", "preset": "melband-roformer"}],
        })
        assert response.status_code == 200, response.text
        job_id = response.json()["id"]
        for _ in range(100):
            job = client.get(f"/api/jobs/{job_id}").json()
            if job["status"] in ("succeeded", "failed", "cancelled"):
                break
            time.sleep(0.02)
        assert job["status"] == "succeeded", job
        assert job["output"]["preview_id"] == "a" * 32
        audio_response = client.get(
            f"/api/projects/{pid}/separation-ranges/{'a' * 32}/0/vocals")
        assert audio_response.status_code == 200
        assert audio_response.headers["content-type"] == "audio/wav"

        apply_response = client.post(f"/api/projects/{pid}/separation-ranges/apply",
                                     json={"preview_id": "a" * 32})
        assert apply_response.status_code == 200, apply_response.text
        apply_job_id = apply_response.json()["id"]
        for _ in range(100):
            apply_job = client.get(f"/api/jobs/{apply_job_id}").json()
            if apply_job["status"] in ("succeeded", "failed", "cancelled"):
                break
            time.sleep(0.02)
        assert apply_job["status"] == "succeeded", apply_job
        assert apply_job["output"]["ranges_applied"] == 1
