"""Lyrics shared between projects: import another project's lyrics and keep them in sync."""

import pytest
from fastapi.testclient import TestClient

from kara_align import service as S
from kara_align.models import Line, LyricsDoc, Segment, SingerSpan, Unit


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("KARA_ALIGN_HOME", str(tmp_path / "home"))


def _line(text, *, reading="", units=(), **kw):
    segs = []
    if reading:
        segs = [Segment(surface=text, reading=reading,
                        units=[Unit(reading=u) for u in (units or (reading,))])]
    return Line(text=text, segments=segs, **kw)


def _source(ws):
    h = ws.create("song", "plain")
    h.project.lyrics = LyricsDoc(language="ja", lines=[
        _line("君の声", reading="きみのこえ", units=("き", "み", "の", "こ", "え"), translation="你的声音",
              singers=[1], countdown=True),
        _line("聞こえる", reading="きこえる", kind="harmony", keep_vocal=True),
        _line("遠くまで", reading="とおくまで"),
    ])
    h.project.lyrics.embedded_shift_ms = -50
    h.save()
    return h


def _target(ws, *, texts=("君の声", "聞こえる", "遠くまで")):
    h = ws.create("arrangement", "plain")
    h.project.lyrics = LyricsDoc(lines=[
        Line(text=t, imported_start_ms=1000 * (i + 1)) for i, t in enumerate(texts)
    ])
    h.save()
    return h


def test_import_copies_readings_translation_and_settings(tmp_path):
    ws = S.Workspace(tmp_path / "projects")
    src, dst = _source(ws), _target(ws)
    report = S.import_lyrics_from_project(dst, src.project)

    p = dst.project
    assert (report["added"], report["updated"]) == (0, 3)
    assert [ln.text for ln in p.lyrics.lines] == ["君の声", "聞こえる", "遠くまで"]
    first = p.lyrics.lines[0]
    assert [u.reading for u in first.segments[0].units] == ["き", "み", "の", "こ", "え"]
    assert first.translation == "你的声音" and first.singers == [1] and first.countdown is True
    assert p.lyrics.lines[1].kind == "harmony" and p.lyrics.lines[1].keep_vocal is True
    # a source without times does not wipe the times this project has
    assert [ln.imported_start_ms for ln in p.lyrics.lines] == [1000, 2000, 3000]
    assert p.lyrics.embedded_shift_ms == -50
    # and the link remembers where the lyrics came from
    assert p.lyrics_link is not None and p.lyrics_link.project_id == src.project.id
    assert p.lyrics_link.auto is True and p.lyrics_link.readings == 3
    assert S.lyrics_link_view(dst, src.project)["stale"] is False
    # reopened from disk the link is still there
    assert ws.get(dst.project.id).project.lyrics_link.project_id == src.project.id


def test_import_shares_the_timeline(tmp_path):
    """Times, anchors and the measured offset come along when the source has them."""
    ws = S.Workspace(tmp_path / "projects")
    src, dst = _source(ws), _target(ws)
    for i, ln in enumerate(src.project.lyrics.lines):
        ln.imported_start_ms = 5000 + 1000 * i
    src.project.lyrics.lines[1].imported_end_ms = 7000
    src.project.calibration.user_shift_ms = 7190
    src.save()

    S.import_lyrics_from_project(dst, src.project)
    p = dst.project
    assert [ln.imported_start_ms for ln in p.lyrics.lines] == [5000, 6000, 7000]
    assert p.lyrics.lines[1].imported_end_ms == 7000
    assert p.calibration.user_shift_ms == 7190 and p.calibration.confirmed is False
    assert p.lyrics_link.timed == 3 and p.lyrics_link.with_times is True


