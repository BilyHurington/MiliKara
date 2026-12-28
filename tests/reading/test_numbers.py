"""Readings of numbers written in digits: the usual reading, sound changes, other ways they are sung."""

import pytest

from kara_align.reading.numbers import digits_reading, number_reading


@pytest.mark.parametrize("n, reading", [
    (0, "ぜろ"), (4, "よん"), (10, "じゅう"), (11, "じゅういち"), (24, "にじゅうよん"), (100, "ひゃく"),
    (300, "さんびゃく"), (600, "ろっぴゃく"), (800, "はっぴゃく"), (1000, "せん"), (3000, "さんぜん"),
    (8000, "はっせん"), (1999, "せんきゅうひゃくきゅうじゅうきゅう"), (10000, "いちまん"),
    (10_000_000, "いっせんまん"), (120_000_000, "いちおくにせんまん"),
])
def test_number_readings(n, reading):
    assert number_reading(n) == reading


def test_digit_runs():
    assert digits_reading("4") == ("よん", ["よ", "し", "ふぉー"])
    assert digits_reading("24") == ("にじゅうよん", ["にじゅうよ", "にじゅうし"])
    assert digits_reading("17") == ("じゅうなな", ["じゅうしち"])
    assert digits_reading("１００") == ("ひゃく", [])  # full width
    assert digits_reading("0120") == ("ぜろいちにぜろ", [])  # a leading 0: digit by digit
    with pytest.raises(ValueError):
        digits_reading("1a")


@pytest.mark.parametrize("text", ["45%!", "４５％！"])
def test_percentage_is_timed_separately_from_number_and_punctuation(text):
    from kara_align.reading.japanese import rule_segments
    from kara_align.karaoke.ass import build_chunks
    from kara_align.models import KaraokeStyle, Line

    number, percent, punctuation = rule_segments(text)
    assert number.reading == "よんじゅうご"
    assert percent.reading == "ぱーせんと" and percent.uncertain and not punctuation.units
    line = Line(text=text, segments=[number, percent, punctuation])
    times = {u.id: (i * 100, i * 100 + 100) for i, u in enumerate(line.units())}
    chunks = build_chunks(line, times, KaraokeStyle(), {})
    assert "".join(c.base_text for c in chunks) == text
    assert chunks[1].base[0].start == 500 and chunks[1].base[0].end == 1000
    assert chunks[1].ruby_text == "パーセント"


@pytest.mark.parametrize("lang, text, expected", [
    ("zh", "45%", "bai fen zhi si shi wu"),
    ("yue", "４５％", "baak fan zi sei sap ng"),
    ("en", "45%", "forty five percent"),
    ("en", "120.5%", "one hundred twenty point five percent"),
    ("zh", "101", "yi bai ling yi"),
])
def test_numeric_reading_order_matches_language(lang, text, expected):
    from kara_align.reading.prepare import rule_segments_for

    segments = rule_segments_for(text, lang)
    assert "".join(s.surface for s in segments) == text
    assert [u.reading for s in segments for u in s.units] == expected.split()


def test_symbols_can_be_sung_or_silent_across_rule_refresh():
    from kara_align.models import Line
    from kara_align.reading.prepare import prepare_line, set_segment_reading

    line = prepare_line(Line(text="45% + 愛"), "ja")
    percent = next(s for s in line.segments if s.surface == "%")
    plus = next(s for s in line.segments if s.surface == "+")
    set_segment_reading(line, percent.id, "")
    set_segment_reading(line, plus.id, "plus")
    prepare_line(line, "ja")
    assert percent.confirmed and not percent.units
    assert plus.lang == "en" and plus.units[0].reading == "plus"
    assert "".join(s.surface for s in line.segments) == line.text
    assert percent in line.segments and plus in line.segments
