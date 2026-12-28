"""Export formats.

``alignment.json`` is the complete standard output; every other format may
lose information and returns explicit loss warnings.  Times written here are
already absolute on the original audio timeline — exports never add an offset
again.
"""

from __future__ import annotations

import csv
import io
import json
from dataclasses import dataclass, field
from typing import Optional

from ..models import (
    FMT_PREPARED, SCHEMA_VERSION, AlignmentResult, Calibration, LyricsDoc, Project, UnitTiming,
)

EXPORT_FORMATS = {
    "alignment": ("alignment.json", "application/json", "标准结果（完整信息）"),
    "prepared": ("prepared.json", "application/json", "可编辑的歌词与读音"),
    "project": ("project.json", "application/json", "完整项目文件"),
    "csv": ("alignment.csv", "text/csv", "逐单元 CSV"),
    "lrc-line": ("aligned-line.lrc", "text/plain", "模型对齐后聚合的行级 LRC"),
    "lrc-unit": ("aligned-unit.lrc", "text/plain", "模型对齐后的逐单元（增强）LRC"),
    "lrc-calibrated": ("calibrated.lrc", "text/plain", "仅校准原锚点的 LRC（已清除 offset）"),
    "karaoke-ass": ("karaoke.ass", "text/plain", "卡拉OK字幕 ASS（使用“卡拉OK字幕”页的样式）"),
}


@dataclass
class ExportOutput:
    filename: str
    media_type: str
    content: str
    warnings: list[str] = field(default_factory=list)


def fmt_lrc_ts(ms: int) -> str:
    """``[mm:ss.xx]`` body; centiseconds rounded half-up from integer ms."""
    if ms < 0:
        raise ValueError("LRC 不能表示负时间")
    cs = (ms + 5) // 10
    m, rem = divmod(cs, 6000)
    s, c = divmod(rem, 100)
    return f"{m:02d}:{s:02d}.{c:02d}"


def _lines_payload(doc: LyricsDoc) -> list[dict]:
    return [ln.model_dump(mode="json") for ln in doc.lines]


def _result_warnings(project: Project, result: AlignmentResult) -> list[str]:
    """What every export made from a result has to say: outdated, partial, lines left out."""
    warnings = []
    if result.stale:
        warnings.append(f"该结果已过期：{result.stale_reason or '输入已修改'}")
    if not result.coverage.full:
        warnings.append("该结果仅覆盖部分歌词（见 coverage）")
    after = next((i for i in result.issues if i.code == "lines_after_audio"), None)
    if after is not None:
        n = len(after.data.get("line_ids") or [])
        warnings.append(f"{n} 行歌词的时间在音频结束之后，没有对齐，未包含在导出中")
    return warnings


def export_alignment(project: Project, result: AlignmentResult) -> ExportOutput:
    payload = result.model_dump(mode="json")
    payload["lyrics"] = {
        "language": project.lyrics.language,
        "meta": project.lyrics.meta.model_dump(mode="json"),
        "lines": _lines_payload(project.lyrics),
    }
    payload["audio"] = [a.model_dump(mode="json", exclude={"path"}) for a in project.audio]
    warnings = _result_warnings(project, result)
    return ExportOutput("alignment.json", "application/json",
                        json.dumps(payload, ensure_ascii=False, indent=2), warnings)


def export_prepared(project: Project) -> ExportOutput:
    doc = project.lyrics
    payload = {
        "format": FMT_PREPARED,
        "version": SCHEMA_VERSION,
        "language": doc.language,
        "meta": doc.meta.model_dump(mode="json"),
        "embedded_offset_raw": doc.embedded_offset_raw,
        "embedded_shift_ms": doc.embedded_shift_ms,
        "embedded_offset_note": doc.embedded_offset_note,
        "calibration": project.calibration.model_dump(mode="json"),
        "lines": _lines_payload(doc),
    }
    return ExportOutput("prepared.json", "application/json", json.dumps(payload, ensure_ascii=False, indent=2))


def _unit_index(project: Project) -> dict[str, tuple[int, str, str]]:
    idx = {}
    for li, ln in enumerate(project.lyrics.lines):
        for seg in ln.segments:
            for u in seg.units:
                idx[u.id] = (li, seg.surface, u.surface)
    return idx


