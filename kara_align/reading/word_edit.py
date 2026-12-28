"""Atomic, conflict checked editing of a line's word boundaries and readings."""

from __future__ import annotations

from typing import Any

from ..models import Line, Segment
from .japanese import to_hiragana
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
    old_spans: list[tuple[int, int, Segment]] = []
    for seg in old:
        end = offset + len(seg.surface)
        old_at[(offset, end)] = seg
        old_spans.append((offset, end, seg))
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
        same_reading = previous and (previous.reading == reading or (previous.lang == "ja" and to_hiragana(reading) == previous.reading))
        if same_reading and (units is None or [u.ruby or u.reading for u in previous.units] == units):
            result.append(previous)
        elif reading:
            seg = previous.model_copy(deep=True) if previous else Segment(surface=surface, lang=word.get("lang") or "ja")
            scratch = Line(text=surface, segments=[seg])
            set_segment_reading(scratch, seg.id, reading, units, confirm=True)
            if previous is None:
                covered = [(start, stop, old_seg) for start, stop, old_seg in old_spans
                           if offset <= start and stop <= end]
                old_units = [u for _, _, old_seg in covered for u in old_seg.units]
                if (covered and covered[0][0] == offset and covered[-1][1] == end
                        and all(covered[i][1] == covered[i + 1][0] for i in range(len(covered) - 1))
                        and [u.reading for u in old_units] == [u.reading for u in seg.units]):
                    for new_unit, old_unit in zip(seg.units, old_units):
                        new_unit.id = old_unit.id
            result.append(seg)
        else:
            if previous and not previous.reading and not previous.units:
                result.append(previous)
            else:
                result.append(Segment(surface=surface, lang=(previous.lang if previous else word.get("lang") or "ja")))
        offset = end
    line.segments = result
