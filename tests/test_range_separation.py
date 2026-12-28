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


def test_preview_uses_active_history_and_switch_invalidates_it(range_project, monkeypatch, tmp_path):
    from kara_align.audio.io import write_stem

    h, sr = range_project
    old = h.project.asset("instrumental")
    replacement = tmp_path / "second-instrumental.wav"
    sf.write(replacement, np.full((10 * sr, 2), 0.7, dtype=np.float32), sr, subtype="FLOAT")
    S.add_audio(h, replacement, "instrumental")
    active = h.project.asset("instrumental")
    assert active.id != old.id

    def separate(input_path, out_dir, preset, **kwargs):
        data, sample_rate = load_audio(input_path)
        vocals = write_stem(out_dir / "vocals", np.full_like(data, 0.3), sample_rate)
        instrumental = write_stem(out_dir / "instrumental", np.full_like(data, 0.4), sample_rate)
        return SeparationOutput(vocals, instrumental, {"model_filename": preset, "config": {}})

    monkeypatch.setattr("kara_align.audio.separation.separate", separate)
    preview = S.preview_separation_ranges(h, [
        {"start_ms": 2000, "end_ms": 3000, "source": "vocals", "preset": "melband-roformer"},
    ])
    audition, _ = load_audio(S.separation_range_preview_file(h, preview["preview_id"], 0, "instrumental"))
    assert np.allclose(audition, 0.7, atol=1e-4)
    S.set_active_stem(h, old.id)
    with pytest.raises(S.ServiceError, match="已变化"):
        S.apply_separation_ranges(h, preview["preview_id"])


def test_keep_vocal_keeps_original_over_marked_lines(range_project, tmp_path):
    from kara_align.models import Line, LyricsDoc

    h, sr = range_project
    # distinguishable waves: the separated accompaniment is 110 Hz, the vocal 440 Hz; the original
    # is their sum and louder than the accompaniment
    t = np.arange(sr * 10) / sr
    inst = (0.1 * np.sin(2 * np.pi * 110 * t)).astype(np.float32)
    vocal = (0.15 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)
    original = inst + vocal
    for role, data in (("original", original), ("instrumental", inst), ("vocals", vocal)):
        p = tmp_path / f"{role}-tone.wav"
        sf.write(p, np.stack([data, data], axis=1), sr, subtype="FLOAT")
        S.add_audio(h, p, role)
    h.project.lyrics = LyricsDoc(lines=[
        Line(text="keep", imported_start_ms=2000, imported_end_ms=4000, keep_vocal=True),
        Line(text="drop", imported_start_ms=6000, imported_end_ms=7000),
    ])
    h.save()
    assert S.keep_vocal_ranges(h) == [(2.0, 4.0)]
    # the view exposes a version so the player reloads the instrumental when the marks change
    assert S.project_view(h)["view"]["audio"]["instrumental"]["keep_vocal_hash"]
    mix_path = tmp_path / "keep-vocal.wav"
    S.export_mix(h, {"vocal_keep_pct": 0, "instrumental_pct": 100, "master": 1, "limiter": "none"},
                 mix_path, save=False)
    audio, _ = load_audio(mix_path)

    def rms(x):
        x = x.astype(np.float64)
        return float(np.sqrt((x * x).mean()))

    keep = slice(int(2.5 * sr), int(3.5 * sr))
    bed = slice(int(5 * sr), int(6 * sr))
    from kara_align.audio.splice import LEVEL_MATCH_TRIM_DB
    trim = 10 ** (LEVEL_MATCH_TRIM_DB / 20)  # the retained stretch aims this far below the bed
    # the kept stretch is still the original sound (440 Hz vocal included), at the accompaniment's
    # loudness — not the raw original level, so switching into it does not jump
    assert np.corrcoef(audio[0, keep], original[keep])[0, 1] > 0.99
    assert abs(rms(audio[:, keep]) - trim * rms(audio[:, bed])) < 0.15 * trim * rms(audio[:, bed])
    assert abs(rms(audio[:, keep]) - rms(original[keep])) > 0.3 * rms(original[keep])
    # outside the mark the separated instrumental is kept unchanged
    assert np.corrcoef(audio[0, bed], inst[bed])[0, 1] > 0.99
    # the Export page's instrumental WAV download is spliced the same way
    exported, _ = load_audio(S.export_audio_wav(h, h.project.asset("instrumental")))
    assert np.corrcoef(exported[0, keep], original[keep])[0, 1] > 0.99
    assert abs(rms(exported[:, keep]) - trim * rms(exported[:, bed])) < 0.15 * trim * rms(exported[:, bed])