def export_csv(project: Project, result: AlignmentResult) -> ExportOutput:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["line_index", "line_id", "line_text", "segment_surface", "unit_id", "unit_surface", "reading",
                "start_ms", "end_ms", "status", "reason", "model_start_ms", "model_end_ms",
                "manual_locked", "tail_method", "flags"])
    idx = _unit_index(project)
    texts = {ln.id: ln.text for ln in project.lyrics.lines}
    for ut in result.units:
        li, seg_surface, unit_surface = idx.get(ut.unit_id, (-1, "", ""))
        w.writerow([li, ut.line_id, texts.get(ut.line_id, ""), seg_surface, ut.unit_id, unit_surface, ut.reading,
                    _blank(ut.start_ms), _blank(ut.end_ms), ut.status, ut.reason or "",
                    _blank(ut.model_start_ms), _blank(ut.model_end_ms),
                    "1" if ut.locked else "", ut.tail.method if ut.tail else "", ";".join(ut.flags)])
    warnings = (["CSV 不包含锚点、候选、问题列表与模型信息；完整信息请使用 alignment.json"]
                + _result_warnings(project, result))
    return ExportOutput("alignment.csv", "text/csv", buf.getvalue(), warnings)


def _blank(v: Optional[int]) -> str:
    return "" if v is None else str(v)


def _line_units(result: AlignmentResult) -> dict[str, list[UnitTiming]]:
    out: dict[str, list[UnitTiming]] = {}
    for ut in result.units:
        out.setdefault(ut.line_id, []).append(ut)
    return out


def _meta_tags(doc: LyricsDoc) -> list[str]:
    import re

    tags = []
    for key, val in (("ti", doc.meta.title), ("ar", doc.meta.artist), ("al", doc.meta.album)):
        # one tag per line, ended by the first "]": line breaks become spaces, brackets are dropped
        val = " ".join(re.sub(r"[\[\]]", "", val or "").split())
        if val:
            tags.append(f"[{key}:{val}]")
    return tags


def export_lrc_line(project: Project, result: AlignmentResult) -> ExportOutput:
    """Line LRC aggregated from the model alignment (first aligned unit start)."""
    by_line = _line_units(result)
    out = _meta_tags(project.lyrics)
    warnings = ["行级 LRC 无法表达单元时间、终点、读音映射与失败原因"] + _result_warnings(project, result)
    missing = []
    for ln in project.lyrics.lines:
        if ln.id not in by_line:
            continue
        starts = [u.start_ms for u in by_line[ln.id] if u.start_ms is not None]
        if not starts:
            missing.append(ln.text)
            continue
        out.append(f"[{fmt_lrc_ts(min(starts))}]{ln.text}")
    if missing:
        warnings.append(f"{len(missing)} 行没有可用时间，已从 LRC 中省略（详见 alignment.json）")
    return ExportOutput("aligned-line.lrc", "text/plain", "\n".join(out) + "\n", warnings)


def export_lrc_unit(project: Project, result: AlignmentResult) -> ExportOutput:
    """Enhanced LRC: ``[line]<t>text<t>text…<end>``.

    Units of one segment that has no 1:1 surface mapping (e.g. kanji with a
    multi-mora reading) are written as one timed chunk for the segment.
    """
    timings = {u.unit_id: u for u in result.units}
    out = _meta_tags(project.lyrics)
    warnings = (["增强 LRC 以片段为单位合并多拍汉字读音；无法表达读音、间隙与失败原因"]
                + _result_warnings(project, result))
    gaps = 0
    for ln in project.lyrics.lines:
        if not any(u.id in timings for u in ln.units()):
            continue
        parts: list[str] = []
        line_start: Optional[int] = None
        last_end: Optional[int] = None
        pending_text = ""
        for seg in ln.segments:
            if not seg.units:
                pending_text += seg.surface
                continue
            one_to_one = all(u.surface for u in seg.units) and "".join(u.surface for u in seg.units) == seg.surface
            chunks = ([(u.surface, [u]) for u in seg.units] if one_to_one else [(seg.surface, seg.units)])
            for text, units in chunks:
                ts = [timings.get(u.id) for u in units]
                starts = [t.start_ms for t in ts if t and t.start_ms is not None]
                ends = [t.end_ms for t in ts if t and t.end_ms is not None]
                if not starts:
                    gaps += 1
                    pending_text += text
                    continue
                st = min(starts)
                if line_start is None:
                    line_start = st
                    parts.append(pending_text)
                else:
                    parts[-1] += pending_text
                pending_text = ""
                parts.append(f"<{fmt_lrc_ts(st)}>{text}")
                if ends:
                    last_end = max(ends)
        if line_start is None:
            continue
        if pending_text:
            parts[-1] += pending_text
        tail = f"<{fmt_lrc_ts(last_end)}>" if last_end is not None else ""
        out.append(f"[{fmt_lrc_ts(line_start)}]" + "".join(parts) + tail)
    if gaps:
        warnings.append(f"{gaps} 个片段没有时间，文字并入前一个时间标签")
    return ExportOutput("aligned-unit.lrc", "text/plain", "\n".join(out) + "\n", warnings)


