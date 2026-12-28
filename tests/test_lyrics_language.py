"""Switching the lyrics' language: readings, default backend, and what it does to calibration.

A model that cannot hear the language still returns *some* alignment, and the offset
estimator would happily average the nonsense — that is the failure this guards against.
"""

import numpy as np
import pytest
import soundfile as sf

from kara_align import service as S
from kara_align.auto_calibrate import suggest_calibration
from kara_align.align.backends.fake import ScriptedBackend
from kara_align.reading import cantonese

jyutping = pytest.mark.skipif(cantonese.source() is None, reason="需要 Jyutping 词典")


def _wav(path, seconds=6.0, sr=16000):
    t = np.arange(int(seconds * sr)) / sr
    sf.write(path, (0.2 * np.sin(2 * np.pi * 440 * t)).astype(np.float32), sr)
    return str(path)


def _project(tmp_path, text, mode="lrc", name="proj", config=None):
    h = S.create_dir(tmp_path / name, "t", mode)
    if config is not None:
        S.update_settings(h, config=config)
    pv = S.parse_lyrics(h, text, origin="paste")
    assert pv["error"] is None, pv
    S.apply_lyrics(h, pv["preview_id"])
    return h


def test_a_mandarin_default_project_picks_the_sinophone_backend(tmp_path):
    """Untouched default + Chinese lyrics: the ja-only backend would only see pinyin letters."""
    h = _project(tmp_path, "[00:01.00]我爱你")
    assert h.project.lyrics.language == "zh"
    assert h.project.config.backend == "mms-mixed"


def test_japanese_lyrics_keep_the_ja_backend(tmp_path):
    h = _project(tmp_path, "[00:01.00]きみと")
    assert h.project.config.backend == "mms-ja"


def test_an_explicit_backend_or_model_is_left_alone(tmp_path):
    h = _project(tmp_path, "[00:01.00]我爱你", config={"backend": "mms-ja", "model_id": "someone/else"})
    assert h.project.config.backend == "mms-ja"


@jyutping
def test_switching_to_cantonese_rereads_in_jyutping(tmp_path):
    # standard written Chinese carries no Cantonese marker, so the reading is pinyin until told otherwise
    h = _project(tmp_path, "[00:01.00]我愛你的歌", config={"backend": "scripted"})
    assert h.project.lyrics.language == "zh"
    assert [u.reading for ln in h.project.lyrics.sung_lines() for s in ln.segments for u in s.units][0] == "wo"
    msgs = S.set_lyrics_language(h, "yue")
    assert any("粤语" in m for m in msgs)
    readings = [u.reading for ln in h.project.lyrics.sung_lines() for s in ln.segments for u in s.units]
    assert readings[0] == "ngo"  # 我, not pinyin "wo"
    assert h.project.lyrics.language == "yue"


def test_switching_to_cantonese_moves_the_default_backend(tmp_path):
    h = _project(tmp_path, "[00:01.00]我哋嘅歌")
    assert h.project.config.backend == "mms-mixed"  # zh already moved it
    S.set_lyrics_language(h, "ja")
    assert h.project.config.backend == "mms-ja"
    S.set_lyrics_language(h, "yue")
    assert h.project.config.backend == "mms-mixed"


def test_an_unknown_language_is_rejected(tmp_path):
    h = _project(tmp_path, "[00:01.00]きみと")
    with pytest.raises(S.ServiceError):
        S.set_lyrics_language(h, "klingon")


def test_calibration_is_not_confident_when_the_model_cannot_hear_the_language(tmp_path):
    """The scripted backend claims ja/en only: a Cantonese lyric under it must not be trusted."""
    # this model aligns the letters of the Jyutping perfectly — the point is that a perfect-looking
    # offset from a backend that does not claim the language must still not be applied on its own
    ScriptedBackend.default_script = [("ngodei", 1000, 2600), ("gego", 2900, 4200), ("m", 4500, 4800),
                                      ("hai", 5000, 5400)]
    h = _project(tmp_path, "[00:01.00]我哋\n[00:02.90]嘅歌\n[00:04.50]唔\n[00:05.00]係", config={"backend": "scripted"})
    assert h.project.lyrics.language == "yue"  # 哋 嘅 唔 are Cantonese-only characters
    S.add_audio(h, _wav(tmp_path / "a.wav"), "original")
    out = suggest_calibration(h)
    assert out["confident"] is False
    assert "不支持" in out["reason"]


