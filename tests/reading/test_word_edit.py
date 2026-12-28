import pytest

from kara_align.models import Line, Segment, Unit
from kara_align.reading.word_edit import apply_word_edit


def snapshot(line):
    return [s.model_dump(mode="json") for s in line.segments]


def test_split_and_per_kanji_readings_preserve_untouched_units():
    first = Segment(surface="今日", reading="きょう", units=[Unit(reading="きょ"), Unit(reading="う")])
    tail = Segment(surface="は", reading="わ", units=[Unit(reading="わ", surface="は")], confirmed=True)
    line = Line(text="今日は", segments=[first, tail], imported_start_ms=500)
    tail_id, unit_id = tail.id, tail.units[0].id
    apply_word_edit(line, snapshot(line), [
        {"surface": "今", "reading": "いま", "units": ["い", "ま"]},
        {"surface": "日", "reading": "ひ", "units": ["ひ"]},
        {"surface": "は", "reading": "わ", "units": ["わ"]},
    ])
    assert [(s.surface, s.reading) for s in line.segments] == [("今", "いま"), ("日", "ひ"), ("は", "わ")]
    assert (line.segments[-1].id, line.segments[-1].units[0].id) == (tail_id, unit_id)
    assert line.imported_start_ms == 500 and line.text == "今日は"


def test_conflict_and_bad_surface_leave_line_unchanged():
    line = Line(text="君へ", segments=[Segment(surface="君へ", reading="きみへ", units=[Unit(reading="き")])])
    before = snapshot(line)
    with pytest.raises(ValueError, match="完全一致"):
        apply_word_edit(line, before, [{"surface": "君", "reading": "きみ"}])
    assert snapshot(line) == before
    line.segments[0].confirmed = True
    with pytest.raises(ValueError, match="其他操作"):
        apply_word_edit(line, before, [{"surface": "君へ", "reading": "きみへ"}])


def test_merge_preserves_unit_ids_when_reading_is_unchanged():
    line = Line(text="好き", segments=[
        Segment(surface="好", reading="す", units=[Unit(reading="す")]),
        Segment(surface="き", reading="き", units=[Unit(reading="き")]),
    ])
    old_ids = [u.id for s in line.segments for u in s.units]
    apply_word_edit(line, snapshot(line), [{"surface": "好き", "reading": "すき", "units": ["す", "き"]}])
    assert len(line.segments) == 1
    assert [u.id for u in line.segments[0].units] == old_ids


def test_http_per_character_save_conflict_and_undo(tmp_path):
    from fastapi.testclient import TestClient
    from kara_align.web.server import create_app

    with TestClient(create_app(tmp_path)) as client:
        pid = client.post("/api/projects", json={"name": "words", "mode": "plain"}).json()["project"]["id"]
        preview = client.post(f"/api/projects/{pid}/lyrics/parse", json={"text": "今日"}).json()
        project = client.post(f"/api/projects/{pid}/lyrics/apply", json={"preview_id": preview["preview_id"]}).json()["project"]
        line = project["lyrics"]["lines"][0]
        before = line["segments"]
        url = f"/api/projects/{pid}/lines/{line['id']}/words"
        body = {"expected": before, "words": [
            {"surface": "今", "reading": "いま", "units": ["い", "ま"]},
            {"surface": "日", "reading": "ひ", "units": ["ひ"]},
        ]}
        response = client.put(url, json=body)
        assert response.status_code == 200, response.text
        after = response.json()["project"]["lyrics"]["lines"][0]["segments"]
        assert [(s["surface"], s["reading"]) for s in after] == [("今", "いま"), ("日", "ひ")]
        assert client.put(url, json=body).status_code == 409
        restored = client.put(url + "/restore", json={"expected": after, "restore": before})
        assert restored.status_code == 200, restored.text
        assert restored.json()["project"]["lyrics"]["lines"][0]["segments"] == before


def test_script_change_preserves_custom_unit_boundaries_and_ids():
    seg = Segment(surface="運命", reading="うんめい", units=[Unit(reading="うん"), Unit(reading="めい")])
    line = Line(text=seg.surface, segments=[seg])
    for spelling, expected in (("ウンメイ", ["ウン", "メイ"]), ("うんめい", ["うん", "めい"])):
        apply_word_edit(line, snapshot(line), [{"surface": seg.surface, "reading": spelling, "units": None}])
        assert [u.ruby or u.reading for u in line.units()] == expected
        assert [u.id for u in line.units()] == [u.id for u in seg.units]


def test_written_katakana_survives_reopen_without_invalidating_timings(tmp_path, monkeypatch):
    import numpy as np
    import soundfile as sf
    from kara_align import service as S
    from kara_align.align.backends.fake import ScriptedBackend

    monkeypatch.setenv("KARA_ALIGN_HOME", str(tmp_path / "home"))
    h = S.create_dir(tmp_path / "song", "song", mode="lrc")
    S.update_settings(h, config={"backend": "scripted"})
    sf.write(tmp_path / "song.wav", 0.1 * np.sin(np.arange(48000) * 0.1), 16000)
    S.add_audio(h, tmp_path / "song.wav", "original")
    S.apply_lyrics(h, S.parse_lyrics(h, "[00:00.50]運命", origin="paste")["preview_id"])
    S.set_lyrics_language(h, "ja")
    S.calibration_op(h, "confirm-zero")
    monkeypatch.setattr(ScriptedBackend, "default_script", [("unmei", 500, 2400)])
    result = S.run_align(h)
    before = [u.model_dump() for u in result.units]
    assert before and all(u.start_ms is not None for u in result.units)
    line = h.project.lyrics.sung_lines()[0]
    S.set_line_words(h, line.id, snapshot(line), [{"surface": "運命", "reading": "ウンメイ", "units": None}])
    project = S.open_dir(h.dir).project
    word = project.lyrics.line(line.id).segments[0]
    assert word.katakana and "".join(u.ruby for u in word.units) == "ウンメイ"
    assert S.staleness(project, project.result()) is None
    assert [u.model_dump() for u in project.result().units] == before
