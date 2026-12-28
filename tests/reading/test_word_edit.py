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
