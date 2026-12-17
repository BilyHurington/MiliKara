"""Anchor-guided kana sequence alignment between lyrics and local ASR output.

Aligns the fixed/known parts of a Japanese lyric line (confirmed segments, pure
kana segments, okurigana suffixes) onto the ASR hiragana transcript, isolates the
sung slice for each variable word (kanji / digits / letters), and snaps to
phonetically close dictionary candidates or keeps clean open-set ASR kana.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from ..models import Line, Segment
from .japanese import is_kana_text, is_kanji, split_morae, to_hiragana
from .lyrics_dict import candidates_for_segment
from .profiles import LONG_MARKS

# Phonetic similarity helpers on hiragana morae
_VOWEL_OF: dict[str, str] = {}
_ROW_OF: dict[str, str] = {}
for _v, _chars in (
    ("a", "あかがさざただなはばぱまやらわぁゃ"),
    ("i", "いきぎしじちぢにひびぴみりゐぃ"),
    ("u", "うくぐすずつづぬふぶぷむゆるぅゅゔ"),
    ("e", "えけげせぜてでねへべぺめれゑぇ"),
    ("o", "おこごそぞとどのほぼぽもよろをぉょ"),
):
    for _ch in _chars:
        _VOWEL_OF[_ch] = _v

_VOICING_GROUPS: list[frozenset[str]] = [
    frozenset("かが"), frozenset("きぎ"), frozenset("くぐ"), frozenset("けげ"), frozenset("こご"),
    frozenset("さざ"), frozenset("しじ"), frozenset("すず"), frozenset("せぜ"), frozenset("そぞ"),
    frozenset("ただ"), frozenset("ちぢ"), frozenset("つづ"), frozenset("てで"), frozenset("とど"),
    frozenset("はばぱ"), frozenset("ひびぴ"), frozenset("ふぶぷ"), frozenset("へべぺ"), frozenset("ほぼぽ"),
]

_CLOSE_GROUPS: list[frozenset[str]] = [
    frozenset("らだな"), frozenset("りでね"), frozenset("るづぬ"), frozenset("れでね"), frozenset("ろどの"),
    frozenset("しち"), frozenset("じぢずづ"), frozenset("すつ"),
]

_PARTICLE_EQUIV = frozenset({("は", "わ"), ("わ", "は"), ("へ", "え"), ("え", "へ"), ("を", "お"), ("お", "を")})


def _mora_vowel(mora: str) -> str:
    if not mora:
        return ""
    return _VOWEL_OF.get(mora[-1], "")


def _is_long_equivalent(prev_mora: str, curr_mora: str, other_mora: str) -> bool:
    """Check if ``curr_mora == 'ー'`` after ``prev_mora`` matches ``other_mora`` (e.g. きょー vs きょう)."""
    if curr_mora not in LONG_MARKS and curr_mora != "ー":
        return False
    pv = _mora_vowel(prev_mora)
    if not pv:
        return False
    if pv in ("o", "u") and other_mora in ("う", "お"):
        return True
    if pv == "e" and other_mora in ("い", "え"):
        return True
    if pv == "a" and other_mora == "あ":
        return True
    if pv == "i" and other_mora == "い":
        return True
    return False


def mora_sub_cost(a: str, b: str, prev_a: str = "", prev_b: str = "") -> float:
    if a == b:
        return 0.0
    if (a, b) in _PARTICLE_EQUIV:
        return 0.0
    if _is_long_equivalent(prev_a, a, b) or _is_long_equivalent(prev_b, b, a):
        return 0.15
    if (a in LONG_MARKS or a == "ー") and (b in LONG_MARKS or b == "ー"):
        return 0.0
    if any(a in g and b in g for g in _VOICING_GROUPS):
        return 0.35
    if any(a in g and b in g for g in _CLOSE_GROUPS):
        return 0.55
    va, vb = _mora_vowel(a), _mora_vowel(b)
    if va and va == vb:
        return 0.70
    return 1.0


def phonetic_mora_distance(seq_a: list[str], seq_b: list[str]) -> float:
    """Weighted edit distance between two hiragana mora sequences."""
    n, m = len(seq_a), len(seq_b)
    if n == 0:
        return float(m) * 0.85
    if m == 0:
        return float(n) * 0.85
    prev = [float(j) * 0.85 for j in range(m + 1)]
    for i in range(1, n + 1):
        a = seq_a[i - 1]
        pa = seq_a[i - 2] if i >= 2 else ""
        cur = [float(i) * 0.85] + [0.0] * m
        for j in range(1, m + 1):
            b = seq_b[j - 1]
            pb = seq_b[j - 2] if j >= 2 else ""
            # Inserting/deleting a long mark after matching vowel is cheap
            ins_cost = 0.25 if (b == "ー" or _is_long_equivalent(pb, b, b)) else 0.85
            del_cost = 0.25 if (a == "ー" or _is_long_equivalent(pa, a, a)) else 0.85
            cur[j] = min(
                prev[j] + del_cost,
                cur[j - 1] + ins_cost,
                prev[j - 1] + mora_sub_cost(a, b, pa, pb),
            )
        prev = cur
    return prev[m]


def split_kanji_okurigana(surface: str, reading: Optional[str]) -> tuple[str, str, str]:
    """Split trailing kana okurigana from a kanji segment.

    Returns ``(stem_surface, okurigana_surface, okurigana_hiragana)``.
    Only splits when ``surface`` has kanji followed by trailing kana AND
    ``reading`` (if present) literally ends with that kana in hiragana.
    """
    if not surface or not any(is_kanji(c) for c in surface):
        return surface, "", ""
    # Find last kanji index
    last_kanji = max(i for i, c in enumerate(surface) if is_kanji(c))
    if last_kanji >= len(surface) - 1:
        return surface, "", ""
    stem = surface[: last_kanji + 1]
    okuri = surface[last_kanji + 1 :]
    if not is_kana_text(okuri):
        return surface, "", ""
    okuri_h = to_hiragana(okuri)
    if reading:
        r_h = to_hiragana(reading)
        if not r_h.endswith(okuri_h) or len(r_h) <= len(okuri_h):
            return surface, "", ""
    return stem, okuri, okuri_h


@dataclass
class _Slot:
    kind: str  # "anchor" | "target" | "wildcard"
    seg_index: Optional[int]
    morae: list[str]  # expected morae (for anchor) or baseline morae (for target)
    candidates: list[tuple[list[str], str, bool]]  # (stem_morae, full_reading, katakana)
    okurigana_h: str = ""


@dataclass
class SegmentProposal:
    seg_index: int
    surface: str
    old_reading: Optional[str]
    new_reading: str
    heard_reading: str
    katakana: bool
    match_kind: str  # "dict" | "open_asr" | "kept"
    distance: float


@dataclass
class LineAlignmentResult:
    proposals: list[SegmentProposal]
    anchor_quality: float  # 0..1, 1 = all fixed anchors matched cleanly
    heard_kana: str


def _is_locked(seg: Segment) -> bool:
    return seg.confirmed or seg.reading_source == "manual"


def _build_slots(line: Line) -> tuple[list[_Slot], int]:
    slots: list[_Slot] = []
    total_anchor_morae = 0
    for idx, seg in enumerate(line.segments):
        if seg.hidden or not seg.units:
            continue
        if seg.lang != "ja":
            # Non-Japanese word: if reading happens to be kana, use as soft anchor; else wildcard
            r_h = to_hiragana(seg.reading or "")
            if r_h and is_kana_text(r_h):
                m = [x.text for x in split_morae(r_h)]
                slots.append(_Slot("anchor", None, m, []))
                total_anchor_morae += len(m)
            else:
                slots.append(_Slot("wildcard", None, [], []))
            continue

        if _is_locked(seg):
            r_h = to_hiragana(seg.reading or "".join(u.reading for u in seg.units))
            m = [x.text for x in split_morae(r_h)]
            slots.append(_Slot("anchor", None, m, []))
            total_anchor_morae += len(m)
            continue

        if is_kana_text(seg.surface):
            m = [u.reading for u in seg.units]
            slots.append(_Slot("anchor", None, m, []))
            total_anchor_morae += len(m)
            continue

        # Variable target (kanji word, digit, or single letter)
        stem_surf, _okuri_surf, okuri_h = split_kanji_okurigana(seg.surface, seg.reading)
        cands_raw = candidates_for_segment(seg)
        # If okurigana split off, strip matching okurigana from candidates when matching the stem
        cand_specs: list[tuple[list[str], str, bool]] = []
        for full_r, kata in cands_raw:
            if okuri_h and full_r.endswith(okuri_h) and len(full_r) > len(okuri_h):
                stem_r = full_r[: -len(okuri_h)]
                cand_specs.append(([x.text for x in split_morae(stem_r)], full_r, kata))
            elif not okuri_h:
                cand_specs.append(([x.text for x in split_morae(full_r)], full_r, kata))

        base_r = to_hiragana(seg.reading or "".join(u.reading for u in seg.units))
        if okuri_h and base_r.endswith(okuri_h):
            base_stem = base_r[: -len(okuri_h)]
            base_m = [x.text for x in split_morae(base_stem)]
        else:
            base_m = [x.text for x in split_morae(base_r)]
            okuri_h = ""

        slots.append(_Slot("target", idx, base_m, cand_specs, okurigana_h=okuri_h))
        if okuri_h:
            om = [x.text for x in split_morae(okuri_h)]
            slots.append(_Slot("anchor", None, om, []))
            total_anchor_morae += len(om)

    return slots, total_anchor_morae


def extract_segment_readings(line: Line, asr_hiragana: str) -> LineAlignmentResult:
    """Align ``asr_hiragana`` against ``line`` and return per-segment reading proposals."""
    heard_clean = to_hiragana(asr_hiragana or "")
    asr_morae = [m.text for m in split_morae(heard_clean)]
    slots, total_anchor_morae = _build_slots(line)
    target_slots = [s for s in slots if s.kind == "target"]
    if not target_slots or not asr_morae:
        return LineAlignmentResult(proposals=[], anchor_quality=0.0, heard_kana=heard_clean)

    K = len(slots)
    M = len(asr_morae)
    INF = 1e18

    # dp[i][p]: min cost after aligning slots 0..i-1 onto asr_morae[0..p-1]
    dp = [[INF] * (M + 1) for _ in range(K + 1)]
    back: list[list[int]] = [[-1] * (M + 1) for _ in range(K + 1)]
    # Allow skipping short leading bleed in ASR before slot 0
    for p0 in range(M + 1):
        dp[0][p0] = 0.55 * p0

    for i, sl in enumerate(slots):
        for p in range(M + 1):
            if dp[i][p] >= INF / 2:
                continue
            if sl.kind == "anchor":
                L = len(sl.morae)
                lo = max(p, p + max(0, L - 2))
                hi = min(M, p + L + 2)
                for p2 in range(lo, hi + 1):
                    cost = phonetic_mora_distance(sl.morae, asr_morae[p:p2])
                    tot = dp[i][p] + cost
                    if tot < dp[i + 1][p2]:
                        dp[i + 1][p2] = tot
                        back[i + 1][p2] = p
            elif sl.kind == "wildcard":
                hi = min(M, p + 8)
                for p2 in range(p, hi + 1):
                    tot = dp[i][p] + 0.15 * (p2 - p)
                    if tot < dp[i + 1][p2]:
                        dp[i + 1][p2] = tot
                        back[i + 1][p2] = p
            else:  # target
                exp_len = max(1, len(sl.morae))
                hi = min(M, p + max(12, exp_len + 4))
                for p2 in range(p, hi + 1):
                    seg_slice = asr_morae[p:p2]
                    if p2 == p:
                        cost = 3.0  # strongly avoid empty target unless forced
                    else:
                        best_cand = min(
                            (phonetic_mora_distance(cm, seg_slice) for cm, _, _ in sl.candidates),
                            default=INF,
                        )
                        len_pen = 0.35 * abs((p2 - p) - exp_len)
                        # Bonus when a known candidate explains the slice well
                        cand_term = best_cand - 0.15 if best_cand <= 0.45 * max(1, len(seg_slice)) else len_pen + 0.6
                        cost = min(cand_term, len_pen + 0.6)
                    tot = dp[i][p] + cost
                    if tot < dp[i + 1][p2]:
                        dp[i + 1][p2] = tot
                        back[i + 1][p2] = p

    # Trailing bleed penalty
    best_end = M
    best_total = INF
    for p_end in range(M + 1):
        tot = dp[K][p_end] + 0.55 * (M - p_end)
        if tot < best_total:
            best_total = tot
            best_end = p_end

    if best_total >= INF / 2:
        return LineAlignmentResult(proposals=[], anchor_quality=0.0, heard_kana=heard_clean)

    # Backtrack slot spans
    spans: list[tuple[int, int]] = [(0, 0)] * K
    cur = best_end
    for i in range(K, 0, -1):
        prev = back[i][cur]
        spans[i - 1] = (prev, cur)
        cur = prev

    anchor_err = 0.0
    for sl, (a, b) in zip(slots, spans):
        if sl.kind == "anchor":
            anchor_err += phonetic_mora_distance(sl.morae, asr_morae[a:b])

    anchor_quality = 1.0 if total_anchor_morae == 0 else max(0.0, 1.0 - anchor_err / max(1, total_anchor_morae))

    proposals: list[SegmentProposal] = []
    for sl, (a, b) in zip(slots, spans):
        if sl.kind != "target" or sl.seg_index is None:
            continue
        seg = line.segments[sl.seg_index]
        heard_slice = asr_morae[a:b]
        heard_stem = "".join(heard_slice)
        heard_full = heard_stem + sl.okurigana_h

        if not heard_slice:
            old_r = seg.reading or "".join(u.reading for u in seg.units)
            proposals.append(
                SegmentProposal(
                    seg_index=sl.seg_index,
                    surface=seg.surface,
                    old_reading=seg.reading,
                    new_reading=old_r,
                    heard_reading="",
                    katakana=seg.katakana,
                    match_kind="kept",
                    distance=1.0,
                )
            )
            continue

        # Snap to best dictionary candidate when phonetically close
        best_c: Optional[tuple[list[str], str, bool]] = None
        best_dist = INF
        best_norm = INF
        for cm, full_r, kata in sl.candidates:
            d = phonetic_mora_distance(cm, heard_slice)
            norm = d / max(1, len(cm), len(heard_slice))
            if norm < best_norm or (abs(norm - best_norm) < 1e-6 and d < best_dist):
                best_norm = norm
                best_dist = d
                best_c = (cm, full_r, kata)

        if best_c is not None and best_norm <= 0.40:
            _, chosen_full, chosen_kata = best_c
            proposals.append(
                SegmentProposal(
                    seg_index=sl.seg_index,
                    surface=seg.surface,
                    old_reading=seg.reading,
                    new_reading=chosen_full,
                    heard_reading=heard_full,
                    katakana=chosen_kata,
                    match_kind="dict",
                    distance=round(best_norm, 3),
                )
            )
        else:
            # Open-set ASR reading (ateji / dialect / uncommon reading)
            if heard_full.startswith("ー"):
                heard_full = heard_full.lstrip("ー")
            if not heard_full or not is_kana_text(heard_full):
                old_r = seg.reading or "".join(u.reading for u in seg.units)
                proposals.append(
                    SegmentProposal(
                        seg_index=sl.seg_index,
                        surface=seg.surface,
                        old_reading=seg.reading,
                        new_reading=old_r,
                        heard_reading=heard_full,
                        katakana=seg.katakana,
                        match_kind="kept",
                        distance=1.0,
                    )
                )
            else:
                proposals.append(
                    SegmentProposal(
                        seg_index=sl.seg_index,
                        surface=seg.surface,
                        old_reading=seg.reading,
                        new_reading=heard_full,
                        heard_reading=heard_full,
                        katakana=False,
                        match_kind="open_asr",
                        distance=round(best_norm if best_c is not None else 1.0, 3),
                    )
                )

    return LineAlignmentResult(proposals=proposals, anchor_quality=round(anchor_quality, 3), heard_kana=heard_clean)