def test_calibration_stays_confident_for_a_language_the_model_knows(tmp_path):
    """Control: the same four lines in Japanese, same backend, keeps its verdict."""
    ScriptedBackend.default_script = [("kimito", 1000, 1600), ("aruita", 3000, 3600), ("michi", 4500, 4800),
                                      ("sora", 5000, 5400)]
    h = _project(tmp_path, "[00:01.00]きみと\n[00:03.00]あるいた\n[00:04.50]みち\n[00:05.00]そら",
                 config={"backend": "scripted"})
    S.add_audio(h, _wav(tmp_path / "a.wav"), "original")
    assert suggest_calibration(h)["confident"] is True


def test_language_backend_choice_survives_reopen(tmp_path):
    h = _project(tmp_path, "[00:01.00]きみと")
    S.set_lyrics_language(h, "zh")
    assert S.open_dir(h.dir).project.config.backend == "mms-mixed"
    S.set_lyrics_language(h, "ja")
    assert S.open_dir(h.dir).project.config.backend == "mms-ja"


def test_explicit_backend_is_sticky_until_auto_is_requested(tmp_path):
    h = _project(tmp_path, "[00:01.00]我爱你", config={"backend": "mms-ja"})
    assert h.project.config.backend == "mms-ja"
    h = S.open_dir(h.dir)
    S.set_lyrics_language(h, "yue")
    assert h.project.config.backend == "mms-ja"
    S.update_settings(h, config={"backend_auto": True})
    assert S.open_dir(h.dir).project.config.backend == "mms-mixed"
    S.update_settings(h, config={"backend": "mms-mixed"})
    S.set_lyrics_language(h, "ja")
    assert h.project.config.backend == "mms-mixed"


def test_apply_same_matches_the_previous_reading(tmp_path):
    h = _project(tmp_path, "[00:01.00]君と\n[00:02.00]君と\n[00:03.00]君と")
    lines = h.project.lyrics.lines
    first, second, third = [line.segments[0] for line in lines]
    third.reading = "あなた"
    n = S.set_segment_reading(h, lines[0].id, first.id, "クン", ["く", "ん"], apply_same=True)
    assert n == 1
    assert first.reading == second.reading == "くん"
    assert third.reading == "あなた"


@pytest.mark.parametrize("text", ["君と愛", "愛 45%", "愛 45.5%"])
@pytest.mark.parametrize("target", ["zh", "yue"])
def test_language_switch_uses_line_context_around_confirmed_word(tmp_path, text, target):
    h = _project(tmp_path, f"[00:01]{text}\n[00:03]{text}")
    S.set_lyrics_language(h, "ja")
    first, other = h.project.lyrics.sung_lines()
    seg = first.segments[0]
    S.set_segment_reading(h, first.id, seg.id, seg.reading)
    locked = seg.model_dump()
    S.set_lyrics_language(h, target)
    first, other = S.open_dir(h.dir).project.lyrics.sung_lines()
    assert first.segments[0].model_dump() == locked

    def readings(line):
        return [(s.surface, s.lang, [u.reading for u in s.units]) for s in line.segments[1:]]

    assert readings(first) == readings(other)
    assert any(s.units for s in first.segments[1:])


@pytest.mark.parametrize("old,backend,auto", [
    ({"backend": "mms-ja"}, "mms-mixed", True),
    ({"backend": "mms-ja", "backend_auto": False}, "mms-ja", False),
    ({"backend": "mms-ja", "model_revision": "pinned"}, "mms-ja", False),
    ({"backend": "wav2vec2-ctc", "model_id": "custom"}, "wav2vec2-ctc", False),
    ({"backend": "scripted"}, "scripted", False),
])
def test_legacy_backend_migration_preserves_user_selections(tmp_path, old, backend, auto):
    import json

    h = _project(tmp_path, "[00:01]我想你")
    file = h.dir / "project.json"
    data = json.loads(file.read_text("utf-8"))
    data["config"] = old
    file.write_text(json.dumps(data), "utf-8")
    h = S.open_dir(h.dir)
    assert (h.project.config.backend, h.project.config.backend_auto) == (backend, auto)
    S.set_lyrics_language(h, "zh")
    S.prepare_readings(h)
    cfg = S.open_dir(h.dir).project.config
    assert (cfg.backend, cfg.backend_auto) == (backend, auto)
    assert (cfg.model_id, cfg.model_revision) == (old.get("model_id"), old.get("model_revision"))


@pytest.mark.parametrize("backend,model", [("mms-fa", None), ("wav2vec2-ctc", "custom")])
def test_auto_flag_alone_resolves_backend(tmp_path, backend, model):
    h = _project(tmp_path, "[00:01]我想你", config={"backend": backend, "model_id": model})
    S.update_settings(h, config={"backend_auto": True})
    assert h.project.config.backend == "mms-mixed"
    cfg = S.open_dir(h.dir).project.config
    assert cfg.backend_auto and cfg.backend == "mms-mixed" and cfg.model_id is None