def test_line_reseparate_uses_the_line_range(range_project, monkeypatch):
    from kara_align.audio.io import write_stem
    from kara_align.models import Line, LyricsDoc

    h, sr = range_project
    h.project.lyrics = LyricsDoc(lines=[Line(text="line", imported_start_ms=2000, imported_end_ms=4000)])
    h.save()
    calls = {}

    def separate(input_path, out_dir, preset, **kwargs):
        audio, sample_rate = load_audio(input_path)
        calls["samples"] = audio.shape[1]
        vocals = write_stem(out_dir / "vocals", np.full((2, audio.shape[1]), 0.3, dtype=np.float32), sample_rate)
        inst = write_stem(out_dir / "instrumental", np.full((2, audio.shape[1]), 0.4, dtype=np.float32), sample_rate)
        return SeparationOutput(vocals, inst, {"model_filename": preset, "config": {}})

    monkeypatch.setattr("kara_align.audio.separation.separate", separate)
    out = S.reseparate_line(h, h.project.lyrics.lines[0].id, "instrumental", "melband-roformer")
    assert (out["start_ms"], out["end_ms"]) == (2000, 4000)
    # the 2 s line plus the 1.2 s context on each side is what the model ran on
    assert calls["samples"] >= int(4.4 * sr)
    instrumental, _ = load_audio(S.asset_path(h, h.project.asset("instrumental")))
    assert np.allclose(instrumental[:, int(2.5 * sr):int(3.5 * sr)], 0.4, atol=1e-3)
    assert np.allclose(instrumental[:, int(5.0 * sr):int(6.0 * sr)], 0.2, atol=1e-3)


def test_reseparate_lines_handles_every_line_in_one_apply(range_project, monkeypatch):
    from kara_align.audio.io import write_stem
    from kara_align.models import Line, LyricsDoc

    h, sr = range_project
    h.project.lyrics = LyricsDoc(lines=[
        Line(text="one", imported_start_ms=1000, imported_end_ms=2000),
        Line(text="two", imported_start_ms=4000, imported_end_ms=5000),
    ])
    h.save()
    runs: list[int] = []

    def separate(input_path, out_dir, preset, **kwargs):
        audio, sample_rate = load_audio(input_path)
        runs.append(audio.shape[1])
        vocals = write_stem(out_dir / "vocals", np.full((2, audio.shape[1]), 0.3, dtype=np.float32), sample_rate)
        inst = write_stem(out_dir / "instrumental", np.full((2, audio.shape[1]), 0.4, dtype=np.float32), sample_rate)
        return SeparationOutput(vocals, inst, {"model_filename": preset, "config": {}})

    monkeypatch.setattr("kara_align.audio.separation.separate", separate)
    ids = [ln.id for ln in h.project.lyrics.lines]
    out = S.reseparate_lines(h, ids + ids[:1], "instrumental", "melband-roformer")
    assert out["line_ids"] == ids  # the same line twice: run once, order kept
    assert [(s["start_ms"], s["end_ms"]) for s in out["spans"]] == [(1000, 2000), (4000, 5000)]
    assert out["ranges_applied"] == 2
    assert len(runs) == 2  # one model run per line, all inside the one call
    instrumental, _ = load_audio(S.asset_path(h, h.project.asset("instrumental")))
    for start_s, end_s in ((1.0, 2.0), (4.0, 5.0)):
        inside = instrumental[:, int((start_s + 0.2) * sr):int((end_s - 0.2) * sr)]
        assert np.allclose(inside, 0.4, atol=1e-3)
    assert np.allclose(instrumental[:, int(5.2 * sr):int(6.0 * sr)], 0.2, atol=1e-3)


