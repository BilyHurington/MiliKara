"""End-to-end flows through the service layer and the HTTP API (scripted backend)."""

import json
import time

import numpy as np
import pytest
import soundfile as sf

from kara_align import service as S
from kara_align.align.backends.fake import ScriptedBackend

SCRIPT = [
    ("ki", 1000, 1200), ("mi", 1200, 1400), ("to", 1400, 1700),
    ("a", 3000, 3200), ("ru", 3200, 3400), ("i", 3400, 3600), ("ta", 3600, 3900),
]
LRC = "[ti:test]\n[offset:500]\n[00:01.50]きみと\n[00:03.50]あるいた\n"


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("KARA_ALIGN_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(ScriptedBackend, "default_script", SCRIPT)


def _wav(path, seconds=6.0, sr=22050):
    rng = np.random.default_rng(0)
    sf.write(path, (rng.standard_normal(int(seconds * sr)) * 0.05).astype(np.float32), sr)
    return path


def _project(tmp_path, mode):
    h = S.create_dir(tmp_path / "proj", "t", mode)
    S.update_settings(h, config={"backend": "scripted"})
    pv = S.parse_lyrics(h, LRC, origin="paste")
    assert pv["error"] is None
    S.apply_lyrics(h, pv["preview_id"])
    S.add_audio(h, _wav(tmp_path / "song.wav"), "original")
    return h


def _starts(result):
    return [(u.reading, u.start_ms, u.end_ms) for u in result.units]


def _close(result, tol=45):
    got = _starts(result)
    assert len(got) == len(SCRIPT)
    for (reading, st, en), (_, est, een) in zip(got, SCRIPT):
        assert st is not None and abs(st - est) <= tol, (reading, st, est)
        assert en is not None and abs(en - een) <= tol, (reading, en, een)


def test_plain_mode_end_to_end(tmp_path):
    h = _project(tmp_path, "plain")
    assert all(ln.imported_start_ms is None for ln in h.project.lyrics.lines)  # plain: text only
    r = S.run_align(h)
    _close(r)
    assert r.mode == "plain" and r.coverage.full
    assert h.project.active_result_id == r.id
    # reopening the project gives the same data
    h2 = S.open_dir(h.dir)
    assert h2.project.result().units[0].start_ms == r.units[0].start_ms


def test_lrc_mode_calibration_and_offset_applied_once(tmp_path):
    h = _project(tmp_path, "lrc")
    doc = h.project.lyrics
    assert doc.embedded_shift_ms == -500
    first = doc.sung_lines()[0]
    S.calibration_op(h, "mark", line_id=first.id, marked_ms=1000)
    assert h.project.calibration.user_shift_ms == 0  # 1500 - 500 = 1000 → no extra shift
    S.calibration_op(h, "mark", line_id=first.id, marked_ms=1050)
    assert h.project.calibration.user_shift_ms == 50  # recomputed, not accumulated
    S.calibration_op(h, "mark", line_id=first.id, marked_ms=1000)
    r = S.run_align(h)
    _close(r)
    assert all(lt.anchor_ms is not None for lt in r.lines)
    cal = S.export(h, "lrc-calibrated")
    assert "[offset" not in cal.content
    assert "[00:01.00]きみと" in cal.content and "[00:03.00]あるいた" in cal.content
    # re-import of the calibrated LRC does not shift again
    pv = S.parse_lyrics(h, cal.content, origin="paste")
    assert pv["doc"]["embedded_shift_ms"] == 0


def test_manual_lock_survives_rerun_and_staleness(tmp_path):
    from kara_align.project import edits

    h = _project(tmp_path, "plain")
    r1 = S.run_align(h)
    uid = r1.units[0].unit_id
    edits.set_manual(r1, uid, 990, 1210)
    h.save()
    r2 = S.run_align(h)
    u = next(x for x in r2.units if x.unit_id == uid)
    assert (u.start_ms, u.end_ms) == (990, 1210) and u.locked
    assert u.model_start_ms is not None
    # editing the lyrics text marks results stale (still viewable)
    line = h.project.lyrics.sung_lines()[1]
    S.update_line(h, line.id, text="あるいたよ")
    view = S.project_view(h)
    assert all(x["stale"] for x in view["view"]["results"])


def test_retime_line_shifts_or_stretches_every_unit(tmp_path):
    from fastapi.testclient import TestClient
    from kara_align.project import edits
    from kara_align.web.server import create_app

    h = _project(tmp_path, "plain")
    r = S.run_align(h)
    line = h.project.lyrics.sung_lines()[0].id
    units = [u for u in r.units if u.line_id == line]
    before = [(u.start_ms, u.end_ms) for u in units]
    s0, e0 = min(b[0] for b in before), max(b[1] for b in before)
    # a new start alone: the whole line moves, lengths kept, every unit locked
    changed = edits.retime_line(r, line, s0 + 250, None)
    assert [(u.start_ms, u.end_ms) for u in changed] == [(a + 250, b + 250) for a, b in before]
    assert all(u.locked and u.manual.note == "整行平移" for u in changed)
    lt = next(x for x in r.lines if x.line_id == line)
    assert (lt.start_ms, lt.end_ms) == (s0 + 250, e0 + 250)
    # start and end: the line is stretched onto the new span, proportions kept
    changed = edits.retime_line(r, line, s0, s0 + 2 * (e0 - s0))
    assert [(u.start_ms, u.end_ms) for u in changed] == [(s0 + 2 * (a - s0), s0 + 2 * (b - s0)) for a, b in before]
    assert changed[0].manual.note == "整行伸缩"
    with pytest.raises(edits.EditError):
        edits.retime_line(r, line, 5000, 4000)
    h.save()
    # over HTTP: one call, the changed units back (the workspace keeps a project in a folder named by its id)
    import shutil

    pid = h.project.id
    root = tmp_path / "root"
    root.mkdir()
    shutil.move(str(h.dir), str(root / pid))
    client = TestClient(create_app(root))
    res = client.post(f"/api/projects/{pid}/results/{r.id}/lines/{line}/retime", json={"start_ms": s0})
    assert res.status_code == 200, res.text
    got = res.json()["units"]
    assert [(u["start_ms"], u["end_ms"]) for u in got] == [(s0 + 2 * (a - s0), s0 + 2 * (b - s0))
                                                          for a, b in before]
    assert client.post(f"/api/projects/{pid}/results/{r.id}/lines/{line}/retime",
                       json={"start_ms": 10, "end_ms": 5}).status_code == 400


def test_retime_units_moves_a_selection_across_lines(tmp_path):
    from kara_align.project import edits

    h = _project(tmp_path, "plain")
    r = S.run_align(h)
    # the last unit of the first line and the first two of the second: one selection
    l1, l2 = [ln.id for ln in h.project.lyrics.sung_lines()[:2]]
    sel = [u for u in r.units if u.line_id == l1][-1:] + [u for u in r.units if u.line_id == l2][:2]
    before = {u.unit_id: (u.start_ms, u.end_ms) for u in sel}
    others = {u.unit_id: (u.start_ms, u.end_ms) for u in r.units if u.unit_id not in before}
    s0 = min(a for a, _ in before.values())
    changed = edits.retime_units(r, list(before), s0 - 40, None)
    assert {u.unit_id: (u.start_ms, u.end_ms) for u in changed} == {k: (a - 40, b - 40) for k, (a, b) in before.items()}
    assert all(u.locked and u.manual.note == "平移" for u in changed)
    assert {u.unit_id: (u.start_ms, u.end_ms) for u in r.units if u.unit_id in others} == others  # the rest stays
    # both lines' ranges follow
    for lid in (l1, l2):
        lt = next(x for x in r.lines if x.line_id == lid)
        us = [u for u in r.units if u.line_id == lid]
        assert (lt.start_ms, lt.end_ms) == (min(u.start_ms for u in us), max(u.end_ms for u in us))
    with pytest.raises(edits.EditError):
        edits.retime_units(r, ["nope"], 0, None)


def test_align_line_sequence_saves_non_overlapping_units_and_clears_overlap_issue(tmp_path):
    from fastapi.testclient import TestClient

    from kara_align.web.server import create_app

    h = _project(tmp_path, "plain")
    result = S.run_align(h)
    line_id = h.project.lyrics.sung_lines()[1].id
    units = [u for u in result.units if u.line_id == line_id]
    edited = [(3500, 3700), (3650, 3850), (3900, 4100), (4080, 4380)]
    from kara_align.project import edits

    for u, (start, end) in zip(units, edited):
        edits.set_manual(result, u.unit_id, start, end)
    h.save()

    pid = h.project.id
    root = tmp_path / "root"
    root.mkdir()
    import shutil

    shutil.move(str(h.dir), str(root / pid))
    client = TestClient(create_app(root))
    response = client.post(
        f"/api/projects/{pid}/results/{result.id}/lines/{line_id}/align-sequence",
        json={"start_ms": 3600},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert [(u["start_ms"], u["end_ms"]) for u in body["units"]] == [
        (3600, 3800), (3800, 4000), (4050, 4250), (4250, 4550),
    ]
    assert all(u["manual"]["note"] == "一键对齐" for u in body["units"])
    assert not any(i["code"] == "unit_overlap" for i in body["issues"])

    saved = S.open_dir(root / pid).project.result(result.id)
    assert saved is not None
    assert not any(i.code == "unit_overlap" for i in saved.issues)


def test_local_rerun_is_partial_and_adoptable(tmp_path):
    from kara_align.project import edits

    h = _project(tmp_path, "plain")
    full = S.run_align(h)
    second = h.project.lyrics.sung_lines()[1].id
    locked = next(u for u in full.units if u.line_id == second)
    locked_times = (locked.start_ms, locked.end_ms)
    edits.set_manual(full, locked.unit_id, *locked_times)
    h.save()
    part = S.run_align(h, line_ids=[second])
    assert not part.coverage.full and part.parent_result_id == full.id
    assert h.project.active_result_id == full.id  # never overwrites
    rerun_locked = next(u for u in part.units if u.unit_id == locked.unit_id)
    assert rerun_locked.locked and (rerun_locked.start_ms, rerun_locked.end_ms) == locked_times
    S.adopt_lines(h, full.id, [second], from_result_id=part.id)
    adopted_locked = next(u for u in full.units if u.unit_id == locked.unit_id)
    assert adopted_locked.locked and (adopted_locked.start_ms, adopted_locked.end_ms) == locked_times
    assert "adopted" not in adopted_locked.flags
    adopted_unlocked = next(u for u in full.units if u.line_id == second and u.unit_id != locked.unit_id)
    assert "adopted" in adopted_unlocked.flags


def test_bounded_rerun_reassigns_and_replaces_locked_units(tmp_path):
    from kara_align.project import edits

    h = _project(tmp_path, "plain")
    full = S.run_align(h)
    line_id = h.project.lyrics.sung_lines()[1].id
    line_units = [u for u in full.units if u.line_id == line_id]
    original = {u.unit_id: (u.start_ms, u.end_ms) for u in line_units}
    for u in line_units:
        edits.set_manual(full, u.unit_id, u.start_ms, u.end_ms)
    # Make the second unit overlap the first so the rerun must actually replace it.
    edits.set_manual(full, line_units[1].unit_id,
                     line_units[0].start_ms + 50, line_units[0].end_ms + 50)
    h.save()

    part = S.run_align(
        h,
        line_ids=[line_id],
        line_bounds={line_id: (2950, 3950)},
        force_line_ids=[line_id],
    )
    assert part.stats["force_realign_line_ids"] == [line_id]
    rerun_units = [u for u in part.units if u.line_id == line_id]
    assert all(u.manual is None for u in rerun_units)
    assert all(u.status == "ok" for u in rerun_units)
    assert all(a.end_ms <= b.start_ms for a, b in zip(rerun_units, rerun_units[1:]))
    assert {u.unit_id: (u.start_ms, u.end_ms) for u in rerun_units} == original

    S.adopt_lines(h, full.id, [line_id], from_result_id=part.id, override_locked=True)
    adopted = [u for u in full.units if u.line_id == line_id]
    assert all(u.manual is None for u in adopted)
    assert all(u.manual_history for u in adopted)
    assert {u.unit_id: (u.start_ms, u.end_ms) for u in adopted} == original


def test_ai_roundtrip(tmp_path):
    h = S.create_dir(tmp_path / "p", "t", "plain")
    pv = S.parse_lyrics(h, "君と歩いた\n", origin="paste")
    S.apply_lyrics(h, pv["preview_id"])
    out = S.ai_prompt(h)
    assert out["snapshot_id"] in out["prompt"]
    line = h.project.lyrics.lines[0]
    patch = {"format": "kara-align/reading-patch", "version": 1, "snapshot": out["snapshot_id"],
             "lines": [{"id": line.id, "text": line.text, "segments": [
                 {"surface": "君", "reading": "きみ", "units": ["き", "み"]},
                 {"surface": "と", "reading": "と", "units": ["と"]},
                 {"surface": "歩", "reading": "ある", "units": ["あ", "る"]},
                 {"surface": "いた", "reading": "いた", "units": ["い", "た"]}]}]}
    reply = "好的：\n```json\n" + json.dumps(patch, ensure_ascii=False) + "\n```"
    val = S.ai_validate(h, reply)
    assert val["report"]["lines"][0]["status"] == "ok", val
    S.ai_apply(h, val["report_id"])
    readings = [u.reading for u in h.project.lyrics.lines[0].units()]
    assert readings == ["き", "み", "と", "あ", "る", "い", "た"]
    assert h.project.ai_roundtrips[-1].status == "applied"
    # time keys are rejected
    bad = dict(patch)
    bad["lines"] = [dict(patch["lines"][0], start_ms=100)]
    val2 = S.ai_validate(h, json.dumps(bad, ensure_ascii=False))
    assert not val2["report"]["ok"]


def test_exports(tmp_path):
    h = _project(tmp_path, "plain")
    S.run_align(h)
    for fmt in ("alignment", "prepared", "project", "csv", "lrc-line", "lrc-unit"):
        out = S.export(h, fmt)
        assert out.content
    data = json.loads(S.export(h, "alignment").content)
    assert data["format"] == "kara-align/alignment" and data["units"][0]["start_ms"] is not None
    # LRC exports follow the karaoke lead time (150 ms by default); alignment.json keeps the real times
    assert "[00:00.85]" in S.export(h, "lrc-line").content


# ---------------------------------------------------------------------------
# HTTP API
# ---------------------------------------------------------------------------


def _wait(client, job):
    for _ in range(400):
        j = client.get(f"/api/jobs/{job['id']}").json()
        if j["status"] in ("succeeded", "failed", "cancelled"):
            return j
        time.sleep(0.02)
    raise AssertionError("job did not finish")


def test_http_api_flow(tmp_path):
    from fastapi.testclient import TestClient

    from kara_align.web.server import create_app

    client = TestClient(create_app(tmp_path / "projects"))
    assert client.get("/api/info").status_code == 200
    pv = client.post("/api/projects", json={"name": "web", "mode": "lrc"}).json()
    pid = pv["project"]["id"]
    client.patch(f"/api/projects/{pid}", json={"config": {"backend": "scripted"}})

    # LRC mode without times → explicit error, not a silent downgrade
    bad = client.post(f"/api/projects/{pid}/lyrics/parse", json={"text": "きみと\n", "origin": "paste"}).json()
    assert bad["error"] and bad["preview_id"] is None

    prev = client.post(f"/api/projects/{pid}/lyrics/parse",
                       json={"text": LRC, "origin": "upload", "filename": "a.lrc"}).json()
    view = client.post(f"/api/projects/{pid}/lyrics/apply", json={"preview_id": prev["preview_id"]}).json()
    assert len(view["view"]["effective_starts"]) == 2

    wav = _wav(tmp_path / "s.wav")
    with open(wav, "rb") as f:
        r = client.post(f"/api/projects/{pid}/audio", files={"file": ("s.wav", f, "audio/wav")},
                        data={"role": "original"})
    assert r.status_code == 200, r.text
    asset_id = r.json()["view"]["audio"]["original"]["asset_id"]
    assert client.get(f"/api/projects/{pid}/audio/{asset_id}/playback.wav").status_code == 200
    pk = client.get(f"/api/projects/{pid}/audio/{asset_id}/peaks?per_second=100").json()
    assert abs(len(pk["maxs"]) - 600) <= 2

    line_id = view["project"]["lyrics"]["lines"][0]["id"]
    v = client.post(f"/api/projects/{pid}/calibration/mark", json={"line_id": line_id, "marked_ms": 1000}).json()
    assert v["project"]["calibration"]["user_shift_ms"] == 0

    job = client.post(f"/api/projects/{pid}/align", json={}).json()
    done = _wait(client, job)
    assert done["status"] == "succeeded", done
    rid = done["output"]["result_id"]
    res = client.get(f"/api/projects/{pid}/results/{rid}").json()
    uid = res["units"][0]["unit_id"]
    ut = client.put(f"/api/projects/{pid}/results/{rid}/units/{uid}",
                    json={"start_ms": 995, "end_ms": 1205, "locked": True}).json()
    assert ut["start_ms"] == 995 and ut["model_start_ms"] is not None
    bad_edit = client.put(f"/api/projects/{pid}/results/{rid}/units/{uid}", json={"start_ms": 1300, "end_ms": 1200})
    assert bad_edit.status_code == 400
    ut = client.post(f"/api/projects/{pid}/results/{rid}/units/{uid}/restore", json={"manual": None}).json()
    assert ut["manual"] is None

    exp = client.get(f"/api/projects/{pid}/export/lrc-unit").json()
    assert exp["content"].startswith("[ti:test]")
    dl = client.get(f"/api/projects/{pid}/export/alignment?download=1")
    assert "attachment" in dl.headers["content-disposition"]

    # mixing without stems is refused clearly
    assert client.post(f"/api/projects/{pid}/mix/export", json={"vocal_keep_pct": 20}).status_code == 400
    # the UI is served
    assert client.get("/").status_code in (200, 404)


def test_prepared_and_result_json_roundtrip(tmp_path):
    h = _project(tmp_path, "plain")
    r = S.run_align(h)
    prepared = S.export(h, "prepared").content
    alignment = S.export(h, "alignment").content
    h2 = S.create_dir(tmp_path / "p2", "t2", "plain")
    pv = S.parse_lyrics(h2, prepared, origin="upload", filename="prepared.json")
    assert pv["detected"] == "json-prepared" and pv["error"] is None
    S.apply_lyrics(h2, pv["preview_id"])
    assert [u.id for u in h2.project.lyrics.lines[0].units()] == [u.id for u in h.project.lyrics.lines[0].units()]
    S.add_audio(h2, tmp_path / "song.wav", "original")
    imported = S.import_result_json(h2, alignment)
    assert imported.units[0].start_ms == r.units[0].start_ms
    # routing hints for non-lyrics JSON
    assert S.parse_lyrics(h2, alignment)["route"] == "json-alignment"


def test_separation_stores_each_stems_own_sync_report(tmp_path, monkeypatch):
    from kara_align.audio import separation as sep_mod

    h = _project(tmp_path, "plain")

    def fake_separate(src, out_dir, preset, cancel=None, progress=None, device="auto", stall_s=None):
        v, i = out_dir / "v.wav", out_dir / "i.wav"
        _wav(v)
        _wav(i)
        report = {"model_filename": "m.ckpt", "audio_separator_version": "0.30.2",
                  "sync": {"vocals": {"role": "vocals", "ok": True, "lag_ms": 0.0},
                           "instrumental": {"role": "instrumental", "ok": False, "lag_ms": 0.0}}}
        return sep_mod.SeparationOutput(v, i, report)

    monkeypatch.setattr(sep_mod, "separate", fake_separate)
    S.run_separation(h, "melband-roformer")
    reports = {a.role: a.sync_report for a in h.project.audio if a.role != "original"}
    assert reports["vocals"]["role"] == "vocals" and reports["vocals"]["ok"] is True
    assert reports["instrumental"]["role"] == "instrumental" and reports["instrumental"]["ok"] is False


def test_calibration_checks_and_mismatch_warning(tmp_path):
    h = _project(tmp_path, "lrc")
    first, second = [ln.id for ln in h.project.lyrics.sung_lines()]
    S.calibration_op(h, "mark", line_id=first, marked_ms=1000)
    S.calibration_op(h, "check", line_id=second, marked_ms=3040)
    cal = S.open_dir(h.dir).project.calibration  # persisted and loadable
    assert [(c.line_id, c.residual_ms) for c in cal.checks] == [(second, 40)]
    assert not S.project_view(h)["view"]["calibration_issues"]
    S.calibration_op(h, "check", line_id=second, marked_ms=3900)  # replaces, now way off
    view = S.project_view(h)["view"]
    assert len(h.project.calibration.checks) == 1
    assert any(i["severity"] == "warning" for i in view["calibration_issues"])


def test_deleting_a_closing_line_keeps_where_the_last_line_ends(tmp_path):
    from fastapi.testclient import TestClient

    from kara_align.align.calibration import effective_line_ends
    from kara_align.web.server import create_app

    client = TestClient(create_app(tmp_path / "projects"))
    pid = client.post("/api/projects", json={"name": "d", "mode": "lrc"}).json()["project"]["id"]
    prev = client.post(f"/api/projects/{pid}/lyrics/parse", json={"text": LRC + "[00:05.20](終わり)\n", "origin": "paste"}).json()
    lines = client.post(f"/api/projects/{pid}/lyrics/apply", json={"preview_id": prev["preview_id"]}).json()["project"]["lyrics"]["lines"]
    last, closing = lines[-2]["id"], lines[-1]["id"]
    v = client.post(f"/api/projects/{pid}/calibration/mark", json={"line_id": closing, "marked_ms": 4750}).json()
    shift = v["project"]["calibration"]["user_shift_ms"]
    assert v["project"]["calibration"]["reference_line_id"] == closing
    r = client.delete(f"/api/projects/{pid}/lines/{closing}")
    assert r.status_code == 200, r.text
    assert [ln["text"] for ln in r.json()["project"]["lyrics"]["lines"]][-2:] == ["きみと", "あるいた"]
    h = S.open_dir(tmp_path / "projects" / pid)
    # its time is where the line before it ends; the calibration keeps its shift
    assert h.project.lyrics.lines[-1].imported_end_ms == 5200
    cal = h.project.calibration
    assert cal.user_shift_ms == shift and cal.reference_line_id is None
    assert effective_line_ends(h.project.lyrics, cal)[last] == 5200 - 500 + shift
    # deleting あるいた: きみと ends where it began; an unknown line is an error
    client.delete(f"/api/projects/{pid}/lines/{last}")
    h = S.open_dir(tmp_path / "projects" / pid)
    assert h.project.lyrics.lines[-1].imported_end_ms == 3500
    assert client.delete(f"/api/projects/{pid}/lines/nope").status_code in (400, 404)


def test_lrc_lines_are_checked_against_a_decode_without_the_times(tmp_path):
    """A line the LRC times 2.5 s late (its window starts after it is sung, the safeguards off): the decode
    without the lyrics' times disagrees; reported, its placement kept as a candidate; adopting it settles
    the report and the line's LRC anchor and window no longer judge it."""
    from kara_align.align.runner import PLAIN_CHECK_LABEL

    h = S.create_dir(tmp_path / "proj", "t", "lrc")
    S.update_settings(h, config={"backend": "scripted", "decode": {"joint_context_lines": 0},
                                 "retry": {"enabled": False}})
    pv = S.parse_lyrics(h, "[offset:500]\n[00:01.50]きみと\n[00:06.00]あるいた\n", origin="paste")
    S.apply_lyrics(h, pv["preview_id"])
    S.add_audio(h, _wav(tmp_path / "song.wav"), "original")
    first, second = h.project.lyrics.sung_lines()
    S.calibration_op(h, "mark", line_id=first.id, marked_ms=1000)
    r = S.run_align(h)
    found = [i for i in r.issues if i.code == "mode_disagree"]
    assert [i.line_id for i in found] == [second.id] and found[0].data["diff_ms"] <= -1000
    cand = next(c for c in r.candidates if c.label == PLAIN_CHECK_LABEL)
    assert cand.line_id == second.id and abs(cand.units[0].start_ms - 3000) <= 45
    adopted = S.adopt_lines(h, r.id, [second.id], candidate_id=cand.id)
    assert not [i for i in adopted.issues if i.line_id == second.id and i.code in ("mode_disagree", "anchor_deviation",
                                                                                     "window_edge")]
    assert abs(next(u for u in adopted.units if u.line_id == second.id).start_ms - 3000) <= 45
    # off: no second decode, no report
    r2 = S.run_align(h, config={"checks": {"cross_check_ms": 0}})
    assert not [i for i in r2.issues if i.code == "mode_disagree"]


def test_independent_voice_retime_http(tmp_path):
    import shutil
    from fastapi.testclient import TestClient
    from kara_align.web.server import create_app

    h = _project(tmp_path, "plain")
    first, second = h.project.lyrics.sung_lines()
    S.set_line_voices(h, [second.id], "和声")
    result = S.run_align(h)
    pid = h.project.id
    root = tmp_path / "root"
    root.mkdir()
    shutil.move(str(h.dir), str(root / pid))
    api = f"/api/projects/{pid}"
    base = f"{api}/results/{result.id}"
    before = [u for u in result.units if u.line_id == first.id]
    other = next(u for u in result.units if u.line_id == second.id)
    with TestClient(create_app(root)) as client:
        both = {"unit_ids": [before[0].unit_id, other.unit_id], "start_ms": 1000}
        assert client.post(base + "/units/retime", json=both).status_code == 400
        path = base + f"/lines/{second.id}/retime"
        response = client.post(path, json={"start_ms": 1100})
        assert response.status_code == 200, response.text
        assert response.json()["units"][0]["start_ms"] == 1100
        changed = client.post(api + "/lines/voice", json={"line_ids": [second.id], "voice": "main"})
        assert changed.status_code == 200, changed.text
        assert client.post(path, json={"start_ms": 1200}).status_code == 409
    saved = S.open_dir(root / pid).project.result(result.id)
    assert [u for u in saved.units if u.line_id == first.id] == before
    assert next(u for u in saved.units if u.line_id == second.id).start_ms == 1100


@pytest.mark.parametrize("bounds", [(3001, 3900), (3000, 3899), (3000, 3900), (3020, 3880)])
def test_bounded_rerun_uses_only_complete_frames(tmp_path, bounds):
    h = _project(tmp_path, "plain")
    lid = h.project.lyrics.sung_lines()[1].id
    part = S.run_align(h, line_ids=[lid], line_bounds={lid: bounds}, force_line_ids=[lid])
    assert all(u.status == "ok" and bounds[0] <= u.start_ms < u.end_ms <= bounds[1] for u in part.units)
    tiny = S.run_align(h, line_ids=[lid], line_bounds={lid: (3001, 3021)}, force_line_ids=[lid])
    assert all(u.status == "failed" and "帧数不足" in u.reason for u in tiny.units)


def test_bounded_rerun_preserves_hard_anchor(tmp_path):
    from kara_align.models import LineAnchor

    h = _project(tmp_path, "lrc")
    line = h.project.lyrics.sung_lines()[1]
    line.anchor = LineAnchor(abs_ms=3000, tolerance_ms=81)
    full = S.run_align(h)
    with pytest.raises(S.ServiceError, match="硬锚点"):
        S.run_align(h, line_ids=[line.id], line_bounds={line.id: (3400, 3900)}, force_line_ids=[line.id])
    part = S.run_align(h, line_ids=[line.id], line_bounds={line.id: (3081, 3900)}, force_line_ids=[line.id])
    assert all(u.status == "failed" and "硬锚点" in u.reason for u in part.units)
    part = S.run_align(h, line_ids=[line.id], line_bounds={line.id: (3061, 3900)}, force_line_ids=[line.id])
    S.adopt_lines(h, full.id, [line.id], from_result_id=part.id, override_locked=True)
    saved = S.open_dir(h.dir).project.result().lines[1]
    assert saved.anchor_kind == "hard" and saved.anchor_ms == 3000 and saved.start_ms == 3080


@pytest.mark.parametrize("bad", ["failed", "missing", "invalid", "duplicate", "other-parent"])
def test_rejects_entire_invalid_adoption(tmp_path, bad):
    from kara_align.project import edits

    h = _project(tmp_path, "plain")
    target = S.run_align(h)
    ids = [line.line_id for line in target.lines]
    edits.set_manual(target, target.units[0].unit_id, 910, 1210)
    part = S.run_align(h, line_ids=ids, line_bounds=dict(zip(ids, [(900, 1900), (2950, 3950)])),
                       force_line_ids=ids)
    if bad == "failed":
        part.units[-1].status = "failed"
    elif bad == "missing":
        part.units.pop()
    elif bad == "invalid":
        part.units[-1].end_ms = part.units[-1].start_ms
    elif bad == "duplicate":
        part.units.append(part.units[-1])
    else:
        part.parent_result_id = "another"
    h.save()
    before = target.model_dump()
    with pytest.raises(S.ServiceError):
        S.adopt_lines(h, target.id, ids, from_result_id=part.id, override_locked=True)
    assert target.model_dump() == before == S.open_dir(h.dir).project.result().model_dump()


def test_adoption_rejects_changed_parent_and_preserves_history_after_rerun(tmp_path):
    from kara_align.project import edits

    h = _project(tmp_path, "plain")
    target = S.run_align(h)
    lid = target.lines[1].line_id
    uid = target.units[3].unit_id

    def rerun():
        return S.run_align(h, line_ids=[lid], line_bounds={lid: (2950, 3950)}, force_line_ids=[lid])

    old = rerun()
    edits.set_manual(target, uid, 2910, 3170, note="修改")
    h.save()
    with pytest.raises(S.ServiceError, match="已修改"):
        S.adopt_lines(h, target.id, [lid], from_result_id=old.id, override_locked=True)
    part = rerun()
    h = S.open_dir(h.dir)
    S.adopt_lines(h, target.id, [lid], from_result_id=part.id, override_locked=True)
    saved = S.open_dir(h.dir).project.result()
    unit = saved.units[3]
    assert unit.manual is None
    assert [m.note for m in unit.manual_history] == ["修改", "按边界重排替换前"]
    edits.restore_manual(saved, uid, unit.manual_history[-1].model_dump())
    assert (unit.start_ms, unit.end_ms, unit.locked) == (2910, 3170, True)


def test_review_reseparation_and_reruns_use_displayed_result(tmp_path, monkeypatch):
    from kara_align.audio.io import load_audio, write_stem
    from kara_align.audio.separation import SeparationOutput
    from kara_align.project import edits

    h = _project(tmp_path, "plain")
    for role in ("vocals", "instrumental"):
        S.add_audio(h, _wav(tmp_path / f"{role}.wav"), role)
    displayed = S.run_align(h, audio_role="vocals")
    # The review result stays valid after choosing another kept vocal stem.
    S.add_audio(h, _wav(tmp_path / "different.wav", sr=16000), "vocals")
    assert h.project.asset("vocals").id != displayed.snapshot.audio_asset_id
    active = S.run_align(h)
    lid = displayed.lines[0].line_id
    edits.retime_line(displayed, lid, 4500, 5200)
    h.save()
    assert S.line_span_ms(h, lid) == (1000, 1700)
    assert S.line_span_ms(h, lid, displayed.id) == (4500, 5200)
    part = S.run_align(h, line_ids=[lid], parent_result_id=displayed.id,
                       line_bounds={lid: (4500, 5200)}, force_line_ids=[lid])
    assert part.parent_result_id == displayed.id and part.snapshot.audio_role == "vocals"
    assert part.snapshot.audio_asset_id == displayed.snapshot.audio_asset_id
    assert h.project.result().id == active.id
    with pytest.raises(S.ServiceError, match="时间已变化"):
        S.validate_lines_reseparate(h, [lid], "original", "melband-roformer",
                                    result_id=active.id, expected_spans={lid: (4500, 5200)})

    def separate(input_path, out_dir, preset, **kwargs):
        audio, sr = load_audio(input_path)
        vocals = write_stem(out_dir / "vocals", audio, sr)
        inst = write_stem(out_dir / "instrumental", audio, sr)
        return SeparationOutput(vocals, inst, {"model_filename": preset, "config": {}})

    def edit_at_commit(frac, message):
        if message == "保存并更新分轨":
            edits.retime_line(displayed, lid, 4600, 5300)

    monkeypatch.setattr("kara_align.audio.separation.separate", separate)
    before = [a.id for a in h.project.audio]
    with pytest.raises(S.ServiceError, match="时间已变化"):
        S.reseparate_lines(h, [lid], "original", "melband-roformer", progress=edit_at_commit,
                           result_id=displayed.id, expected_spans={lid: (4500, 5200)})
    assert [a.id for a in h.project.audio] == before


def test_sequence_restores_diagnostics_atomically_across_interleaved_voices(tmp_path):
    import shutil

    from fastapi.testclient import TestClient

    from kara_align.project import edits
    from kara_align.web.server import create_app

    h = _project(tmp_path, "plain")
    pv = S.parse_lyrics(h, "きみと\nきみと\nあるいた", origin="paste")
    S.apply_lyrics(h, pv["preview_id"])
    first, other, second = h.project.lyrics.sung_lines()
    other.voice = "harmony"
    result = S.run_align(h)
    units = [u for u in result.units if u.line_id == first.id]
    for u, (s, e) in zip(units, [(1000, 1600), (1500, 1900), (1800, 2000)]):
        edits.set_manual(result, u.unit_id, s, e)
    manuals = {u.unit_id: u.manual.model_dump() for u in units}
    h.save()
    root, pid = tmp_path / "workspace", h.project.id
    root.mkdir()
    shutil.move(str(h.dir), str(root / pid))
    prefix = f"/api/projects/{pid}/results/{result.id}/lines/{first.id}"
    with TestClient(create_app(root)) as client:
        aligned = client.post(prefix + "/align-sequence", json={"start_ms": 2200}).json()
        assert [i["line_id"] for i in aligned["issues"] if i["code"] == "line_overlap"] == [second.id]
        assert "line_overlap" in aligned["lines"][2]["flags"]
        bad = {**manuals, units[-1].unit_id: {"start_ms": 300, "end_ms": 100}}
        assert client.post(prefix + "/restore", json={"manuals": bad}).status_code == 400
        saved = S.open_dir(root / pid).project.result()
        assert saved.lines[0].start_ms == 2200
        restored = client.post(prefix + "/restore", json={"manuals": manuals}).json()
        assert sum(i["code"] == "unit_overlap" for i in restored["issues"]) == 2
        assert not any(i["code"] == "line_overlap" for i in restored["issues"])
        assert "line_overlap" not in restored["lines"][2]["flags"]
        saved = S.open_dir(root / pid).project.result()
        assert saved.lines[0].start_ms == 1000 and saved.lines[0].end_ms == 2000
        assert [i.model_dump(mode="json") for i in saved.issues] == restored["issues"]


@pytest.mark.parametrize("start_ms", [2500, 2501, 3000])
def test_calibrated_overlap_keeps_end_on_the_correct_line(tmp_path, start_ms):
    from kara_align.lyrics.parse import parse_lyrics_text
    from kara_align.models import LineAnchor

    h = _project(tmp_path, "lrc")
    pv = S.parse_lyrics(h, "[00:01.00]きみと\n[00:02.00]\n[00:03.00]あるいた\n[00:04.00]\n", origin="paste")
    S.apply_lyrics(h, pv["preview_id"])
    h.project.lyrics.sung_lines()[0].anchor = LineAnchor(abs_ms=start_ms)
    output = S.export(h, "lrc-calibrated")
    doc = parse_lyrics_text(output.content, mode="lrc").doc
    assert [(ln.text, ln.imported_start_ms, ln.imported_end_ms) for ln in doc.sung_lines()] == [
        ("きみと", start_ms, start_ms + 1000), ("あるいた", 3000, 4000),
    ]


def test_calibrated_overlap_warns_for_untimed_continuation(tmp_path):
    from kara_align.lyrics.parse import parse_lyrics_text
    from kara_align.models import LineAnchor

    h = _project(tmp_path, "lrc")
    pv = S.parse_lyrics(h, "[00:01.00]きみ\nと\n[00:02.00]\n[00:03.00]あるいた\n", origin="paste")
    S.apply_lyrics(h, pv["preview_id"])
    h.project.lyrics.sung_lines()[0].anchor = LineAnchor(abs_ms=2500)
    output = S.export(h, "lrc-calibrated")
    assert any("结束标记" in w for w in output.warnings)
    assert parse_lyrics_text(output.content, mode="lrc").doc.sung_lines()[-1].imported_end_ms is None


@pytest.mark.parametrize("change", ["move-anchor", "shift-candidate", "edit-tolerance"])
def test_bounded_rerun_rechecks_source_and_anchor_before_overwriting(tmp_path, change):
    from kara_align.project import edits

    h = _project(tmp_path, "lrc" if change == "shift-candidate" else "plain")
    lid = h.project.lyrics.sung_lines()[1].id
    S.set_line_anchor(h, lid, 3000)
    target = S.run_align(h)
    part = S.run_align(h, line_ids=[lid], line_bounds={lid: (2950, 3950)}, force_line_ids=[lid])
    assert all(u.status == "ok" for u in part.units)
    if change == "shift-candidate":
        edits.retime_line(part, lid, 4400, 5300)
    elif change == "edit-tolerance":
        S.set_line_anchor(h, lid, 3000, tolerance_ms=60)
    else:
        S.set_line_anchor(h, lid, 4000)
    h.save()
    before = target.model_dump()
    with pytest.raises(S.ServiceError, match="硬锚点"):
        S.adopt_lines(h, target.id, [lid], from_result_id=part.id, override_locked=True)
    assert S.open_dir(h.dir).project.result().model_dump() == before


def test_adoption_validates_result_after_preserving_locks(tmp_path):
    from kara_align.project import edits
    from kara_align.models import Candidate

    h = _project(tmp_path, "plain")
    target = S.run_align(h)
    last = target.units[-1]
    edits.set_lock(target, last.unit_id, True)
    units = [u.model_copy(deep=True, update={"start_ms": u.start_ms + 1200, "end_ms": u.end_ms + 1200})
             for u in target.units if u.line_id == last.line_id]
    candidate = Candidate(line_id=last.line_id, label="base", units=units)
    target.candidates.append(candidate)
    h.save()
    before = target.model_dump()
    with pytest.raises(S.ServiceError, match="锁定时间冲突"):
        S.adopt_lines(h, target.id, [last.line_id], candidate_id=candidate.id)
    assert S.open_dir(h.dir).project.result().model_dump() == before


@pytest.mark.parametrize("legacy", ["none", "unlocked", "locked"])
def test_lock_and_sequence_undo_preserve_adopted_time_after_unlock(tmp_path, legacy):
    from kara_align.project import edits

    h = _project(tmp_path, "plain")
    target = S.run_align(h)
    lid, uid = target.lines[0].line_id, target.units[0].unit_id
    edits.set_manual(target, uid, 500, 800)
    unlocked = edits.set_lock(target, uid, False).manual
    history = list(target.units[0].manual_history)
    part = S.run_align(h, line_ids=[lid])
    S.adopt_lines(h, target.id, [lid], from_result_id=part.id)
    unit = target.units[0]
    assert unit.manual is None and "manual" not in unit.flags
    assert unit.manual_history == history
    assert (unit.start_ms, unit.end_ms) == (1000, 1200)
    if legacy != "none":
        unit.manual = unlocked.model_copy(update={"locked": legacy == "locked"})
    h.save()
    h = S.open_dir(h.dir)
    if legacy == "locked":
        # No additional lock click is necessary for an already confirmed time.
        target = S.run_align(h)
        locked = target.units[0]
    else:
        target = h.project.result()
        locked = edits.set_lock(target, uid, True)
    assert locked.locked and (locked.manual.start_ms, locked.manual.end_ms) == (1000, 1200)
    assert locked.manual_history[:len(history)] == history
    before = {u.unit_id: u.manual.model_dump() if u.manual else None for u in target.units if u.line_id == lid}
    S.align_line_sequence(h, target.id, lid, 1300)
    S.restore_line(h, target.id, lid, before)
    h = S.open_dir(h.dir)
    saved = h.project.result().units[0]
    assert (saved.start_ms, saved.end_ms, saved.locked) == (1000, 1200, True)
    rerun = S.run_align(h).units[0]
    assert (rerun.start_ms, rerun.end_ms, rerun.locked) == (1000, 1200, True)
