import numpy as np
import pytest

from kara_align.audio.io import load_audio, write_wav
from kara_align.audio.splice import LEVEL_MATCH_TRIM_DB, fmt_gap, normalize_ranges, parse_timepoint, splice_instrumental, vocal_free_gaps


class _Line:
    def __init__(self, start_ms, end_ms, anchor_ms=None):
        self.start_ms = start_ms
        self.end_ms = end_ms
        self.anchor_ms = anchor_ms


def test_vocal_free_gaps_basic():
    lines = [_Line(50_000, 60_000), _Line(90_000, 100_000)]
    gaps = vocal_free_gaps(lines, 130.0)
    assert gaps == [(0.0, 49.0), (61.2, 89.0), (101.2, 130.0)]


def test_vocal_free_gaps_anchor_wins_over_late_start():
    # the aligned start sits late (52.9 s) where the acoustic anchor hears the onset (50.5 s)
    lines = [_Line(52_940, 69_400, anchor_ms=50_552)]
    gaps = vocal_free_gaps(lines, 100.0)
    assert gaps[0][0] == 0.0 and abs(gaps[0][1] - 49.552) < 1e-6
    assert abs(gaps[1][0] - 70.6) < 1e-6 and gaps[1][1] == 100.0


def test_vocal_free_gaps_short_pauses_ignored_and_overlap_merged():
    lines = [_Line(10_000, 12_000), _Line(14_000, 16_000), _Line(15_000, 18_000)]
    # 2 s pauses are below min_gap; overlapping lines keep one span
    gaps = vocal_free_gaps(lines, 100.0)
    assert len(gaps) == 2
    assert gaps[0][0] == 0.0 and abs(gaps[0][1] - 9.0) < 1e-6
    assert abs(gaps[1][0] - 19.2) < 1e-6 and gaps[1][1] == 100.0


def test_splice_instrumental_keeps_original_in_gaps(tmp_path):
    sr = 8000
    rng = np.random.default_rng(0)
    orig = rng.standard_normal(sr).astype(np.float32)[None, :] * 0.15  # PCM16-safe (max < 1)
    inst = rng.standard_normal(sr).astype(np.float32)[None, :] * 0.15
    op, ip, out = tmp_path / "o.wav", tmp_path / "i.wav", tmp_path / "out.wav"
    write_wav(op, orig, sr)
    write_wav(ip, inst, sr)
    rep = splice_instrumental(op, ip, out, [(0.2, 0.4)], fade=0.05)
    assert rep["num_samples"] == sr
    got, _ = load_audio(out)
    mid = slice(int(0.25 * sr), int(0.35 * sr))  # well inside the gap, away from the fades
    np.testing.assert_allclose(got[:, mid], orig[:, mid], atol=0.01)
    far = slice(int(0.6 * sr), int(0.9 * sr))  # outside the gap: the separated instrumental
    np.testing.assert_allclose(got[:, far], inst[:, far], atol=0.01)


