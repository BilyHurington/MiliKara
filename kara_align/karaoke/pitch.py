"""ASS overlay for the optional pitch curve in burned karaoke videos."""

from __future__ import annotations

import math
from typing import Optional

import numpy as np

from ..models import KaraokePitch

_NOTE_NAMES = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")


def note_name(midi: int) -> str:
    return f"{_NOTE_NAMES[midi % 12]}{midi // 12 - 1}"


def _ass_time(ms: float) -> str:
    centiseconds = max(0, int(round(ms / 10.0)))
    seconds, cs = divmod(centiseconds, 100)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02d}:{seconds:02d}.{cs:02d}"


def _dialogue(start_ms: float, end_ms: float, text: str) -> str:
    start = max(0, int(round(start_ms)))
    end = max(start + 10, int(round(end_ms)))
    return f"Dialogue: 20,{_ass_time(start)},{_ass_time(end)},KMain,,0,0,0,,{text}"


def _ass_color(rgb: str, opacity: int = 100) -> str:
    """#RRGGBB + opacity % → ASS &HAABBGGRR (alpha 00 = fully opaque)."""
    rgb = rgb.lstrip("#")
    alpha = int(round((100 - max(0, min(100, opacity))) * 255 / 100))
    return f"&H{alpha:02X}{rgb[4:6]}{rgb[2:4]}{rgb[0:2]}&"