def test_reseparate_more_than_twenty_lines_in_one_run(range_project, monkeypatch):
    """A selection of 24 lines (checkboxes in 人工检查) is one preview / apply, not a "1–20" error."""
    from kara_align.audio.io import write_stem
    from kara_align.models import Line, LyricsDoc

    h, sr = range_project
    h.project.lyrics = LyricsDoc(lines=[
        Line(text=f"l{i}", imported_start_ms=100 + i * 300, imported_end_ms=100 + i * 300 + 250)
        for i in range(24)])
    h.save()

    def separate(input_path, out_dir, preset, **kwargs):
        audio, sample_rate = load_audio(input_path)
        vocals = write_stem(out_dir / "vocals", np.full((2, audio.shape[1]), 0.3, dtype=np.float32), sample_rate)
        inst = write_stem(out_dir / "instrumental", np.full((2, audio.shape[1]), 0.4, dtype=np.float32), sample_rate)
        return SeparationOutput(vocals, inst, {"model_filename": preset, "config": {}})

    monkeypatch.setattr("kara_align.audio.separation.separate", separate)
    out = S.reseparate_lines(h, [ln.id for ln in h.project.lyrics.lines], "instrumental", "melband-roformer")
    assert len(out["spans"]) == 24 and out["ranges_applied"] == 24


def test_reseparate_lines_reports_the_first_unusable_line(range_project):
    from kara_align.models import Line, LyricsDoc

    h, _ = range_project
    h.project.lyrics = LyricsDoc(lines=[
        Line(text="no time"),
        Line(text="ok", imported_start_ms=1000, imported_end_ms=2000),
    ])
    h.save()
    ids = [ln.id for ln in h.project.lyrics.lines]
    with pytest.raises(S.ServiceError, match="所选的第 1 行"):
        S.reseparate_lines(h, ids, "instrumental", "melband-roformer")
    with pytest.raises(S.ServiceError, match="请先选择"):
        S.reseparate_lines(h, [], "instrumental", "melband-roformer")


def test_lines_reseparate_endpoint_runs_all_selected_lines(range_project, monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from kara_align.models import Line, LyricsDoc
    from kara_align.web.server import create_app

    h, _ = range_project
    h.project.lyrics = LyricsDoc(lines=[
        Line(text="one", imported_start_ms=1000, imported_end_ms=2000),
        Line(text="two", imported_start_ms=4000, imported_end_ms=5000),
    ])
    h.save()
    root = tmp_path / "workspace"
    root.mkdir()
    pid = h.project.id
    shutil.move(str(h.dir), str(root / pid))
    seen: list[list[dict]] = []

    def fake_preview(handle, items, cancel=None, progress=None, device="auto"):
        seen.append(list(items))
        return {"preview_id": "b" * 32, "device": device, "entries": items}

    monkeypatch.setattr(S, "preview_separation_ranges", fake_preview)
    monkeypatch.setattr(S, "apply_separation_ranges",
                        lambda handle, preview_id, cancel=None, progress=None: {"ranges_applied": 2, "preview_id": preview_id})
    ids = [ln.id for ln in h.project.lyrics.lines]
    with TestClient(create_app(root)) as client:
        response = client.post(f"/api/projects/{pid}/lines/reseparate",
                               json={"line_ids": ids, "source": "instrumental", "preset": "melband-roformer"})
        assert response.status_code == 200, response.text
        job_id = response.json()["id"]
        for _ in range(100):
            job = client.get(f"/api/jobs/{job_id}").json()
            if job["status"] in ("succeeded", "failed", "cancelled"):
                break
            time.sleep(0.02)
        assert job["status"] == "succeeded", job
        assert job["output"]["ranges_applied"] == 2
        assert [s["line_id"] for s in job["output"]["spans"]] == ids
    assert [ (item["start_ms"], item["end_ms"]) for item in seen[0] ] == [(1000, 2000), (4000, 5000)]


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