def export_lrc_calibrated(project: Project) -> ExportOutput:
    """LRC with calibrated effective line starts; embedded [offset] is removed.

    Re-importing this file therefore never shifts the times again.  Every timed line of the
    imported LRC is written with its calibrated time – also lyric lines excluded from singing,
    credits and the timed blank lines that mark where a line ends before an interlude – and
    untimed lines are kept without a tag, so the file re-imports to the same lines.
    """
    from bisect import bisect_right

    from ..align.calibration import effective_line_ends, effective_ms
    from ..lyrics.lrc import format_lrc_time

    def stamp(value: int) -> str:
        return format_lrc_time(value, "ms" if value % 10 else "cs")

    doc = project.lyrics
    cal = project.calibration
    ends = effective_line_ends(doc, cal)
    out = _meta_tags(doc)
    warnings = ["仅校准了原始行锚点（整体平移），不含模型对齐结果；已清除 [offset]"]
    if not cal.confirmed:
        warnings.append("校准尚未确认")
    # LRC readers sort timed rows before folding blank end markers. A marker following
    # another start would attach to that other row. Equal times retain file order.
    starts = [effective_ms(doc, cal, ln) for ln in doc.lines]
    timed = sorted((ms, i) for i, ms in enumerate(starts) if ms is not None and ms >= 0)

    def overlaps(head: tuple[int, int], end: int) -> bool:
        pos = bisect_right(timed, head)
        return pos < len(timed) and timed[pos] < (end, head[1])

    untimed = dropped = 0
    head = None
    for i, (ln, ms) in enumerate(zip(doc.lines, starts)):
        if ms is not None:
            head = (ms, i) if ms >= 0 and ln.is_sung else None
        if ms is None:
            if ln.text.strip():
                out.append(ln.text)
                untimed += 1
                if ln.imported_end_ms is not None:
                    end = ends.get(ln.id)
                    if head is None or end is None or end <= head[0] or overlaps(head, end):
                        warnings.append(f"行 {ln.id} 没有起点，结束标记可能归到其他行，已省略该结束标记")
                    else:
                        out.append(f"[{stamp(end)}]")
            continue
        if ms < 0:
            if ln.is_sung:
                raise ValueError(f"行 {ln.id} 的校准时间为负，请先修正校准")
            dropped += 1  # a credit / end mark before the audio start
            continue
        start_tag = stamp(ms)
        end = ends.get(ln.id) if ln.imported_end_ms is not None else None
        if end is not None and end > ms and overlaps((ms, i), end):
            # Enhanced LRC explicitly binds the end to this word/line even for simultaneous voices.
            out.append(f"[{start_tag}]<{start_tag}>{ln.text}<{stamp(end)}>")
        else:
            out.append(f"[{start_tag}]{ln.text}")
            if end is not None and end > ms:
                out.append(f"[{stamp(end)}]")
            elif ln.is_sung and ln.imported_end_ms is not None:
                warnings.append(f"行 {ln.id} 的结束标记无法随校准时间还原，已省略")
    if untimed:
        warnings.append(f"{untimed} 行没有时间，按原样写出（不带时间标签）")
    if dropped:
        warnings.append(f"{dropped} 个作者信息 / 空行标记校准后早于音频开头，已省略")
    return ExportOutput("calibrated.lrc", "text/plain", "\n".join(out) + "\n", warnings)


def export(project: Project, fmt: str, result: Optional[AlignmentResult] = None) -> ExportOutput:
    if fmt not in EXPORT_FORMATS:
        raise ValueError(f"未知导出格式: {fmt}")
    if fmt == "prepared":
        return export_prepared(project)
    if fmt == "project":
        return ExportOutput("project.json", "application/json", project.model_dump_json(indent=2))
    if fmt == "lrc-calibrated":
        return export_lrc_calibrated(project)
    result = result or project.result()
    if result is None:
        raise ValueError("没有可导出的对齐结果")
    return {
        "alignment": export_alignment,
        "csv": export_csv,
        "lrc-line": export_lrc_line,
        "lrc-unit": export_lrc_unit,
    }[fmt](project, result)
