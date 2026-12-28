"""Tests for mixed-script ruby (hiragana/katakana/romaji/custom ruby_text),
multi-category ruby targets, Western word support, and selective kana alignment."""

from __future__ import annotations

import re

from fastapi.testclient import TestClient

from kara_align import service as S
from kara_align.align.decoding import prepare
from kara_align.interfaces import TokenizedUnit
from kara_align.karaoke import ass as A
from kara_align.lyrics.parse import parse_lyrics_text
from kara_align.models import (
    AlignConfig,
    AlignmentResult,
    BackendInfo,
    InputSnapshot,
    KaraokeStyle,
    Line,
    LineTiming,
    LyricsDoc,
    Project,
    Segment,
    Unit,
    UnitTiming,
)
from kara_align.reading.japanese import rule_segments
from kara_align.reading.prepare import prepare_doc, prepare_line, set_same_surface_readings, set_segment_reading
from kara_align.reading.profiles import get_profile
from kara_align.web.server import create_app


def _times(line: Line, t0: int = 1000, step: int = 200):
    out, t = {}, t0
    for u in line.units():
        out[u.id] = (t, t + step)
        t += step
    return out


def test_western_tokenization_accents_contractions_and_brackets():
    for text in ("étoile", "Über alles", "C'est la vie", "rendez-vous", "Don't stop"):
        segs = rule_segments(text)
        assert "".join(s.surface for s in segs) == text
        words = [s for s in segs if s.units]
        assert words and all(s.lang == "en" for s in words)

    # Accented Latin words fold cleanly into ASCII for English alignment when needed
    assert [s.reading for s in rule_segments("étoile") if s.units] == ["etoile"]
    assert [s.reading for s in rule_segments("Über") if s.units] == ["uber"]
    assert [s.reading for s in rule_segments("C'est") if s.units] == ["c'est"]

    # Bracketed kana readings fold onto Western words too
    segs = rule_segments("Magica(マジカ)とétoile（エトワール）")
    assert "".join(s.surface for s in segs) == "Magica(マジカ)とétoile（エトワール）"
    magica = next(s for s in segs if s.surface == "Magica")
    etoile = next(s for s in segs if s.surface == "étoile")
    assert (magica.reading, magica.katakana, magica.show_ruby) == ("まじか", True, True)
    assert [u.ruby or u.reading for u in magica.units] == ["マ", "ジ", "カ"]
    assert (etoile.reading, etoile.katakana, etoile.show_ruby) == ("えとわーる", True, True)
    assert [s.surface for s in segs if s.hidden] == ["(マジカ)", "（エトワール）"]


def test_manual_western_reading_mixed_ruby_and_apply_same():
    doc = LyricsDoc(lines=[
        Line(text="Magicaの夜"),
        Line(text="Magicaを歌う"),
    ])
    prepare_doc(doc)
    seg1 = next(s for s in doc.lines[0].segments if s.surface == "Magica")
    assert seg1.lang == "en"

    set_segment_reading(
        doc.lines[0],
        seg1.id,
        "マジカ",
        confirm=True,
        ruby="show",
        ruby_script="as_written",
        ruby_text="Magica*",
        align_mode="auto",
    )
    n = set_same_surface_readings(
        doc,
        surface=seg1.surface,
        lang=seg1.lang,
        reading="マジカ",
        confirm=True,
        ruby="show",
        ruby_script="as_written",
        ruby_text="Magica*",
        align_mode="auto",
        skip_id=seg1.id,
        match_langs=("en", "ja"),
    )
    assert n == 0  # the other word has a different English reading
    other = next(s for s in doc.lines[1].segments if s.surface == "Magica")
    assert other.reading == "magica"
    set_segment_reading(doc.lines[1], other.id, "マジカ", confirm=True, ruby="show",
                        ruby_script="as_written", ruby_text="Magica*", align_mode="auto")
    for ln in doc.lines:
        m = next(s for s in ln.segments if s.surface == "Magica")
        assert (m.lang, m.reading, m.katakana, m.show_ruby, m.ruby_script, m.ruby_text) == (
            "ja", "まじか", True, True, "as_written", "Magica*",
        )
        assert [u.ruby for u in m.units] == ["マ", "ジ", "カ"]

    # Mixed hiragana + katakana within one word (すテキ) preserves per-unit ruby
    ln3 = Line(text="素敵")
    prepare_line(ln3)
    s3 = ln3.segments[0]
    set_segment_reading(ln3, s3.id, "すテキ")
    assert s3.reading == "すてき"
    assert not s3.katakana  # not pure katakana, yet individual morae remember katakana
    assert [u.reading for u in s3.units] == ["す", "て", "き"]
    assert [u.ruby for u in s3.units] == ["", "テ", "キ"]


