"""Keep the original sound where nobody sings (前奏 / 间奏 / 尾奏).

Vocal-separation models take erhu, sax and other voice-like instruments out of
the instrumental together with the vocals; where nobody sings that loss is
plainly audible.  For those stretches the spliced instrumental uses the
original audio instead; under the vocals the separated instrumental is kept.
The vocal-free stretches come from the alignment result's line times: a line's
true onset is the earlier of its aligned start and its acoustic anchor (the
aligned start can sit late, e.g. 52.9 s where the anchor hears 50.5 s).
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional, Sequence

import numpy as np

from .io import load_audio, write_wav
from .resample import to_stereo

MIN_GAP_S = 8.0   # shorter pauses stay the separated instrumental
HEAD_S = 1.0      # switch back to the instrumental this long before a line starts
TAIL_S = 1.2      # keep the instrumental this long after a line ends (reverb tail)
FADE_S = 0.75     # raised-cosine crossfade at every switch
VOCAL_RATIO = 0.25  # a frame whose vocals-stem RMS tops this fraction of the sung reference = singing
GAP_FRAME_S = 1.0   # vocal-energy check resolution
MIN_KEEP_S = 4.0    # after trimming audible parts away, shorter leftovers stay the instrumental
# when keeping the original over 不参与分离 lines: aim this much below the surrounding
# instrumental level, so the retained vocal blends into the accompaniment instead of standing out
LEVEL_MATCH_TRIM_DB = -2.0


def vocal_free_gaps(lines: Sequence, total_s: float, *, min_gap: float = MIN_GAP_S,
                    head: float = HEAD_S, tail: float = TAIL_S) -> list[tuple[float, float]]:
    """``[start_s, end_s)`` stretches without singing, from aligned ``lines``
    (objects with ``start_ms`` / ``end_ms`` and an optional ``anchor_ms``)."""
    spans = []
    for ln in lines:
        if ln.start_ms is None or ln.end_ms is None:
            continue
        start = int(ln.start_ms)
        if ln.anchor_ms is not None:
            start = min(start, int(ln.anchor_ms))
        spans.append((start / 1000.0, int(ln.end_ms) / 1000.0))
    spans.sort()
    spans.append((total_s, total_s))  # the outro after the last line
    gaps: list[tuple[float, float]] = []
    prev_end = 0.0
    for s, e in spans:
        if s - prev_end >= min_gap:
            a = prev_end + tail if prev_end > 0 else 0.0
            b = s - head if s < total_s else total_s
            if b > a:
                gaps.append((a, b))
        prev_end = max(prev_end, e)
    return gaps


def trim_audible_gaps(gaps: Sequence[tuple[float, float]], vocals: np.ndarray, sample_rate: int,
                      *, ratio: float = VOCAL_RATIO, frame_s: float = GAP_FRAME_S,
                      min_keep_s: float = MIN_KEEP_S) -> tuple[list[tuple[float, float]], list[tuple[float, float]]]:
    """Shrink / drop candidate gaps whose vocals stem still carries singing-level energy.

    Line times come from the alignment, and a high held note the aligner gave up on ends its
    line early: the rest of the note then looks like an interlude and splicing the original
    there would bring the vocals back.  The vocals stem is the independent witness: frames
    above ``ratio`` × the median sung-level RMS are cut out of every gap.

    Returns ``(kept, rejected)``: the gaps to splice (quiet pieces ≥ ``min_keep_s``) and the
    audible stretches left to the separated instrumental (for user-facing warnings).
    """
    x = np.asarray(vocals, dtype=np.float64)
    if x.ndim == 2:
        x = x.mean(axis=0)
    frame = max(1, int(frame_s * sample_rate))
    m = len(x) // frame
    if m == 0 or not gaps:
        return list(gaps), []
    rms = np.sqrt((x[: m * frame].reshape(m, frame) ** 2).mean(axis=1))
    in_gap = np.zeros(m, dtype=bool)
    for a, b in gaps:
        in_gap[int(a // frame_s): int(np.ceil(b / frame_s))] = True
    ref = float(np.median(rms[~in_gap])) if np.any(~in_gap) else 0.0
    if not np.isfinite(ref) or ref <= 1e-6:
        return list(gaps), []
    audible = rms > ratio * ref
    kept: list[tuple[float, float]] = []
    rejected: list[tuple[float, float]] = []
    for a, b in gaps:
        fa, fb = int(a // frame_s), min(int(np.ceil(b / frame_s)), m)
        i = fa
        while i < fb:
            j = i + 1
            while j < fb and audible[j] == audible[i]:
                j += 1
            s, e = max(a, i * frame_s), min(b, j * frame_s)
            if audible[i]:
                if e - s >= frame_s - 1e-9:
                    rejected.append((s, e))
            elif e - s >= min_keep_s:
                kept.append((s, e))
            i = j
    return kept, rejected


def parse_timepoint(v) -> float:
    """Seconds from a number or a ``m:ss`` / ``h:mm:ss`` string (``.xx`` allowed)."""
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    if isinstance(v, str):
        parts = v.strip().split(":")
        if 1 <= len(parts) <= 3:
            try:
                nums = [float(p) for p in parts]
            except ValueError:
                pass
            else:
                if all(n >= 0 for n in nums):
                    s = 0.0
                    for n in nums:
                        s = s * 60.0 + n
                    return s
    raise ValueError(f"无法解析时间点：{v!r}（用秒数或 m:ss）")


def normalize_ranges(ranges: Sequence, total_s: float) -> list[tuple[float, float]]:
    """User-given ``[(start, end), ...]`` (seconds or ``m:ss``): clamped to the song,
    sorted, overlapping/touching stretches merged, empty ones dropped."""
    spans = []
    for r in ranges:
        a, b = parse_timepoint(r[0]), parse_timepoint(r[1])
        a, b = max(0.0, min(a, total_s)), max(0.0, min(b, total_s))
        if b > a:
            spans.append((a, b))
    spans.sort()
    out: list[tuple[float, float]] = []
    for a, b in spans:
        if out and a <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


def _loudness(x: np.ndarray, sr: int) -> float:
    """Typical level of a (channel-first or mono) signal: RMS of 0.5 s frames above a silence floor."""
    m = np.asarray(x, dtype=np.float64)
    if m.ndim > 1:
        m = m.mean(axis=0)
    frame = max(1, int(0.5 * sr))
    count = len(m) // frame
    if count == 0:
        return float(np.sqrt(np.mean(m * m))) if m.size else 0.0
    rms = np.sqrt((m[: count * frame].reshape(count, frame) ** 2).mean(axis=1))
    rms = rms[rms > 1e-4]
    return float(np.sqrt(np.mean(rms * rms))) if rms.size else 0.0


def splice_instrumental(original_path: Path | str, instrumental_path: Path | str,
                        out_path: Path | str, gaps: Sequence[tuple[float, float]],
                        *, fade: float = FADE_S, match_level: bool = False,
                        preserve_full_range: bool = False, final_pcm: bool = False, cancel=None) -> dict:
    """Original sound in ``gaps``, the separated instrumental elsewhere → WAV.

    Fades stay inside safe gaps. Explicit keep-vocal marks can request the full
    original across the line, with fades outside it. Intermediate WAVs preserve
    float headroom for the mix bus. Only the final playback/download uses PCM.

    With ``match_level`` each replaced stretch is scaled so its loudness matches the surrounding
    instrumental (the separation model's output usually sits at a different level than the
    original), so the switch to the original does not jump; the gain follows through the
    crossfade, and the local level comes from up to 8 s on either side of the stretch."""
    idata, sr = load_audio(instrumental_path, cancel=cancel)
    od, _ = load_audio(original_path, target_sr=sr, cancel=cancel)
    if od.shape[0] > 2 or idata.shape[0] > 2:
        od, idata = to_stereo(od), to_stereo(idata)
    if od.shape[0] != idata.shape[0]:  # mono ↔ stereo
        if od.shape[0] == 1:
            od = np.repeat(od, idata.shape[0], axis=0)
        elif idata.shape[0] == 1:
            idata = np.repeat(idata, od.shape[0], axis=0)
        else:
            idata = idata[: od.shape[0]]
    n = idata.shape[1]
    shared = min(n, od.shape[1])
    gaps = normalize_ranges(gaps, shared / sr)
    g = np.zeros(shared, dtype=np.float32)
    og = np.ones(shared, dtype=np.float32)
    ramp_n = max(0, round(fade * sr))
    spans = [(int(np.ceil(a * sr - 1e-7)), min(shared, round(b * sr))) for a, b in gaps]

    def ramp(count: int) -> np.ndarray:
        return np.sin(np.linspace(0.0, np.pi / 2, count, dtype=np.float32))

    for ia, ib in spans:
        if ib <= ia:
            continue
        g[ia:ib] = 1.0
        if preserve_full_range:
            left = min(ia, ramp_n)
            right = min(shared - ib, ramp_n)
            g[ia - left:ia] = ramp(left)
            g[ib:ib + right] = ramp(right)[::-1]
        else:
            # Never allow the original into a rejected frame, even for a short gap.
            width = min(ramp_n, (ib - ia) // 2)
            if width and ia > 0:
                g[ia:ia + width] = ramp(width)
            if width and ib < n:
                g[ib - width:ib] = ramp(width)[::-1]
    if match_level and gaps:
        im = idata.astype(np.float64).mean(axis=0)
        om = od.astype(np.float64).mean(axis=0)
        global_target = _loudness(idata, sr)
        look = int(8 * sr)
        for ia, ib in spans:
            if ib <= ia:
                continue
            seg = om[ia:ib]
            seg_rms = float(np.sqrt(np.mean(seg * seg))) if seg.size else 0.0
            if seg_rms <= 1e-6:
                continue
            lo, hi = max(0, ia - look), min(n, ib + look)
            nearby = np.concatenate([im[lo:ia], im[ib:hi]])
            target = _loudness(nearby, sr) if nearby.size >= sr // 2 else global_target
            if target <= 1e-6:
                target = global_target
            if target > 1e-6:
                target *= 10.0 ** (LEVEL_MATCH_TRIM_DB / 20.0)
                gain = min(4.0, max(0.2, target / seg_rms))
                pad = ramp_n if preserve_full_range else 0
                og[max(0, ia - pad):ib + pad] = gain
    # equal-power crossfade (g² + (1-g²) = 1): no level dip halfway between the two mixes
    out = idata
    out[:, :shared] = od[:, :shared] * og * g + idata[:, :shared] * np.sqrt(np.clip(1.0 - g * g, 0.0, 1.0))
    if final_pcm:
        peak = float(np.max(np.abs(out), initial=0))
        if peak > 1.0:
            out *= 10 ** (-0.3 / 20) / peak
    write_wav(out_path, out, sr, subtype="PCM_16" if final_pcm else "FLOAT")
    return {"path": str(out_path), "gaps": [(round(a, 3), round(b, 3)) for a, b in gaps],
            "sample_rate": sr, "num_samples": int(n),
            "level_matched": bool(match_level)}


def fmt_gap(a: float, b: float) -> str:
    """``m:ss–m:ss`` for user-facing messages."""
    def t(s: float) -> str:
        return f"{int(s // 60)}:{int(s % 60):02d}"
    return f"{t(a)}–{t(b)}"