from kara_align import service as S


def test_confirm_all_readings(tmp_path):
    h = S.create_dir(tmp_path / "p", "t")
    pv = S.parse_lyrics(h, "君と\n空が高い", origin="paste")
    assert pv["error"] is None
    S.apply_lyrics(h, pv["preview_id"])
    lines = h.project.lyrics.lines
    uncertain = [s for ln in lines for s in ln.segments if s.uncertain and not s.confirmed]
    assert uncertain  # rule readings the editor marks as 待确认
    n = S.confirm_all_readings(h)
    assert n == len(uncertain)
    assert all(s.confirmed for s in uncertain)
    # again: nothing left to confirm
    assert S.confirm_all_readings(h) == 0


def test_confirm_all_readings_via_http(tmp_path):
    from fastapi.testclient import TestClient

    from kara_align.web.server import create_app

    c = TestClient(create_app(tmp_path))
    pid = c.post("/api/projects", json={"name": "t", "mode": "plain"}).json()["project"]["id"]
    pv = c.post(f"/api/projects/{pid}/lyrics/parse", json={"text": "君と\n空が高い"}).json()
    assert pv["preview_id"]
    c.post(f"/api/projects/{pid}/lyrics/apply", json={"preview_id": pv["preview_id"]})
    out = c.post(f"/api/projects/{pid}/readings/confirm-all").json()
    assert out["confirmed"] > 0
    segs = [s for ln in out["project"]["lyrics"]["lines"] for s in ln["segments"]]
    assert not [s for s in segs if s["uncertain"] and not s["confirmed"]]
    assert c.post(f"/api/projects/{pid}/readings/confirm-all").json()["confirmed"] == 0