def test_timeline_can_be_left_to_this_project(tmp_path):
    ws = S.Workspace(tmp_path / "projects")
    src, dst = _source(ws), _target(ws)
    for i, ln in enumerate(src.project.lyrics.lines):
        ln.imported_start_ms = 5000 + 1000 * i
    src.project.calibration.user_shift_ms = 7190
    src.save()

    S.import_lyrics_from_project(dst, src.project, with_times=False)
    p = dst.project
    assert [ln.imported_start_ms for ln in p.lyrics.lines] == [1000, 2000, 3000]
    assert p.calibration.user_shift_ms == 0
    assert p.lyrics_link.with_times is False
    # the readings still came
    assert p.lyrics.lines[0].segments[0].units
    # turning it on later shares the times on the next sync
    S.set_lyrics_link(dst, with_times=True)
    report = S.import_lyrics_from_project(dst, src.project, with_times=True)
    assert report["updated"] == 3
    assert [ln.imported_start_ms for ln in dst.project.lyrics.lines] == [5000, 6000, 7000]


def test_a_local_translation_is_not_erased_by_an_empty_one(tmp_path):
    ws = S.Workspace(tmp_path / "projects")
    src, dst = _source(ws), _target(ws)
    S.import_lyrics_from_project(dst, src.project)
    dst.project.lyrics.lines[2].translation = "自己在本地配的翻译"
    dst.save()

    src.project.lyrics.lines[0].translation = "改过的翻译"
    src.save()
    S.import_lyrics_from_project(dst, src.project)
    assert dst.project.lyrics.lines[0].translation == "改过的翻译"
    assert dst.project.lyrics.lines[2].translation == "自己在本地配的翻译"


def test_resync_after_the_source_changed(tmp_path):
    ws = S.Workspace(tmp_path / "projects")
    src, dst = _source(ws), _target(ws)
    S.import_lyrics_from_project(dst, src.project)
    ids = [ln.id for ln in dst.project.lyrics.lines]

    src.project.lyrics.lines[0].segments[0].units[0].reading = "きみ"
    src.project.lyrics.lines.append(_line("新しい行", reading="あたらしい"))
    src.save()
    assert S.lyrics_link_view(dst, src.project)["stale"] is True

    report = S.import_lyrics_from_project(dst, src.project)
    p = dst.project
    assert report["added"] == 1
    assert [ln.text for ln in p.lyrics.lines] == ["君の声", "聞こえる", "遠くまで", "新しい行"]
    # the lines that were already here keep their id and time
    assert [ln.id for ln in p.lyrics.lines[:3]] == ids
    assert [ln.imported_start_ms for ln in p.lyrics.lines[:3]] == [1000, 2000, 3000]
    assert p.lyrics.lines[0].segments[0].units[0].reading == "きみ"
    assert p.lyrics.lines[3].imported_start_ms is None
    assert S.lyrics_link_view(dst, src.project)["stale"] is False


def test_source_lines_inserted_keep_matching_by_line(tmp_path):
    ws = S.Workspace(tmp_path / "projects")
    src, dst = _source(ws), _target(ws)
    S.import_lyrics_from_project(dst, src.project)
    by_text = {ln.text: (ln.id, ln.imported_start_ms) for ln in dst.project.lyrics.lines}

    src.project.lyrics.lines.insert(0, _line("前置き", reading="まえおき"))
    src.save()
    S.import_lyrics_from_project(dst, src.project)

    lines = dst.project.lyrics.lines
    assert [ln.text for ln in lines] == ["前置き", "君の声", "聞こえる", "遠くまで"]
    for text in ("君の声", "聞こえる", "遠くまで"):
        ln = next(x for x in lines if x.text == text)
        assert (ln.id, ln.imported_start_ms) == by_text[text]


def test_lines_added_here_survive_a_resync(tmp_path):
    ws = S.Workspace(tmp_path / "projects")
    src, dst = _source(ws), _target(ws)
    S.import_lyrics_from_project(dst, src.project)
    dst.project.lyrics.lines.append(Line(text="只有这句", imported_start_ms=9000))
    dst.save()

    report = S.import_lyrics_from_project(dst, src.project)
    assert report["kept_local"] == 1
    assert dst.project.lyrics.lines[-1].text == "只有这句"
    assert dst.project.lyrics.lines[-1].imported_start_ms == 9000


def test_singer_spans_and_voice_come_along(tmp_path):
    ws = S.Workspace(tmp_path / "projects")
    src, dst = _source(ws), _target(ws)
    src.project.lyrics.lines[0].singer_spans = [SingerSpan(start=0, end=1, singers=[2])]
    src.project.lyrics.lines[0].voice = "adlib"
    src.save()
    S.import_lyrics_from_project(dst, src.project)
    line = dst.project.lyrics.lines[0]
    assert line.voice == "adlib"
    assert [(s.start, s.end, s.singers) for s in line.singer_spans] == [(0, 1, [2])]


