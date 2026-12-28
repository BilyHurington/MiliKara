"""Readings of numbers written in digits (24 → にじゅうよん).

The usual reading comes first; other ways a number is often sung (よ / し for 4, ワン for 1, ひとつ …)
are offered as candidates.  Which one a song uses depends on the song, so these readings stay marked
for checking.  Numbers starting with 0 (0120) and very long ones are read digit by digit.
"""

from __future__ import annotations

import re

from ..models import Segment, Unit

_DIGITS = ["ぜろ", "いち", "に", "さん", "よん", "ご", "ろく", "なな", "はち", "きゅう"]
_HUNDREDS = {1: "ひゃく", 3: "さんびゃく", 6: "ろっぴゃく", 8: "はっぴゃく"}
_THOUSANDS = {1: "せん", 3: "さんぜん", 8: "はっせん"}
# a single digit: other readings heard in songs (counted, English, the older on-readings)
_SINGLE_ALTS = {
    0: ["れい", "まる"], 1: ["わん", "ひとつ"], 2: ["つー", "ふたつ"], 3: ["すりー", "みっつ"],
    4: ["よ", "し", "ふぉー"], 5: ["ふぁいぶ", "いつつ"], 6: ["しっくす", "むっつ"],
    7: ["しち", "せぶん", "ななつ"], 8: ["えいと", "やっつ"], 9: ["く", "ないん", "ここのつ"],
}
_FULLWIDTH = str.maketrans("０１２３４５６７８９", "0123456789")
MAX_CANDIDATES = 3


def _below_10000(n: int, before_unit: bool = False) -> str:
    out = ""
    th, n = divmod(n, 1000)
    if th:
        # 1000 alone is せん; 10,000,000 is いっせんまん
        out += "いっせん" if th == 1 and before_unit else _THOUSANDS.get(th, _DIGITS[th] + "せん")
    h, n = divmod(n, 100)
    if h:
        out += _HUNDREDS.get(h, _DIGITS[h] + "ひゃく")
    t, n = divmod(n, 10)
    if t:
        out += ("" if t == 1 else _DIGITS[t]) + "じゅう"
    if n:
        out += _DIGITS[n]
    return out


def number_reading(n: int) -> str:
    """The usual reading of a whole number (0 ≤ n < 10^12)."""
    if n == 0:
        return _DIGITS[0]
    parts = []
    for unit, size in (("おく", 10 ** 8), ("まん", 10 ** 4)):
        q, n = divmod(n, size)
        if q:
            parts.append(_below_10000(q, before_unit=True) + unit)
    if n:
        parts.append(_below_10000(n))
    return "".join(parts)


def digits_reading(run: str) -> tuple[str, list[str]]:
    """A run of digits (half- or full-width) → (reading, candidates), all hiragana."""
    s = run.translate(_FULLWIDTH)
    if not s.isdigit():
        raise ValueError(f"not digits: {run!r}")
    if (len(s) > 1 and s[0] == "0") or len(s) > 12:
        return "".join(_DIGITS[int(c)] for c in s), []
    n = int(s)
    reading = number_reading(n)
    alts: list[str] = []
    if n < 10:
        alts = list(_SINGLE_ALTS[n])
    else:
        last = n % 10
        stem = reading[: -len(_DIGITS[last])] if last else ""
        if last == 4:
            alts = [stem + "よ", stem + "し"]
        elif last == 7:
            alts = [stem + "しち"]
        elif last == 9:
            alts = [stem + "く"]
    alts = [a for a in dict.fromkeys(alts) if a != reading]
    return reading, alts[:MAX_CANDIDATES]


def _spoken_integer(digits: str, lang: str) -> list[str]:
    """Common lyric numbers. Keep IDs, dates and long strings checkable digit by digit."""
    names = {
        "en": "zero one two three four five six seven eight nine",
        "zh": "ling yi er san si wu liu qi ba jiu",
        "yue": "ling jat ji saam sei ng luk cat baat gau",
    }[lang].split()
    if len(digits) > 4 or digits.startswith("0"):
        return [names[int(c)] for c in digits]
    n = int(digits)
    if lang == "en":
        if n < 10:
            return [names[n]]
        if n < 20:
            return ["ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split()[n - 10]]
        if n < 100:
            tens = "twenty thirty forty fifty sixty seventy eighty ninety".split()
            return [tens[n // 10 - 2]] + ([names[n % 10]] if n % 10 else [])
        base = 1000 if n >= 1000 else 100
        prefix = [names[n // base], "thousand" if base == 1000 else "hundred"]
        return prefix + (_spoken_integer(str(n % base), lang) if n % base else [])

    places = ["", "shi", "bai", "qian"] if lang == "zh" else ["", "sap", "baak", "cin"]
    out = []
    pending_zero = False
    for i, ch in enumerate(digits):
        place = len(digits) - 1 - i
        if ch == "0":
            pending_zero = True
            continue
        if pending_zero:
            out.append(names[0])
            pending_zero = False
        if not (i == 0 and place == 1 and ch == "1"):
            out.append(names[int(ch)])
        if place:
            out.append(places[place])
    return out


def split_readable_symbols(segments: list[Segment], lang: str) -> list[Segment]:
    """Separate editable signs from punctuation. Chinese 百分之 comes before
    the number in speech, so keep the entire written percentage in one span."""
    tokens = re.compile(r"([0-9０-９]+(?:[.．][0-9０-９]+)?[%％]?|[%％+＋=＝&＆@＠#＃×÷±∞℃°♪♫★♥♡])")
    out = []
    for seg in segments:
        if seg.units or seg.hidden or not tokens.search(seg.surface):
            out.append(seg)
            continue
        for text in tokens.split(seg.surface):
            if not text:
                continue
            if not text[0].isdigit() or lang not in ("zh", "yue", "en"):
                out.append(Segment(surface=text, lang=seg.lang))
                continue
            percent = text[-1] in "%％"
            raw = text[:-1] if percent else text
            whole, point, fraction = raw.translate(_FULLWIDTH).replace("．", ".").partition(".")
            parts = _spoken_integer(whole, lang)
            if point:
                parts.append({"zh": "dian", "yue": "dim", "en": "point"}[lang])
                for digit in fraction:
                    parts.extend(_spoken_integer(digit, lang))
            if percent and lang != "en":
                prefix = ["bai", "fen", "zhi"] if lang == "zh" else ["baak", "fan", "zi"]
                parts = prefix + parts
            out.append(Segment(surface=raw if lang == "en" else text, lang=lang,
                               reading="".join(parts), units=[Unit(reading=p) for p in parts],
                               reading_source="rule", uncertain=True))
            if percent and lang == "en":
                out.append(Segment(surface=text[-1], lang="en", reading="percent",
                                   units=[Unit(reading="percent")], reading_source="rule", uncertain=True))
    return out
