"""Manual corrections on an alignment result.

The raw model prediction (``model_start_ms``/``model_end_ms``) is never
modified.  Manual edits are stored in ``UnitTiming.manual`` and every change
is appended to ``manual_history`` so earlier states can be restored.
"""

from __future__ import annotations

from typing import Optional

from ..models import AlignmentResult, ManualEdit, UnitTiming


class EditError(ValueError):
    pass


def _unit(result: AlignmentResult, unit_id: str) -> UnitTiming:
    for ut in result.units:
        if ut.unit_id == unit_id:
            return ut
    raise EditError(f"结果中没有单元 {unit_id}")


def _auto_times(ut: UnitTiming) -> tuple[Optional[int], Optional[int]]:
    """Times without manual override (model prediction after tail correction)."""
    if ut.tail is not None:
        return ut.model_start_ms, ut.tail.new_end_ms
    return ut.model_start_ms, ut.model_end_ms


_RESOLVED = "manual-resolved:"


def apply_final_times(ut: UnitTiming) -> None:
    if ut.manual is not None:
        ut.start_ms, ut.end_ms = ut.manual.start_ms, ut.manual.end_ms
        if ut.start_ms is not None and ut.end_ms is not None and ut.status != "ok":
            # the original failure stays visible in the flags (and comes back with clear_manual)
            if not any(f.startswith(_RESOLVED) for f in ut.flags):
                ut.flags.append(f"{_RESOLVED}{ut.status}")
            ut.status = "ok"
            ut.reason = None
    else:
        ut.start_ms, ut.end_ms = _auto_times(ut)


def set_manual(result: AlignmentResult, unit_id: str, start_ms: Optional[int], end_ms: Optional[int],
               *, locked: bool = True, note: str = "", duration_ms: Optional[int] = None) -> UnitTiming:
    ut = _unit(result, unit_id)
    for v in (start_ms, end_ms):
        if v is not None and v < 0:
            raise EditError("时间不能为负")
        if v is not None and duration_ms is not None and v > duration_ms:
            raise EditError("时间超出音频长度")
    if start_ms is not None and end_ms is not None and end_ms <= start_ms:
        raise EditError("结束时间必须大于开始时间（区间为 [start, end)）")
    edit = ManualEdit(start_ms=start_ms, end_ms=end_ms, locked=locked, note=note)
    ut.manual = edit
    ut.manual_history.append(edit)
    if "manual" not in ut.flags:
        ut.flags.append("manual")
    apply_final_times(ut)
    _refresh_line(result, ut.line_id)
    return ut


def set_lock(result: AlignmentResult, unit_id: str, locked: bool) -> UnitTiming:
    ut = _unit(result, unit_id)
    if ut.manual is None and not locked:
        return ut
    if locked and (ut.start_ms is None or ut.end_ms is None):
        raise EditError("该单元没有时间，无法锁定；请先设置开始和结束时间")
    if ut.manual is None or (ut.manual.start_ms, ut.manual.end_ms) != (ut.start_ms, ut.end_ms):
        # Older adopted results may still have the previous, inactive manual time.
        # A lock always confirms what is currently shown on the waveform.
        return set_manual(result, unit_id, ut.start_ms, ut.end_ms, locked=locked,
                          note="锁定当前时间" if locked else "解锁当前时间")
    edit = ut.manual.model_copy(update={"locked": locked})
    ut.manual = edit
    ut.manual_history.append(edit)
    return ut


def clear_manual(result: AlignmentResult, unit_id: str) -> UnitTiming:
    """Drop the manual override (history kept) and go back to the model time."""
    ut = _unit(result, unit_id)
    if ut.manual is not None:
        ut.manual_history.append(ManualEdit(start_ms=None, end_ms=None, locked=False, note="清除人工修改"))
    ut.manual = None
    if "manual" in ut.flags:
        ut.flags.remove("manual")
    apply_final_times(ut)
    resolved = next((f for f in ut.flags if f.startswith(_RESOLVED)), None)
    if resolved is not None:
        ut.flags.remove(resolved)
    if ut.start_ms is None and ut.status == "ok":
        # back to what the model gave: no time (the status the manual edit had resolved)
        status = resolved[len(_RESOLVED):] if resolved else "failed"
        ut.status = status if status in ("failed", "unaligned", "skipped") else "failed"  # type: ignore[assignment]
        ut.reason = "人工时间已清除；模型没有给出这个单元的时间"
    _refresh_line(result, ut.line_id)
    return ut


def restore_manual(result: AlignmentResult, unit_id: str, edit: Optional[dict], *,
                   duration_ms: Optional[int] = None) -> UnitTiming:
    """Set the manual state exactly (used by UI undo/redo)."""
    if edit is None:
        return clear_manual(result, unit_id)
    e = ManualEdit.model_validate(edit)
    return set_manual(result, unit_id, e.start_ms, e.end_ms, locked=e.locked, note=e.note or "撤销/重做",
                      duration_ms=duration_ms)