def test_splice_downmixes_multichannel_original_to_stem_channels(tmp_path):
    sr = 8000
    original = np.zeros((12, sr), dtype=np.float32)
    original[0] = 0.2
    original[1] = 0.1
    instrumental = np.full((2, sr), 0.05, dtype=np.float32)
    original_path, instrumental_path = tmp_path / "original.wav", tmp_path / "inst.wav"
    output_path = tmp_path / "spliced.wav"
    write_wav(original_path, original, sr)
    write_wav(instrumental_path, instrumental, sr)

    report = splice_instrumental(original_path, instrumental_path, output_path, [(0.2, 0.4)], fade=0.05)

    result, output_sr = load_audio(output_path)
    assert output_sr == sr and result.shape == (2, sr)
    assert report["num_samples"] == sr
    assert result[0, sr // 4] > result[1, sr // 4]
    span = slice(int(0.6 * sr), int(0.9 * sr))
    np.testing.assert_allclose(result[:, span], instrumental[:, span], atol=0.01)


def test_splice_crossfade_fades_the_right_way(tmp_path):
    sr = 8000
    t = np.arange(sr) / sr
    orig = (np.sin(2 * np.pi * 440 * t) * 0.3).astype(np.float32)[None, :]
    inst = (np.sin(2 * np.pi * 55 * t) * 0.3).astype(np.float32)[None, :]
    op, ip, out = tmp_path / "o.wav", tmp_path / "i.wav", tmp_path / "out.wav"
    write_wav(op, orig, sr)
    write_wav(ip, inst, sr)
    splice_instrumental(op, ip, out, [(0.4, 0.8)], fade=0.1)
    got, _ = load_audio(out)
    # Auto-splice fades are fully inside the safe gap, including at its last sample.
    def closer_to_orig(ts: float) -> bool:
        i = int(ts * sr)
        return abs(got[0, i] - orig[0, i]) < abs(got[0, i] - inst[0, i])
    assert closer_to_orig(0.498) and closer_to_orig(0.702)
    np.testing.assert_array_equal(got[:, :3200], load_audio(ip)[0][:, :3200])
    np.testing.assert_array_equal(got[:, 6400:], load_audio(ip)[0][:, 6400:])
    assert not closer_to_orig(0.295) and not closer_to_orig(0.905)
    # no click at the boundaries: per-sample steps stay in the material's own range (440 Hz at 8 kHz ≤ ~0.24)
    for edge in (0.4, 0.8):
        seg = got[0, int((edge - 0.11) * sr):int((edge + 0.11) * sr)]
        assert np.max(np.abs(np.diff(seg))) < 0.25


def test_splice_level_match_matches_surrounding_instrumental(tmp_path):
    sr = 8000
    t = np.arange(sr) / sr
    inst = (0.05 * np.sin(2 * np.pi * 110 * t)).astype(np.float32)[None, :]
    orig = inst + (0.2 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)[None, :]
    op, ip = tmp_path / "o.wav", tmp_path / "i.wav"
    write_wav(op, orig, sr)
    write_wav(ip, inst, sr)

    def rms(x):
        x = x.astype(np.float64)
        return float(np.sqrt((x * x).mean()))

    mid = slice(int(0.5 * sr), int(0.7 * sr))
    out_matched, out_plain = tmp_path / "m.wav", tmp_path / "p.wav"
    splice_instrumental(op, ip, out_matched, [(0.4, 0.8)], fade=0.05, match_level=True)
    splice_instrumental(op, ip, out_plain, [(0.4, 0.8)], fade=0.05)
    matched, _ = load_audio(out_matched)
    plain, _ = load_audio(out_plain)
    # content is the original (440 Hz vocal), but its level is the instrumental's (slightly below),
    # not the original's
    assert np.corrcoef(matched[0, mid], orig[0, mid])[0, 1] > 0.99
    expected = rms(inst[:, mid]) * 10 ** (LEVEL_MATCH_TRIM_DB / 20)
    assert abs(rms(matched[:, mid]) - expected) < 0.12 * expected
    assert abs(rms(plain[:, mid]) - rms(orig[:, mid])) < 0.05 * rms(orig[:, mid])


def test_fmt_gap():
    assert fmt_gap(0.0, 49.552) == "0:00–0:49"
    assert fmt_gap(70.6, 95.1) == "1:10–1:35"


def test_parse_timepoint():
    assert parse_timepoint(95.1) == 95.1
    assert parse_timepoint("1:35") == 95.0
    assert parse_timepoint("1:10.5") == 70.5
    assert parse_timepoint("1:10.500") == 70.5  # mm:ss.000
    assert parse_timepoint("0:00.001") == 0.001
    assert parse_timepoint("49.500") == 49.5
    assert parse_timepoint("1:02:03") == 3723.0
    with pytest.raises(ValueError):
        parse_timepoint("abc")
    with pytest.raises(ValueError):
        parse_timepoint(True)


def test_normalize_ranges_clamps_sorts_and_merges():
    # out of order, overlap, past the end, empty, m:ss strings
    got = normalize_ranges([[100, 200], ("1:10", "1:35"), (190, 400), (5, 5), (-3, 10)], 300.0)
    assert got == [(0.0, 10.0), (70.0, 95.0), (100.0, 300.0)]


def test_normalize_ranges_empty_and_bad():
    assert normalize_ranges([], 300.0) == []
    with pytest.raises(ValueError):
        normalize_ranges([("x", 10)], 300.0)


def test_trim_audible_gaps_trims_around_singing():
    from kara_align.audio.splice import trim_audible_gaps

    sr = 8000
    rng = np.random.default_rng(1)
    # 0–40 s sung at a steady level; 40–60 s is a candidate gap with a sung burst at 45–47 s
    x = np.zeros(60 * sr, dtype=np.float32)
    x[: 40 * sr] = 0.08 * rng.standard_normal(40 * sr)
    x[45 * sr: 47 * sr] = 0.08 * rng.standard_normal(2 * sr)
    kept, rejected = trim_audible_gaps([(40.0, 60.0)], x, sr)
    assert kept == [(40.0, 45.0), (47.0, 60.0)]
    assert rejected == [(45.0, 47.0)]


def test_trim_audible_gaps_rejects_fully_sung_gap():
    from kara_align.audio.splice import trim_audible_gaps

    sr = 8000
    rng = np.random.default_rng(2)
    x = 0.08 * rng.standard_normal(60 * sr).astype(np.float32)  # the whole song sings (misdetected gap)
    kept, rejected = trim_audible_gaps([(40.0, 60.0)], x, sr)
    assert kept == []
    assert rejected == [(40.0, 60.0)]


def test_trim_audible_gaps_quiet_gap_passes_and_silent_vocals_disable():
    from kara_align.audio.splice import trim_audible_gaps

    sr = 8000
    rng = np.random.default_rng(3)
    x = np.zeros(60 * sr, dtype=np.float32)
    x[: 40 * sr] = 0.08 * rng.standard_normal(40 * sr)
    x[41 * sr: 42 * sr] = 0.004 * rng.standard_normal(sr)  # reverb-level residue stays
    kept, rejected = trim_audible_gaps([(40.0, 60.0)], x, sr)
    assert kept == [(40.0, 60.0)] and rejected == []
    kept, rejected = trim_audible_gaps([(40.0, 60.0)], np.zeros(60 * sr, dtype=np.float32), sr)
    assert kept == [(40.0, 60.0)] and rejected == []


def test_safe_fades_keep_rejected_singing_silent(tmp_path):
    from kara_align.audio.splice import trim_audible_gaps

    sr = 8000
    vocals = np.zeros(60 * sr, dtype=np.float32)
    vocals[:40 * sr] = vocals[45 * sr:47 * sr] = vocals[58 * sr:] = 0.5
    kept, rejected = trim_audible_gaps([(40, 60)], vocals, sr)
    assert rejected == [(45, 47), (58, 60)]
    orig = write_wav(tmp_path / "orig.wav", vocals + 0.1, sr)
    inst = write_wav(tmp_path / "inst.wav", np.zeros_like(vocals), sr)
    out = tmp_path / "mixed.wav"
    splice_instrumental(orig, inst, out, kept)
    data, _ = load_audio(out)
    assert not data[:, vocals > 0].any()
    assert data[0, 43 * sr] == pytest.approx(0.1, abs=1e-4)


def test_splice_keeps_headroom_until_output(tmp_path):
    import soundfile as sf
    from kara_align.audio.mix import export_mix_wav

    sr = 48000
    t = np.arange(4 * sr) / sr
    orig = write_wav(tmp_path / "orig.wav", 0.9 * np.sin(2 * np.pi * 440 * t), sr)
    silence = write_wav(tmp_path / "silent.wav", t * 0, sr)
    out = tmp_path / "spliced.wav"
    splice_instrumental(orig, orig, out, [(1, 3)])
    assert sf.info(out).subtype == "FLOAT"
    mix = export_mix_wav(silence, out, tmp_path / "final.wav", p=0)
    assert mix.peak_before > 1.25 and mix.peak_after < 1 and mix.clipped_samples == 0
    splice_instrumental(orig, orig, out, [(1, 3)], final_pcm=True)
    assert sf.info(out).subtype == "PCM_16"
    assert 0.96 < np.max(np.abs(load_audio(out)[0])) < 0.98


@pytest.mark.parametrize("orig_sr,stem_sr", [(48000, 44100), (44100, 48000)])
def test_keep_vocal_and_mix_at_stem_rate(tmp_path, monkeypatch, orig_sr, stem_sr):
    from kara_align import service as S
    from kara_align.models import Line, LyricsDoc

    monkeypatch.setenv("KARA_ALIGN_HOME", str(tmp_path / "home"))
    h = S.create_dir(tmp_path / "song", "t", "lrc")
    for role, sr, freq in [("original", orig_sr, 440), ("vocals", stem_sr, 330), ("instrumental", stem_sr, 110)]:
        wave = 0.1 * np.sin(2 * np.pi * freq * np.arange(sr * 4) / sr)
        S.add_audio(h, write_wav(tmp_path / f"{role}.wav", wave, sr), role)
    h.project.lyrics = LyricsDoc(lines=[Line(text="a", imported_start_ms=1000, imported_end_ms=3000, keep_vocal=True)])
    target = tmp_path / "mix.wav"
    S.export_mix(h, {"vocal_keep_pct": 0}, target, save=False)
    mixed, sr = load_audio(target)
    assert sr == stem_sr and mixed.shape[1] == 4 * sr
    assert np.argmax(abs(np.fft.rfft(mixed[0, sr:2 * sr]))) == 440


def test_shared_instrumental_is_versioned_by_original_for_playback_and_peaks(tmp_path, monkeypatch):
    from kara_align import service as S
    from kara_align.models import Line, LyricsDoc

    monkeypatch.setenv("KARA_ALIGN_HOME", str(tmp_path / "home"))
    sr = 16000
    t = np.arange(sr * 4) / sr
    bed = write_wav(tmp_path / "bed.wav", .1 * np.sin(2 * np.pi * 110 * t), sr)
    versions = {}
    for i, freq in enumerate([440, 880, 440]):
        h = S.create_dir(tmp_path / str(i), "t", "lrc")
        song = write_wav(tmp_path / "song.wav", .1 * np.sin(2 * np.pi * freq * t), sr)
        S.add_audio(h, song, "original")
        inst = S.add_audio(h, bed, "instrumental")
        h.project.lyrics = LyricsDoc(lines=[Line(text="a", imported_start_ms=1000, imported_end_ms=3000, keep_vocal=True)])
        h.save()
        wave = S.peaks(h, inst, 1000)
        version = S.project_view(h)["view"]["audio"]["instrumental"]["keep_vocal_hash"]
        path = S.export_audio_wav(h, inst)
        audio, _ = load_audio(path)
        assert np.argmax(abs(np.fft.rfft(audio[0, sr:2 * sr]))) == freq
        expected = audio[0].reshape(-1, 16).max(axis=1)
        np.testing.assert_allclose(wave["maxs"], expected, atol=1e-4)
        if freq in versions:
            assert versions[freq] == (version, path)
        versions[freq] = version, path
        h.project.lyrics.lines[0].keep_vocal = False
        assert S.peaks(h, inst, 1000)["maxs"] != wave["maxs"]
    assert all(a != b for a, b in zip(versions[440], versions[880]))


def test_separation_only_export_limits_retained_vocals_before_aac(tmp_path, monkeypatch):
    import shutil
    from kara_align import service as S
    from kara_align.models import Line, LyricsDoc

    if not shutil.which("ffmpeg"):
        pytest.skip("needs ffmpeg")
    monkeypatch.setenv("KARA_ALIGN_HOME", str(tmp_path / "home"))
    h = S.create_dir(tmp_path / "song", "t", "lrc")
    sr = 48000
    data = .9 * np.sin(2 * np.pi * 110 * np.arange(4 * sr) / sr)
    for role in ("original", "instrumental", "vocals"):
        path = write_wav(tmp_path / f"{role}.wav", data if role != "vocals" else data * 0, sr)
        S.add_audio(h, path, role)
    h.project.lyrics = LyricsDoc(lines=[Line(text="a", imported_start_ms=1000, imported_end_ms=3000, keep_vocal=True)])
    filename = S.offvocal_video(h)["filename"]
    decoded, _ = load_audio(h.dir / "exports" / filename)
    assert 0.9 < np.max(np.abs(decoded)) < 1


def test_mix_preview_and_export_share_unlimited_splice_and_bus_gain(tmp_path, monkeypatch):
    from kara_align import service as S
    from kara_align.models import Line, LyricsDoc

    monkeypatch.setenv("KARA_ALIGN_HOME", str(tmp_path / "home"))
    h = S.create_dir(tmp_path / "song", "t", "lrc")
    sr = 16000
    data = .9 * np.sin(2 * np.pi * 110 * np.arange(4 * sr) / sr)
    for role in ("original", "vocals", "instrumental"):
        path = write_wav(tmp_path / f"{role}.wav", data if role != "vocals" else data * 0, sr)
        S.add_audio(h, path, role)
    h.project.lyrics = LyricsDoc(lines=[Line(text="a", imported_start_ms=1000, imported_end_ms=3000, keep_vocal=True)])
    inst = h.project.asset("instrumental")
    standalone = S.export_audio_wav(h, inst)
    preview = S.export_audio_wav(h, inst, for_mix=True)
    assert np.max(np.abs(load_audio(standalone)[0])) < 1
    assert np.max(np.abs(load_audio(preview)[0])) > 1.1
    settings = {"vocal_keep_pct": 0, "limiter": "normalize_peak"}
    gain = S.mix_bus_gain(h, settings)
    report = S.export_mix(h, settings, tmp_path / "out.wav", save=False)["report"]
    assert gain["bus_gain"] == report["bus_gain"] < 1
    assert gain["peak_before"] == report["peak_before"]
    h.project.lyrics.lines[0].keep_vocal = False
    assert S.mix_bus_gain(h, settings)["bus_gain"] == 1