def test_selective_kana_alignment_for_manual_katakana_western_words():
    doc = parse_lyrics_text("my Magica love World", mode="plain").doc
    ln = doc.lines[0]
    ln.segments = [
        # AI-annotated English word: MUST keep English-letter alignment
        Segment(
            surface="my",
            reading="まい",
            lang="ja",
            reading_source="ai",
            units=[Unit(reading="ま"), Unit(reading="い")],
        ),
        Segment(surface=" ", units=[]),
        # Manually katakana-annotated Western word (auto): switches to Japanese kana morae!
        Segment(
            surface="Magica",
            reading="まじか",
            lang="ja",
            katakana=True,
            reading_source="manual",
            units=[Unit(reading="ま", ruby="マ"), Unit(reading="じ", ruby="ジ"), Unit(reading="か", ruby="カ")],
        ),
        Segment(surface=" ", units=[]),
        # AI-annotated katakana word (not manual): still aligns on English letters
        Segment(
            surface="love",
            reading="らぶ",
            lang="ja",
            katakana=True,
            reading_source="ai",
            units=[Unit(reading="ら", ruby="ラ"), Unit(reading="ぶ", ruby="ブ")],
        ),
        Segment(surface=" ", units=[]),
        # Explicit align_mode="kana" overrides even AI source
        Segment(
            surface="World",
            reading="わーるど",
            lang="ja",
            reading_source="ai",
            align_mode="kana",
            units=[Unit(reading="わ"), Unit(reading="ー", flags=["long"]), Unit(reading="る"), Unit(reading="ど")],
        ),
    ]

    seen = {}

    def tokenize(ids, texts):
        seen.update(zip(ids, texts))
        return [TokenizedUnit(i, [1] * max(1, len(t)), []) for i, t in zip(ids, texts)]

    prep = prepare(doc, get_profile("ja-hepburn"), tokenize)
    got = [seen[u.id] for s in ln.segments for u in s.units]
    assert got == [
        "m", "y",              # my (AI -> English letters)
        "ma", "ji", "ka",      # Magica (manual katakana -> Japanese morae!)
        "lo", "ve",            # love (AI -> English letters)
        "wa", "", "ru", "do",  # World (explicit align_mode="kana" -> Japanese morae)
    ]
    assert all(prep.units[u.id].english for u in ln.segments[0].units)
    assert not any(prep.units[u.id].english for u in ln.segments[2].units)
    assert all(prep.units[u.id].english for u in ln.segments[4].units)
    assert not any(prep.units[u.id].english for u in ln.segments[6].units)

    # detail_revision changes when switching AI katakana <-> manual katakana or changing align_mode
    rev_before = doc.detail_revision()
    ln.segments[4].reading_source = "manual"
    rev_manual = doc.detail_revision()
    assert rev_manual != rev_before

    # Explicit align_mode="latin" on manual katakana Western word forces English-letter alignment
    ln.segments[2].align_mode = "latin"
    rev_latin = doc.detail_revision()
    assert rev_latin != rev_manual

    seen_latin = {}
    prep_latin = prepare(doc, get_profile("ja-hepburn"), lambda ids, texts: (seen_latin.update(zip(ids, texts)), [TokenizedUnit(i, [1] * max(1, len(t)), []) for i, t in zip(ids, texts)])[1])
    assert [seen_latin[u.id] for u in ln.segments[2].units] == ["ma", "gi", "ca"]
    assert all(prep_latin.units[u.id].english for u in ln.segments[2].units)


