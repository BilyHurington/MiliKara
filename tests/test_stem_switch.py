"""Stem history: separations / imports keep earlier stems (inactive); the active one is what
the view, the player, alignment and exports use, and it can be switched or deleted."""

import json

import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient

from kara_align import pipeline as P
from kara_align import service as S
from kara_align.audio import separation as sep


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("KARA_ALIGN_HOME", str(tmp_path / "home"))


def _wav(path, seconds=1.0, sr=22050, seed=0):
    rng = np.random.default_rng(seed)
    sf.write(path, (rng.standard_normal(int(seconds * sr)) * 0.05).astype(np.float32), sr)
    return path


def _fake_separate(src, out_dir, preset, **kw):
    from pathlib import Path

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    v, i = out / "vocals.wav", out / "instrumental.wav"
    _wav(v, seed=hash(preset) % 1000)
    _wav(i, seed=hash(preset) % 1000 + 1)
    return sep.SeparationOutput(v, i, {"preset": preset, "model_filename": preset, "sync": {}})


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setattr(sep, "separate", _fake_separate)
    h = S.create_dir(tmp_path / "p", "x", "plain")
    S.add_audio(h, _wav(tmp_path / "a.wav"), "original")
    S.run_separation(h, "melband-roformer")
    first = {a.role: a.id for a in h.project.audio if a.role in ("vocals", "instrumental")}
    S.run_separation(h, "karaoke-roformer")
    return h, first


def test_latest_separation_is_active_earlier_kept(project):
    h, first = project
    stems = [a for a in h.project.audio if a.role in ("vocals", "instrumental")]
    assert len(stems) == 4  # both runs kept
    for role in ("vocals", "instrumental"):
        active = h.project.asset(role)
        assert active is not None and active.active
        assert active.id != first[role]
        assert active.source.config["preset"] == "karaoke-roformer"
        older = next(a for a in stems if a.id == first[role])
        assert not older.active


def test_switching_the_active_stem(project):
    h, first = project
    S.set_active_stem(h, first["vocals"])
    assert h.project.asset("vocals").id == first["vocals"]
    assert sum(a.active for a in h.project.audio if a.role == "vocals") == 1
    # the view (and so the player) exposes only the active stems
    audio = S.project_view(h)["view"]["audio"]
    assert audio["vocals"]["asset_id"] == first["vocals"]
    assert audio["instrumental"]["asset_id"] == h.project.asset("instrumental").id


def test_deleting_a_stem_removes_its_file(project, tmp_path):
    h, first = project
    victim = next(a for a in h.project.audio if a.id == first["instrumental"])
    path = h.dir / victim.path
    assert path.exists()
    S.delete_stem(h, victim.id)
    assert not path.exists()
    assert all(a.id != victim.id for a in h.project.audio)
    with pytest.raises(S.ServiceError):
        S.delete_stem(h, victim.id)  # already gone


def test_deleting_the_active_stem_leaves_the_role_empty(project):
    h, _ = project
    active_v = h.project.asset("vocals")
    S.delete_stem(h, active_v.id)
    assert h.project.asset("vocals") is None  # the older one is not silently used
    with pytest.raises(S.ServiceError, match="人声和伴奏两条分轨"):
        S.require_stems(h, "导出")
    S.set_active_stem(h, next(a.id for a in h.project.audio if a.role == "vocals"))
    assert h.project.asset("vocals") is not None


def test_stems_of_a_replaced_original_cannot_be_activated(project, tmp_path):
    h, _ = project
    S.add_audio(h, _wav(tmp_path / "b.wav", seed=9), "original")  # different content
    victim = next(a for a in h.project.audio if a.role == "vocals" and not a.active)
    with pytest.raises(S.ServiceError, match="更换前的原曲"):
        S.set_active_stem(h, victim.id)
    with pytest.raises(S.ServiceError, match="更换前的原曲"):
        S.offvocal_video(h)