def retime_units(result: AlignmentResult, unit_ids: list[str], start_ms: Optional[int], end_ms: Optional[int],
                 *, duration_ms: Optional[int] = None, what: str = "单元") -> list[UnitTiming]:
    """Move several units together (a line, or a selection on the waveform — also across lines): a new
    start alone shifts them all by the same amount; a new start and end map their current span onto the
    new one (proportions kept).  Every unit with times becomes a locked manual edit; units without times
    are left as they are.  Returns the changed units."""
    wanted = set(unit_ids)
    units = [u for u in result.units if u.unit_id in wanted]
    if not units:
        raise EditError(f"结果中没有这些{what}")
    timed = [u for u in units if u.start_ms is not None and u.end_ms is not None]
    if not timed:
        raise EditError(f"这些{what}都没有时间，无法一起调整；请先设置单元的时间")
    old_start = min(u.start_ms for u in timed)  # type: ignore[type-var]
    old_end = max(u.end_ms for u in timed)  # type: ignore[type-var]
    new_start = old_start if start_ms is None else start_ms
    new_end = (old_end + (new_start - old_start)) if end_ms is None else end_ms
    if new_start < 0:
        raise EditError("时间不能为负")
    if duration_ms is not None and new_end > duration_ms:
        raise EditError("时间超出音频长度")
    if new_end <= new_start:
        raise EditError("结束必须晚于开始")
    scale = (new_end - new_start) / (old_end - old_start) if old_end > old_start else 1.0
    stretch = end_ms is not None and abs(scale - 1.0) > 1e-9
    note = f"{'整行' if what == '行' else ''}{'伸缩' if stretch else '平移'}"
    mapped = lambda t: int(round(new_start + (t - old_start) * scale))  # noqa: E731
    changed = []
    for u in timed:
        s, e = mapped(u.start_ms), mapped(u.end_ms)  # type: ignore[arg-type]
        e = max(e, s + 1)  # a very short unit squeezed by a strong shrink keeps a length
        changed.append(set_manual(result, u.unit_id, s, e, locked=True, note=note, duration_ms=duration_ms))
    return changed


def retime_line(result: AlignmentResult, line_id: str, start_ms: Optional[int], end_ms: Optional[int],
                *, duration_ms: Optional[int] = None) -> list[UnitTiming]:
    """The whole line moved / stretched (``retime_units`` on every unit of the line)."""
    ids = [u.unit_id for u in result.units if u.line_id == line_id]
    if not ids:
        raise EditError(f"结果中没有行 {line_id}")
    return retime_units(result, ids, start_ms, end_ms, duration_ms=duration_ms, what="行")


def align_line_sequence(result: AlignmentResult, line_id: str, start_ms: int,
                        *, duration_ms: Optional[int] = None) -> list[UnitTiming]:
    """Anchor a line's first unit, preserve unit durations and existing pauses, and remove overlaps."""
    if start_ms < 0:
        raise EditError("行首时间不能为负")
    units = [u for u in result.units if u.line_id == line_id]
    if not units:
        raise EditError(f"结果中没有行 {line_id}")
    if any(u.start_ms is None or u.end_ms is None or u.end_ms <= u.start_ms for u in units):
        raise EditError("本行有单元缺少有效时间，无法自动对齐")

    planned: list[tuple[UnitTiming, int, int]] = []
    previous_end: Optional[int] = None
    previous_original_end: Optional[int] = None
    for u in units:
        assert u.start_ms is not None and u.end_ms is not None
        if previous_end is None:
            unit_start = start_ms
        else:
            assert previous_original_end is not None
            unit_start = previous_end + max(0, u.start_ms - previous_original_end)
        unit_end = unit_start + (u.end_ms - u.start_ms)
        if duration_ms is not None and unit_end > duration_ms:
            raise EditError("一键对齐后的时间超出音频长度")
        planned.append((u, unit_start, unit_end))
        previous_end = unit_end
        previous_original_end = u.end_ms

    for u, unit_start, unit_end in planned:
        set_manual(result, u.unit_id, unit_start, unit_end, locked=True, note="一键对齐",
                   duration_ms=duration_ms)
    return [u for u, _, _ in planned]


def _refresh_line(result: AlignmentResult, line_id: str) -> None:
    units = [u for u in result.units if u.line_id == line_id]
    starts = [u.start_ms for u in units if u.start_ms is not None]
    ends = [u.end_ms for u in units if u.end_ms is not None]
    for lt in result.lines:
        if lt.line_id == line_id:
            lt.start_ms = min(starts) if starts else None
            lt.end_ms = max(ends) if ends else None
            if lt.anchor_ms is not None:
                lt.anchor_residual_ms = lt.start_ms - lt.anchor_ms if lt.start_ms is not None else None


def manual_count(result: AlignmentResult) -> int:
    return sum(1 for u in result.units if u.manual is not None)