def append_pitch_overlay(ass_text: str, times_ms: np.ndarray, frequencies_hz: np.ndarray, *,
                         size: tuple[int, int], duration_ms: int, offset_ms: float = 0.0,
                         source_label: str = "人声分轨",
                         style: Optional[KaraokePitch] = None) -> str:
    """Add a full-song curve, moving playhead, and live note name to an existing ASS script."""
    events_marker = "\n[Events]\n"
    if events_marker not in ass_text:
        raise ValueError("ASS 字幕缺少 [Events] 区域")

    style = style or KaraokePitch()
    width, height = size
    duration = max(1, int(duration_ms))
    times = np.asarray(times_ms, dtype=np.float64)
    frequencies = np.asarray(frequencies_hz, dtype=np.float64)
    if times.shape != frequencies.shape:
        raise ValueError("音高时间和频率数组长度不一致")
    voiced = frequencies > 0

    # fonts scale with the frame and the style's own size setting
    scale = style.note_size_pct / 100.0
    grid_fs = max(15, int(round(height * 0.016 * scale)))
    caption_fs = max(20, int(round(height * 0.022 * scale)))
    note_fs = max(32, int(round(height * 0.036 * scale)))

    margin = max(12, int(height * 0.035))
    left = max(12, int(width * 0.04))
    right = width - left
    graph_height = max(54, int(height * 0.12 * style.height_pct / 100.0))
    panel_height = (20 + caption_fs + note_fs) + graph_height + max(18, int(height * 0.025))
    top = margin if style.position == "top" else height - margin - panel_height
    graph_top = top + 20 + caption_fs + note_fs
    graph_bottom = graph_top + graph_height
    panel_bottom = graph_bottom + max(18, int(height * 0.025))
    panel = (
        f"{{\\an7\\pos(0,0)\\p1\\bord0\\shad0\\1c{_ass_color('#000000', style.opacity)}}}"
        f"m {left} {top} l {right} {top} {right} {panel_bottom} {left} {panel_bottom} c{{\\p0}}"
    )
    dialogs = [_dialogue(offset_ms, offset_ms + duration, panel)]

    if voiced.any():
        midi_values = 69.0 + 12.0 * np.log2(frequencies[voiced] / 440.0)
        low = max(24, int(math.floor((float(np.percentile(midi_values, 2)) - 3) / 12) * 12))
        high = min(108, int(math.ceil((float(np.percentile(midi_values, 98)) + 3) / 12) * 12))
        if high - low < 24:
            middle = (low + high) / 2
            low = max(24, int(math.floor((middle - 12) / 12) * 12))
            high = min(108, low + 24)
        if high <= low:
            low, high = 48, 72
    else:
        low, high = 48, 72

    def y_for(midi: float) -> int:
        ratio = (midi - low) / max(1, high - low)
        return int(round(graph_bottom - np.clip(ratio, 0.0, 1.0) * graph_height))

    def x_for(time_ms: float) -> int:
        return left + int(round(np.clip(time_ms / duration, 0.0, 1.0) * (right - left)))

    if style.show_grid:
        grid_paths = []
        for midi in range(((low + 11) // 12) * 12, high + 1, 12):
            y = y_for(midi)
            grid_paths.append(f"m {left} {y} l {right} {y}")
            dialogs.append(_dialogue(
                offset_ms, offset_ms + duration,
                f"{{\\an7\\pos({left + 6},{max(top, y - grid_fs - 4)})\\fnArial\\fs{grid_fs}\\bord1\\shad0"
                f"\\1c&H00C0C0C0&\\3c&H80000000&}}C{midi // 12 - 1}",
            ))
        dialogs.append(_dialogue(
            offset_ms, offset_ms + duration,
            f"{{\\an7\\pos(0,0)\\p1\\bord1\\shad0\\1c&H80909090&\\3c&H80909090&}}"
            + " ".join(grid_paths) + "{\\p0}",
        ))

    curve_parts = []
    median_hop = float(np.median(np.diff(times))) if len(times) > 1 else 20.0
    step = max(1, int(round(50.0 / max(1.0, median_hop))))
    i = 0
    while i < len(frequencies):
        if not voiced[i]:
            i += 1
            continue
        end = i + 1
        while end < len(frequencies) and voiced[end]:
            end += 1
        indices = list(range(i, end, step))
        if end - 1 not in indices:
            indices.append(end - 1)
        if len(indices) >= 2:
            points = [f"{x_for(float(times[j]))} {y_for(69.0 + 12.0 * math.log2(frequencies[j] / 440.0))}"
                      for j in indices]
            curve_parts.append("m " + points[0] + " l " + " ".join(points[1:]))
        i = end
    if curve_parts:
        width_px = max(1, int(round(style.curve_width)))
        color = _ass_color(style.curve_color)
        dialogs.append(_dialogue(
            offset_ms, offset_ms + duration,
            f"{{\\an7\\pos(0,0)\\p1\\bord{width_px}\\shad0\\1c{color}\\3c{color}}}"
            + " ".join(curve_parts) + "{\\p0}",
        ))

    clip_start = max(0.0, offset_ms)
    clip_end = max(clip_start + 10.0, offset_ms + duration)
    elapsed_start = max(0.0, -offset_ms)
    cursor_start_x = x_for(elapsed_start)
    dialogs.append(_dialogue(
        clip_start, clip_end,
        f"{{\\move({cursor_start_x},{graph_top},{right},{graph_top},0,{max(1, int(clip_end - clip_start))})"
        f"\\an7\\p1\\bord1\\shad0\\1c&H00FFFFFF&\\3c&H00FFFFFF&}}m 0 0 l 0 {graph_height}{{\\p0}}",
    ))

    caption = f"音高曲线 · {source_label}"
    if not voiced.any():
        caption += " · 未检测到稳定音高"
    dialogs.append(_dialogue(
        offset_ms, offset_ms + duration,
        f"{{\\an7\\pos({left + 12},{top + 8})\\fnArial\\fs{caption_fs}\\bord2\\shad0"
        f"\\1c&H00FFFFFF&\\3c&H00000000&}}{caption}",
    ))

    note_color = _ass_color(style.note_color)
    if voiced.any():
        midi_notes = np.rint(69.0 + 12.0 * np.log2(np.maximum(frequencies, 1.0) / 440.0)).astype(int)
        i = 0
        while i < len(midi_notes):
            if not voiced[i]:
                i += 1
                continue
            end = i + 1
            while end < len(midi_notes) and voiced[end] and midi_notes[end] == midi_notes[i]:
                end += 1
            note_start = float(times[i]) + offset_ms
            note_end = float(times[end - 1]) + (float(np.median(np.diff(times))) if len(times) > 1 else 20.0) + offset_ms
            if note_end - note_start >= 100:
                midi = int(midi_notes[i])
                frequency = 440.0 * 2.0 ** ((midi - 69) / 12.0)
                label = note_name(midi) + (f" · ~{int(round(frequency))} Hz" if style.show_hz else "")
                dialogs.append(_dialogue(
                    note_start, min(note_end, offset_ms + duration),
                    f"{{\\an7\\pos({left + 12},{top + 12 + caption_fs})\\fnArial\\fs{note_fs}\\bord2\\shad0"
                    f"\\1c{note_color}\\3c&H00000000&\\b1}}{label}",
                ))
            i = end
    else:
        dialogs.append(_dialogue(
            offset_ms, offset_ms + duration,
            f"{{\\an7\\pos({left + 12},{top + 12 + caption_fs})\\fnArial\\fs{note_fs}\\bord2\\shad0"
            f"\\1c&H00FFFFFF&\\3c&H00000000&}}无稳定音高",
        ))

    header, events = ass_text.rsplit(events_marker, 1)
    return header + events_marker + events.rstrip("\n") + "\n" + "\n".join(dialogs) + "\n"