def test_refuses_self_and_a_source_without_lyrics(tmp_path):
    ws = S.Workspace(tmp_path / "projects")
    src, dst = _source(ws), _target(ws)
    with pytest.raises(S.ServiceError, match="自己"):
        S.import_lyrics_from_project(dst, dst.project)
    empty = ws.create("empty", "plain")
    with pytest.raises(S.ServiceError, match="还没有歌词"):
        S.import_lyrics_from_project(dst, empty.project)


def test_unlink_keeps_the_lyrics(tmp_path):
    ws = S.Workspace(tmp_path / "projects")
    src, dst = _source(ws), _target(ws)
    S.import_lyrics_from_project(dst, src.project)
    S.unlink_lyrics(dst)
    p = dst.project
    assert p.lyrics_link is None
    assert [ln.text for ln in p.lyrics.lines] == ["君の声", "聞こえる", "遠くまで"]
    assert all(ln.linked_from is None for ln in p.lyrics.lines)


# ------------------------------------------------------------------ HTTP


@pytest.fixture
def client(tmp_path):
    from kara_align.web.server import create_app

    return TestClient(create_app(tmp_path / "projects"))


def _pasted(client, name, text):
    pid = client.post("/api/projects", json={"name": name, "mode": "plain"}).json()["project"]["id"]
    preview = client.post(f"/api/projects/{pid}/lyrics/parse", json={"text": text}).json()
    client.post(f"/api/projects/{pid}/lyrics/apply", json={"preview_id": preview["preview_id"]})
    return pid


def test_endpoints_import_sync_toggle_and_unlink(client):
    src = _pasted(client, "song", "君の声\n遠くまで\n")
    dst = _pasted(client, "arrangement", "君の声\n遠くまで\n")

    r = client.post(f"/api/projects/{dst}/lyrics/from-project", json={"source_id": src})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["report"]["changed"] is True and body["report"]["lines"] == 2
    assert body["view"]["lyrics_link"]["project_id"] == src
    assert body["view"]["lyrics_link"]["stale"] is False

    r = client.post(f"/api/projects/{dst}/lyrics/sync")
    assert r.status_code == 200 and r.json()["report"] == {"changed": False}

    # the source gains a reading: the sync copies it without asking again
    src_pv = client.get(f"/api/projects/{src}").json()
    line_id = src_pv["project"]["lyrics"]["lines"][0]["id"]
    r = client.patch(f"/api/projects/{src}/lines/{line_id}", json={"translation": "你的声音"})
    assert r.status_code == 200
    assert client.get(f"/api/projects/{dst}").json()["view"]["lyrics_link"]["stale"] is True
    r = client.post(f"/api/projects/{dst}/lyrics/sync")
    assert r.status_code == 200 and r.json()["report"]["changed"] is True
    assert r.json()["project"]["lyrics"]["lines"][0]["translation"] == "你的声音"

    r = client.patch(f"/api/projects/{dst}/lyrics/link", json={"auto": False})
    assert r.status_code == 200 and r.json()["view"]["lyrics_link"]["auto"] is False

    r = client.delete(f"/api/projects/{dst}/lyrics/link")
    assert r.status_code == 200 and r.json()["view"]["lyrics_link"] is None
    assert client.post(f"/api/projects/{dst}/lyrics/sync").status_code == 400


def test_endpoint_reports_a_deleted_source(client):
    src = _pasted(client, "song", "君の声\n")
    dst = _pasted(client, "arrangement", "君の声\n")
    assert client.post(f"/api/projects/{dst}/lyrics/from-project", json={"source_id": src}).status_code == 200
    client.delete(f"/api/projects/{src}")

    info = client.get(f"/api/projects/{dst}").json()["view"]["lyrics_link"]
    assert info["missing"] is True
    r = client.post(f"/api/projects/{dst}/lyrics/sync")
    assert r.status_code == 200 and r.json()["report"] == {"changed": False, "missing": True}
