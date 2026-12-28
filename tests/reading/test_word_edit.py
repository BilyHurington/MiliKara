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
