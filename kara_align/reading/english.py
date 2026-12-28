"""English: one unit per word, reading = lowercase letters and apostrophes."""

from __future__ import annotations

import re
import unicodedata

from ..models import Segment, Unit

_LATIN_CHARS = r"A-Za-zＡ-Ｚａ-ｚ\u00C0-\u00D6\u00D8-\u00F6\u00F8-\u024F\u1E00-\u1EFF"
_WORD_RE = re.compile(rf"[{_LATIN_CHARS}]+(?:['’\-][{_LATIN_CHARS}]+|['’])*|[^{_LATIN_CHARS}]+")
_LIGATURES = str.maketrans({"ß": "ss", "œ": "oe", "æ": "ae", "Œ": "oe", "Æ": "ae", "’": "'"})


def word_reading(word: str) -> str:
    w = unicodedata.normalize("NFKC", word).translate(_LIGATURES)
    w = "".join(c for c in unicodedata.normalize("NFKD", w) if unicodedata.category(c) != "Mn").lower()
    return "".join(c for c in w if "a" <= c <= "z" or c == "'").strip("'")


def rule_segments(text: str) -> list[Segment]:
    segs: list[Segment] = []
    for m in _WORD_RE.finditer(text):
        run = m.group()
        r = word_reading(run)
        if r:
            segs.append(Segment(surface=run, reading=r, lang="en", units=[Unit(reading=r, surface=run)],
                                reading_source="rule"))
        else:
            segs.append(Segment(surface=run, reading=None, lang="en", units=[], reading_source="none"))
    from .numbers import split_readable_symbols
    return split_readable_symbols(segs, "en")
