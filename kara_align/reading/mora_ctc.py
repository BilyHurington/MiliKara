"""Mora-constrained CTC beam search for ``mms-ja`` acoustic fallback.

Decodes raw frame-level character log-probabilities ``logp[T, V]`` (from
``NextFire/mms-300m-ForcedAligner-karaoke-ja-Latn``) directly into valid
Japanese hiragana sequences without requiring any extra downloaded model.
"""

from __future__ import annotations

import math
from typing import Dict, Tuple

import numpy as np

from .profiles import _BASE, _DIGRAPH

# Build exact romaji -> hiragana table from profiles.py + standard Hepburn yoon
_ROMAJI_TO_KANA: dict[str, str] = {}
for _kana, _rom in _BASE.items():
    if _kana in ("ぁ", "ぃ", "ぅ", "ぇ", "ぉ", "ゃ", "ゅ", "ょ", "ゎ", "ゐ", "ゑ"):
        continue
    _ROMAJI_TO_KANA.setdefault(_rom, _kana)
for _kana, _rom in _DIGRAPH.items():
    _ROMAJI_TO_KANA.setdefault(_rom, _kana)

# Add remaining standard yoon combinations (kya, gyu, nyo, bya, pya, myu, ryo...)
_YOON_HEADS = {
    "k": "き", "g": "ぎ", "s": "し", "z": "じ", "j": "じ", "t": "ち",
    "n": "に", "h": "ひ", "b": "び", "p": "ぴ", "m": "み", "r": "り",
}
for _c, _head_kana in _YOON_HEADS.items():
    for _yv, _small in (("a", "ゃ"), ("u", "ゅ"), ("o", "ょ")):
        _rom = _c + "y" + _yv
        if _c == "s":
            _ROMAJI_TO_KANA.setdefault("sh" + _yv, _head_kana + _small)
        elif _c in ("z", "j"):
            _ROMAJI_TO_KANA.setdefault("j" + _yv, _head_kana + _small)
        elif _c == "t":
            _ROMAJI_TO_KANA.setdefault("ch" + _yv, _head_kana + _small)
        else:
            _ROMAJI_TO_KANA.setdefault(_rom, _head_kana + _small)

# Accept common non-Hepburn variants emitted occasionally by CTC
_ROMAJI_TO_KANA.setdefault("si", "し")
_ROMAJI_TO_KANA.setdefault("ti", "ち")
_ROMAJI_TO_KANA.setdefault("tu", "つ")
_ROMAJI_TO_KANA.setdefault("hu", "ふ")
_ROMAJI_TO_KANA.setdefault("zi", "じ")
_ROMAJI_TO_KANA.setdefault("di", "ぢ")
_ROMAJI_TO_KANA.setdefault("du", "づ")

_COMPLETE = frozenset(_ROMAJI_TO_KANA.keys())
_STRICT_PREFIXES: set[str] = {""}
for _r in _COMPLETE:
    if _r == "n":
        continue
    for _k in range(1, len(_r)):
        _pref = _r[:_k]
        if _pref not in _COMPLETE:
            _STRICT_PREFIXES.add(_pref)

_VOWELS = frozenset("aeiou")
_GEMINATE_CONSONANTS = frozenset("kstpgzdbcfhjmrw")


def _build_dfa() -> tuple[dict[str, dict[str, tuple[str, str]]], dict[str, str]]:
    """Build a small deterministic finite automaton for valid Japanese romaji streaming.

    State is the current pending buffer string.
    Returns ``(transitions[state][char] = (next_state, emitted_hiragana), flush_map)``.
    """
    states: set[str] = set(_STRICT_PREFIXES) | {"n"}
    transitions: dict[str, dict[str, tuple[str, str]]] = {}
    queue = list(states)
    seen: set[str] = set()
    letters = "abcdefghijklmnopqrstuvwxyz"

    while queue:
        st = queue.pop(0)
        if st in seen:
            continue
        seen.add(st)
        row: dict[str, tuple[str, str]] = {}
        for ch in letters:
            if st == "n":
                # 'n' followed by vowel or 'y' forms な行/にゃ行; otherwise emits ん and starts new char
                cand = "n" + ch
                if cand in _COMPLETE:
                    row[ch] = ("", _ROMAJI_TO_KANA[cand])
                elif cand in _STRICT_PREFIXES:
                    row[ch] = (cand, "")
                    if cand not in seen:
                        queue.append(cand)
                else:
                    # Emit ん, then process ch from root
                    if ch in _COMPLETE:
                        row[ch] = ("", "ん" + _ROMAJI_TO_KANA[ch])
                    elif ch in _STRICT_PREFIXES:
                        row[ch] = (ch, "ん")
                        if ch not in seen:
                            queue.append(ch)
                continue

            cand = st + ch
            if cand in _COMPLETE:
                if cand == "n":
                    row[ch] = ("n", "")
                else:
                    row[ch] = ("", _ROMAJI_TO_KANA[cand])
            elif cand in _STRICT_PREFIXES:
                row[ch] = (cand, "")
                if cand not in seen:
                    queue.append(cand)
            elif len(st) == 1 and st in _GEMINATE_CONSONANTS and (
                ch == st or (st == "t" and ch == "c")
            ):
                # Geminate sokuon: kk -> っ + k, tt -> っ + t, tc -> っ + c
                row[ch] = (ch, "っ")
                if ch not in seen:
                    queue.append(ch)
        transitions[st] = row

    flush_map = {"n": "ん"}
    return transitions, flush_map