def test_mixed_script_and_multi_target_ass_rendering(tmp_path):
    h = S.create_dir(tmp_path / "p", "mixed", mode="plain")
    pv = S.parse_lyrics(h, "運命の素敵と宿敵とMagicaと星", origin="paste")
    S.apply_lyrics(h, pv["preview_id"])
    ln = h.project.lyrics.lines[0]

    def seg(surf: str) -> Segment:
        return next(s for s in ln.segments if s.surface == surf)

    # 1. 運命 -> default hiragana (うんめい)
    set_segment_reading(ln, seg("運命").id, "うんめい")
    # 2. 素敵 -> intra-word mixed hiragana + katakana (すテキ)
    set_segment_reading(ln, seg("素敵").id, "すテキ")
    # 3. 宿敵 -> pure katakana ateji (ライバル)
    set_segment_reading(ln, seg("宿敵").id, "ライバル")
    # 4. Magica -> manual katakana (マジカ), auto show_ruby=None
    set_segment_reading(ln, seg("Magica").id, "マジカ")
    # 5. 星 -> Option B custom ruby_text (Étoile), while keeping alignment reading ほし
    set_segment_reading(ln, seg("星").id, "ほし", ruby_text="Étoile")

    # Default targets (kanji + digit): Magica has no ruby yet unless 'latin' target is enabled
    st = KaraokeStyle()
    st.ruby.script = "mixed"
    ch_default = A.build_chunks(ln, _times(ln), st, {})
    rubies_default = {c.base_text: c.ruby_text for c in ch_default}
    assert rubies_default["運命"] == "うんめい"
    assert rubies_default["素敵"] == "すテキ"
    assert rubies_default["宿敵"] == "ライバル"
    assert rubies_default["Magica"] == ""
    assert rubies_default["星"] == "Étoile"

    # Targets with kanji + digit + kana (without latin) keeps Magica without ruby
    st.ruby.targets = ["kanji", "digit", "kana"]
    ch_no_latin = A.build_chunks(ln, _times(ln), st, {})
    assert {c.base_text: c.ruby_text for c in ch_no_latin}["Magica"] == ""

    # Chinese segment with pinyin units must not emit pinyin as ruby by default,
    # while explicit custom ruby_text still renders
    zh_seg = Segment(surface="你好", lang="zh", reading="ni3hao3", units=[Unit(reading="ni3"), Unit(reading="hao3")])
    zh_line = Line(text="你好", segments=[zh_seg])
    st_zh = KaraokeStyle()
    st_zh.ruby.targets = ["kanji", "digit", "latin", "kana"]
    assert A.build_chunks(zh_line, _times(zh_line), st_zh, {})[0].ruby_text == ""
    zh_seg.ruby_text = "ニーハオ"
    assert A.build_chunks(zh_line, _times(zh_line), st_zh, {})[0].ruby_text == "ニーハオ"

    # Enable 'latin' target in targets list + single-word romaji override on 運命
    st.ruby.targets = ["kanji", "digit", "latin"]
    seg("運命").ruby_script = "romaji"
    # Fake romaji dict as build_ass builds when any segment uses romaji
    romaji = {u.id: t for s in ln.segments for u, t in zip(
        s.units, get_profile("ja-hepburn").unit_texts([u.reading for u in s.units], [s.lang] * len(s.units), [u.flags for u in s.units])
    )}
    ch_mixed = A.build_chunks(ln, _times(ln), st, romaji)
    rubies_mixed = {c.base_text: c.ruby_text for c in ch_mixed}
    assert rubies_mixed["運命"] == "unmei"
    assert rubies_mixed["素敵"] == "すテキ"
    assert rubies_mixed["宿敵"] == "ライバル"
    assert rubies_mixed["Magica"] == "マジカ"
    assert rubies_mixed["星"] == "Étoile"
    # Verify full ASS generation works in both sweep="own" and sweep="base"
    times = _times(ln)
    res = AlignmentResult(
        mode="plain",
        backend=BackendInfo(name="fake", model_id="fake", profile="ja-hepburn", sample_rate=16000),
        config=AlignConfig(),
        snapshot=InputSnapshot(
            mode="plain",
            lyrics_text_revision=h.project.lyrics.text_revision(),
            lyrics_reading_revision=h.project.lyrics.reading_revision(),
            audio_asset_id="a1",
            audio_sha256="0" * 64,
            audio_role="original",
            line_ids=[ln.id],
            config_hash="0" * 64,
        ),
        lines=[LineTiming(line_id=ln.id, start_ms=1000, end_ms=1000 + len(ln.units()) * 200)],
        units=[
            UnitTiming(unit_id=u.id, line_id=ln.id, segment_id=s.id, reading=u.reading,
                       start_ms=times[u.id][0], end_ms=times[u.id][1])
            for s in ln.segments for u in s.units
        ],
    )
    ass_own, _ = A.build_ass(h.project, res, st)
    plain_own = re.sub(r"\{[^}]*\}", "", ass_own)
    assert "unmei" in plain_own and "すテキ" in plain_own and "ライバル" in plain_own and "マジカ" in plain_own and "Étoile" in plain_own
    st.ruby.sweep = "base"
    ass_base, _ = A.build_ass(h.project, res, st)
    plain_base = re.sub(r"\{[^}]*\}", "", ass_base)
    assert "unmei" in plain_base and "すテキ" in plain_base and "ライバル" in plain_base and "マジカ" in plain_base and "Étoile" in plain_base