def test_separation_does_not_activate_results_after_original_changes(tmp_path, monkeypatch):
    monkeypatch.setattr(sep, "separate", _fake_separate)
    h = S.create_dir(tmp_path / "p", "x", "plain")
    S.add_audio(h, _wav(tmp_path / "first.wav"), "original")
    previous_original = h.project.asset("original").id

    def replace_during_separation(src, out_dir, preset, **kw):
        result = _fake_separate(src, out_dir, preset, **kw)
        S.add_audio(h, _wav(tmp_path / "second.wav", seed=7), "original")
        return result

    monkeypatch.setattr(sep, "separate", replace_during_separation)
    with pytest.raises(S.ServiceError, match="原曲已更换"):
        S.run_separation(h, "melband-roformer")
    assert h.project.asset("original").id != previous_original
    assert h.project.asset("vocals") is None


def test_imported_stems_join_the_history(tmp_path, monkeypatch):
    monkeypatch.setattr(sep, "separate", _fake_separate)
    h = S.create_dir(tmp_path / "p", "x", "plain")
    S.add_audio(h, _wav(tmp_path / "a.wav"), "original")
    S.run_separation(h, "melband-roformer")
    old = h.project.asset("instrumental")
    S.add_audio(h, _wav(tmp_path / "inst.wav", seed=5), "instrumental")
    assert len([a for a in h.project.audio if a.role == "instrumental"]) == 2
    assert not h.project.audio[h.project.audio.index(old)].active  # kept, deactivated
    assert h.project.asset("instrumental").source.kind == "upload"


def test_activate_and_delete_endpoints(tmp_path, monkeypatch):
    monkeypatch.setattr(sep, "separate", _fake_separate)
    monkeypatch.setattr(P.TaskQueue, "_worker", lambda self: None)
    monkeypatch.setattr(P.TaskQueue, "_prepare", lambda self, t: None)
    from kara_align.web.server import create_app

    client = TestClient(create_app(tmp_path / "projects"))
    pid = client.post("/api/projects", json={"name": "x"}).json()["project"]["id"]
    with open(_wav(tmp_path / "a.wav"), "rb") as f:
        client.post(f"/api/projects/{pid}/audio", files={"file": ("a.wav", f)}, data={"role": "original"})

    def separate(preset):
        job = client.post(f"/api/projects/{pid}/separate", json={"preset": preset, "device": "auto"}).json()
        for _ in range(300):
            time.sleep(0.05)
            job = client.get(f"/api/jobs/{job['id']}").json()
            if job["status"] not in ("queued", "running"):
                break
        assert job["status"] == "succeeded", job.get("error")

    import time

    separate("melband-roformer")
    separate("karaoke-roformer")

    view = client.get(f"/api/projects/{pid}").json()
    proj = view["project"] if "project" in view else view
    stems = [a for a in proj["audio"] if a["role"] == "vocals"]
    assert len(stems) == 2
    inactive = next(a for a in stems if not a["active"])

    r = client.post(f"/api/projects/{pid}/audio/{inactive['id']}/activate")
    assert r.status_code == 200
    proj = r.json()["project"]
    assert next(a for a in proj["audio"] if a["id"] == inactive["id"])["active"]
    assert proj["audio"] and sum(a["active"] for a in proj["audio"] if a["role"] == "vocals") == 1

    r = client.delete(f"/api/projects/{pid}/audio/{inactive['id']}")
    assert r.status_code == 200
    assert all(a["id"] != inactive["id"] for a in r.json()["project"]["audio"])
    # the original is not a stem: it cannot be switched or deleted through these endpoints
    orig = next(a for a in proj["audio"] if a["role"] == "original")
    assert client.post(f"/api/projects/{pid}/audio/{orig['id']}/activate").status_code == 400
    assert client.delete(f"/api/projects/{pid}/audio/{orig['id']}").status_code == 400