_DFA, _FLUSH = _build_dfa()
NEG_INF = -1e30


def _logsumexp(a: float, b: float) -> float:
    if a <= NEG_INF / 2:
        return b
    if b <= NEG_INF / 2:
        return a
    if a > b:
        return a + math.log1p(math.exp(b - a))
    return b + math.log1p(math.exp(a - b))


def _collapse_held_vowels(kana: str) -> str:
    if len(kana) <= 1:
        return kana
    out = [kana[0]]
    vowels = frozenset("あいうえお")
    for ch in kana[1:]:
        if ch == out[-1] and ch in vowels:
            continue
        out.append(ch)
    return "".join(out)


def decode_mora_ctc(
    logp: np.ndarray,
    vocab: dict[str, int],
    blank_id: int,
    *,
    beam_width: int = 16,
    top_k: int = 6,
) -> str:
    """Decode CTC frame log-probabilities into a valid hiragana string.

    Each beam key is ``(emitted_kana, dfa_state, last_romaji_char)`` with scores
    ``(p_blank, p_nonblank)``.
    """
    if logp.ndim != 2 or logp.shape[0] == 0:
        return ""
    id_to_char: Dict[int, str] = {}
    for tok, tid in vocab.items():
        if tid != blank_id and len(tok) == 1 and "a" <= tok <= "z":
            id_to_char[int(tid)] = tok

    if not id_to_char:
        return ""
    valid_ids = np.array(sorted(id_to_char.keys()), dtype=np.int64)

    # key: (kana, dfa_state, last_char) -> [p_blank, p_nonblank]
    beams: dict[tuple[str, str, str], list[float]] = {("", "", ""): [0.0, NEG_INF]}

    T = logp.shape[0]
    for t in range(T):
        frame = logp[t]
        b_lp = float(frame[blank_id])
        sub_lp = frame[valid_ids]
        k = min(top_k, valid_ids.size)
        top_idx = np.argpartition(sub_lp, -k)[-k:]
        top_tokens = [(id_to_char[int(valid_ids[i])], float(sub_lp[i])) for i in top_idx]

        nxt: dict[tuple[str, str, str], list[float]] = {}

        def add_score(key: tuple[str, str, str], is_blank: bool, val: float) -> None:
            entry = nxt.get(key)
            if entry is None:
                entry = [NEG_INF, NEG_INF]
                nxt[key] = entry
            idx = 0 if is_blank else 1
            entry[idx] = _logsumexp(entry[idx], val)

        for (kana, state, last_ch), (pb, pnb) in beams.items():
            ptot = _logsumexp(pb, pnb)
            # 1. Stay via blank
            add_score((kana, state, last_ch), True, ptot + b_lp)
            # 2. Stay on same non-blank char without emitting new label
            if last_ch and pnb > NEG_INF / 2:
                tid = vocab.get(last_ch)
                if tid is not None:
                    add_score((kana, state, last_ch), False, pnb + float(frame[tid]))
            # 3. Advance via top_k valid romaji chars
            trans = _DFA.get(state, {})
            for ch, clp in top_tokens:
                if ch not in trans:
                    continue
                nxt_state, emit = trans[ch]
                nxt_kana = kana + emit
                if ch == last_ch:
                    # Same letter repeated requires having passed through blank
                    if pb > NEG_INF / 2:
                        add_score((nxt_kana, nxt_state, ch), False, pb + clp)
                else:
                    add_score((nxt_kana, nxt_state, ch), False, ptot + clp)

        if not nxt:
            break
        ranked = sorted(nxt.items(), key=lambda kv: _logsumexp(kv[1][0], kv[1][1]), reverse=True)
        beams = dict(ranked[:beam_width])

    best_kana = ""
    best_score = NEG_INF
    for (kana, state, _), (pb, pnb) in beams.items():
        sc = _logsumexp(pb, pnb)
        if state in _FLUSH:
            final_kana = kana + _FLUSH[state]
        elif state == "":
            final_kana = kana
        else:
            # incomplete trailing consonant: drop or penalize slightly
            final_kana = kana
            sc -= 2.0
        if sc > best_score:
            best_score = sc
            best_kana = final_kana

    return _collapse_held_vowels(best_kana)