def test_http_segment_and_style_mixed_ruby_roundtrip(tmp_path):
    app = create_app(tmp_path)
    with TestClient(app) as c:
        pid = c.post("/api/projects", json={"name": "mix", "mode": "plain"}).json()["project"]["id"]
        pv = c.post(f"/api/projects/{pid}/lyrics/parse", json={"text": "Magicaの夜"}).json()
        view = c.post(f"/api/projects/{pid}/lyrics/apply", json={"preview_id": pv["preview_id"]}).json()
        ln = view["project"]["lyrics"]["lines"][0]
        magica = next(s for s in ln["segments"] if s["surface"] == "Magica")

        out = c.put(f"/api/projects/{pid}/lines/{ln['id']}/segments/{magica['id']}", json={
            "reading": "マジカ",
            "ruby": "show",
            "ruby_script": "romaji",
            "ruby_text": "Majika",
            "align_mode": "kana",
            "apply_same": False,
        })
        assert out.status_code == 200
        updated = next(s for s in out.json()["project"]["lyrics"]["lines"][0]["segments"] if s["id"] == magica["id"])
        assert updated["lang"] == "ja"
        assert updated["reading"] == "まじか"
        assert updated["ruby_script"] == "romaji"
        assert updated["ruby_text"] == "Majika"
        assert updated["align_mode"] == "kana"
        assert updated["show_ruby"] is True
        assert [u["ruby"] for u in updated["units"]] == ["マ", "ジ", "カ"]

        # Verify Pydantic Project validation + fresh GET roundtrip
        validated = Project.model_validate(out.json()["project"])
        v_seg = next(s for s in validated.lyrics.lines[0].segments if s.id == magica["id"])
        assert v_seg.align_mode == "kana"

        got_res = c.get(f"/api/projects/{pid}")
        assert got_res.status_code == 200
        g_seg = next(s for s in got_res.json()["project"]["lyrics"]["lines"][0]["segments"] if s["id"] == magica["id"])
        assert g_seg["align_mode"] == "kana"
        assert g_seg["ruby_script"] == "romaji"
        assert g_seg["ruby_text"] == "Majika"
        assert [u["ruby"] for u in g_seg["units"]] == ["マ", "ジ", "カ"]

        style_res = c.put(f"/api/projects/{pid}/karaoke", json={
            "ruby": {"script": "mixed", "targets": ["kanji", "digit", "latin"]},
        })
        assert style_res.status_code == 200
        ruby = style_res.json()["ruby"]
        assert ruby["script"] == "mixed"
        assert ruby["targets"] == ["kanji", "digit", "latin"]
        assert ruby["target"] == "kanji"
