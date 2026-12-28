"""Atomic, conflict checked editing of a line's word boundaries and readings."""

from __future__ import annotations

from typing import Any

from ..models import Line, Segment
from .japanese import to_hiragana, to_katakana
from .prepare import set_segment_reading


def apply_word_edit(line: Line, expected: list[dict[str, Any]], words: list[dict[str, Any]]) -> None:
    if [s.model_dump(mode="json") for s in line.segments] != expected:
        raise ValueError("歌词读音已被其他操作修改，请重新打开编辑器")
    if not words or any(not isinstance(w.get("surface"), str) or not w["surface"] for w in words):
        raise ValueError("每个词组必须有文字")
    if "".join(w["surface"] for w in words) != line.text:
        raise ValueError("词组文字必须与本行歌词完全一致")

    old = line.segments
    result: list[Segment] = []
    offset = 0
    old_at: dict[tuple[int, int], Segment] = {}
    for seg in old:
        end = offset + len(seg.surface)
        old_at[(offset, end)] = seg
        offset = end
    if offset != len(line.text):
        raise ValueError("当前片段与歌词文字不一致")

    offset = 0
    for word in words:
        surface = word["surface"]
        end = offset + len(surface)
        previous = old_at.get((offset, end))
        reading = str(word.get("reading") or "").strip()
        raw_units = word.get("units")
        if raw_units is not None and (not isinstance(raw_units, list) or any(not isinstance(u, str) for u in raw_units)):
            raise ValueError("发音单元格式无效")
        units = [u.strip() for u in raw_units] if raw_units is not None else None
        if units is not None and (not units or any(not u for u in units)):
            raise ValueError("发音单元不能为空")
        if previous:
            # Mirror WordGroupsDialog: compare the written reading, including
            # per-unit ruby. A script change can still reuse acoustic timings.
            displayed = [u.ruby or (to_katakana(u.reading) if previous.katakana else u.reading)
                         for u in previous.units]
            same_spelling = ("".join(displayed) or previous.reading or "") == reading
            if same_spelling and (units is None or displayed == units):
                result.append(previous)
                offset = end
                continue
            if (reading and units is None and previous.lang == "ja"
                    and to_hiragana(reading) == "".join(u.reading for u in previous.units)):
                # The editor clears units when the text changes. Preserve custom
                # grouping when only switching between hiragana and katakana.
                units = []
                pos = 0
                for unit in previous.units:
                    units.append(reading[pos:pos + len(unit.reading)])
                    pos += len(unit.reading)
        if reading:
            seg = previous.model_copy(deep=True) if previous else Segment(surface=surface, lang=word.get("lang") or "ja")
            scratch = Line(text=surface, segments=[seg])
            set_segment_reading(scratch, seg.id, reading, units, confirm=True)
            result.append(seg)
        else:
            if previous and not previous.reading and not previous.units:
                result.append(previous)
            else:
                result.append(Segment(surface=surface, lang=(previous.lang if previous else word.get("lang") or "ja")))
        offset = end
    if equivalent_units(old, result):
        for new, previous_unit in zip((u for s in result for u in s.units), line.units()):
            new.id = previous_unit.id
    line.segments = result


def equivalent_units(old: list[Segment], new: list[Segment]) -> bool:
    """Only rebind existing timings for regrouped kana. Letter alignment can depend on spelling."""
    def signature(segments):
        return [(s.lang, u.reading, u.flags) for s in segments for u in s.units]

    if signature(old) != signature(new):
        return False
    from .japanese import has_latin

    def sensitive(segments):
        return [s for s in segments if s.lang != "ja" or has_latin(s.surface) or s.align_mode != "auto"]

    return sensitive(old) == sensitive(new)
