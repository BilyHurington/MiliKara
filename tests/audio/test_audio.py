import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from kara_align.audio import analysis, io, mix, separation, sync
import importlib

resample = importlib.import_module("kara_align.audio.resample")
from kara_align.models import AudioSource


# ---------------------------------------------------------------- resample
def test_to_mono_shapes():
    x = np.stack([np.ones(10), np.zeros(10)]).astype(np.float32)
    assert resample.to_mono(x).shape == (10,)
    assert np.allclose(resample.to_mono(x), 0.5)
    assert resample.to_mono(np.ones(5)).shape == (5,)


def test_to_stereo_channels():
    mono = np.arange(5, dtype=np.float32)
    assert np.array_equal(resample.to_stereo(mono), np.stack([mono, mono]))
    stereo = np.stack([mono, -mono])
    assert np.array_equal(resample.to_stereo(stereo), stereo)

    surround = np.zeros((12, 4), dtype=np.float32)
    surround[0, 0] = 1.0  # front left
    surround[1, 1] = 1.0  # front right
    surround[2, 2] = 1.0  # center
    surround[5, 3] = 1.0  # back right
    downmixed = resample.to_stereo(surround)
    assert downmixed.shape == (2, 4)
    assert downmixed[0, 0] > 0 and downmixed[1, 0] == 0
    assert downmixed[0, 1] == 0 and downmixed[1, 1] > 0
    assert downmixed[0, 2] == downmixed[1, 2] > 0
    assert downmixed[0, 3] == 0 and downmixed[1, 3] > 0

    unknown = np.arange(3 * 5, dtype=np.float32).reshape(3, 5)
    expected_mono = unknown.mean(axis=0)
    assert np.array_equal(resample.to_stereo(unknown), np.stack([expected_mono, expected_mono]))


def test_av3a_original_downmix_preserves_signal_without_clipping(tmp_path):
    sr = 48000
    t = np.arange(sr, dtype=np.float32) / sr
    tone = 0.8 * np.sin(2 * np.pi * 440 * t)
    surround = np.repeat(tone[None, :], 12, axis=0)
    stereo = resample.to_stereo(surround)
    path = tmp_path / "original-audio.wav"
    io.write_wav(path, stereo, sr, subtype="FLOAT")
    rendered, rendered_sr = io.load_audio(path)
    assert rendered_sr == sr and rendered.shape == (2, sr)
    assert np.max(np.abs(rendered)) <= np.max(np.abs(surround)) + 1e-5
    assert np.max(np.abs(rendered)) > 0.75
    assert np.allclose(rendered[0], rendered[1], atol=1e-5)


@pytest.mark.parametrize("sr_from,sr_to,n", [(44100, 16000, 44101), (48000, 16000, 12345), (22050, 44100, 1001)])
def test_resample_length_rule(sr_from, sr_to, n):
    y = resample.resample(np.zeros((2, n), np.float32), sr_from, sr_to)
    assert y.shape == (2, int(n * sr_to / sr_from + 0.5))


def test_resample_preserves_origin():
    sr_from, sr_to = 44100, 16000
    x = np.zeros(44100, np.float32)
    t0 = 0.5
    x[int(t0 * sr_from)] = 1.0
    y = resample.resample(x, sr_from, sr_to)
    peak = int(np.argmax(np.abs(y)))
    assert abs(peak - t0 * sr_to) <= 1


# ---------------------------------------------------------------- io
def _click(sr, dur_s, click_s, ch=1):
    x = np.zeros((ch, int(sr * dur_s)), np.float32)
    i = int(click_s * sr)
    x[:, i:i + 20] = 0.9
    return x


def test_wav_roundtrip_and_probe(tmp_path):
    x = _click(44100, 1.0, 0.3, ch=2)
    p = tmp_path / "a.wav"
    io.write_wav(p, x, 44100)
    y, sr = io.load_audio(p)
    assert sr == 44100 and y.shape == x.shape
    assert np.allclose(y, x, atol=1e-4)
    info = io.probe_audio(p)
    assert info == {"duration_ms": 1000, "sample_rate": 44100, "channels": 2, "num_samples": 44100}
    m, _ = io.load_audio(p, mono=True, target_sr=16000)
    assert m.shape == (1, 16000)


def test_mp3_decode_trims_priming(tmp_path):
    sr = 44100
    click_s = 0.5
    x = _click(sr, 2.0, click_s)
    wav = tmp_path / "c.wav"
    io.write_wav(wav, x, sr)
    mp3 = tmp_path / "c.mp3"
    r = subprocess.run([io.ffmpeg_path(), "-v", "error", "-y", "-i", str(wav), "-b:a", "192k", str(mp3)])
    assert r.returncode == 0
    y, ysr = io.load_audio(mp3)
    assert ysr == sr
    assert abs(y.shape[1] - x.shape[1]) < sr * 0.03  # duration within 30 ms
    onset = int(np.argmax(np.abs(y[0]) > 0.3))
    assert abs(onset - click_s * sr) < sr * 0.002  # priming delay trimmed (<2 ms)


def test_av3a_without_decoder_reports_the_missing_codec(monkeypatch):
    monkeypatch.delenv("KARA_ALIGN_AV3A_DECODER", raising=False)
    monkeypatch.setattr(io, "_av3a_decoder_candidates", lambda: [])
    monkeypatch.setattr(io.shutil, "which", lambda _name: None)
    monkeypatch.setattr(io, "_ffprobe_stream", lambda *_args, **_kwargs: {
        "codec_name": None, "codec_tag_string": "av3a", "sample_rate": 44100, "channels": 12,
    })

    with pytest.raises(io.AudioError, match="Audio Vivid.*当前 FFmpeg 没有对应解码器"):
        io._ffmpeg_decode("song.m4a")


def test_av3a_decoder_auto_discovered_from_default_folder(monkeypatch, tmp_path):
    import soundfile as sf

    monkeypatch.delenv("KARA_ALIGN_AV3A_DECODER", raising=False)
    decoder = tmp_path / "decoders" / "MOLAN-AV3A" / "molan-av3a.exe"
    decoder.parent.mkdir(parents=True)
    decoder.write_bytes(b"")
    monkeypatch.setattr(io, "_av3a_decoder_candidates", lambda: [decoder])
    monkeypatch.setattr(io, "_ffprobe_stream", lambda *_args, **_kwargs: {
        "codec_name": None, "codec_tag_string": "av3a", "sample_rate": 44100, "channels": 12,
    })

    def fake_run_tool(cmd, **kwargs):
        assert kwargs["what"] == "MOLAN-AV3A 解码器"  # molan-av3a: `decode <in> <out>`, no packet extraction
        assert cmd[:2] == [str(decoder), "decode"]
        sf.write(cmd[3], np.zeros((128, 12), dtype=np.float32), 44100)
        return 0, b"", ""

    monkeypatch.setattr(io, "run_tool", fake_run_tool)
    audio, sample_rate = io._ffmpeg_decode("song.m4a")
    assert sample_rate == 44100 and audio.shape == (12, 128)


def test_is_av3a_checks_codec_tag_and_decoder_availability(monkeypatch):
    monkeypatch.setattr(io, "_ffprobe_stream", lambda *_args, **_kwargs: {
        "codec_name": None, "codec_tag_string": "av3a", "sample_rate": 44100, "channels": 12,
    })
    assert io.is_av3a("song.m4a")
    monkeypatch.setattr(io, "_ffprobe_stream", lambda *_args, **_kwargs: {
        "codec_name": "av3a", "codec_tag_string": "av3a", "sample_rate": 44100, "channels": 2,
    })
    assert not io.is_av3a("song.m4a")


def test_av3a_uses_configured_decoder_and_reads_multichannel_wav(monkeypatch, tmp_path):
    import soundfile as sf

    monkeypatch.setattr(io, "_ffprobe_stream", lambda *_args, **_kwargs: {
        "codec_name": None, "codec_tag_string": "av3a", "sample_rate": 44100, "channels": 12,
    })
    decoder = tmp_path / "av3a_decoder.py"
    decoder.write_text("# configured decoder placeholder", encoding="utf-8")
    monkeypatch.setenv("KARA_ALIGN_AV3A_DECODER", str(decoder))
    extracted = []

    def fake_run_tool(cmd, **kwargs):
        if kwargs["what"] == "FFmpeg AV3A 音频包提取":
            Path(cmd[-1]).write_bytes(b"av3a packets")
            return 0, b"", ""
        assert cmd[0] == sys.executable
        assert Path(cmd[1]).name == decoder.name
        assert Path(cmd[2]).suffix == ".av3a"
        sf.write(cmd[3], np.zeros((128, 12), dtype=np.float32), 44100)
        extracted.append(Path(cmd[2]).read_bytes())
        return 0, b"", ""

    monkeypatch.setattr(io, "run_tool", fake_run_tool)
    audio, sample_rate = io._ffmpeg_decode("song.m4a")

    assert sample_rate == 44100
    assert audio.shape == (12, 128)
    assert np.all(audio == 0)
    assert extracted == [b"av3a packets"]


def test_av3a_uses_molan_cli_on_original_container(monkeypatch, tmp_path):
    import soundfile as sf

    monkeypatch.setattr(io, "_ffprobe_stream", lambda *_args, **_kwargs: {
        "codec_name": None, "codec_tag_string": "av3a", "sample_rate": 44100, "channels": 12,
    })
    decoder = tmp_path / "molan-av3a.exe"
    decoder.touch()
    monkeypatch.setenv("KARA_ALIGN_AV3A_DECODER", str(decoder))
    commands = []

    def fake_run_tool(cmd, **kwargs):
        assert kwargs["what"] == "MOLAN-AV3A 解码器"
        sf.write(cmd[-1], np.ones((128, 12), dtype=np.float32) * 0.25, 44100)
        commands.append(cmd)
        return 0, b"", ""

    monkeypatch.setattr(io, "run_tool", fake_run_tool)
    audio, sample_rate = io._ffmpeg_decode("song.m4a")

    assert sample_rate == 44100
    assert audio.shape == (12, 128)
    assert np.allclose(audio, 0.25, atol=1e-4)
    assert len(commands) == 1
    assert commands[0][:3] == [str(decoder), "decode", "song.m4a"]
    assert Path(commands[0][3]).suffix == ".wav"


def test_validate_upload():
    assert io.validate_upload("x.WAV", b"RIFF....WAVEfmt ", 100) == ".wav"
    with pytest.raises(io.AudioError):
        io.validate_upload("x.exe", b"RIFF", 100)
    with pytest.raises(io.AudioError):
        io.validate_upload("x.mp3", b"<html>", 100)
    with pytest.raises(io.AudioError):
        io.validate_upload("x.mp3", b"ID3", 10, max_bytes=5)


def test_import_asset(tmp_path):
    src = tmp_path / "in.wav"
    io.write_wav(src, _click(22050, 0.5, 0.1), 22050)
    proj = tmp_path / "proj"
    a = io.import_asset(src, "original", proj / "assets", AudioSource(kind="upload"), project_dir=proj)
    assert a.path == f"assets/{a.sha256}.wav"
    assert (proj / a.path).exists()
    assert a.sample_rate == 22050 and a.num_samples == 11025 and a.duration_ms == 500
    assert a.source.filename == "in.wav"
    b = io.import_asset(src, "original", proj / "assets", project_dir=proj)
    assert b.sha256 == a.sha256


# ---------------------------------------------------------------- mix
def test_mix_formula_and_percentages():
    sr = 100
    v = np.full(10, 0.2, np.float32)
    i = np.full(10, 0.3, np.float32)
    for p in (0, 20, 100):
        m, rep = mix.mix_stems(v, i, sr, p, 100, limiter="none")
        assert np.allclose(m, p / 100 * 0.2 + 0.3)
        assert rep.bus_gain == 1.0
    m, _ = mix.mix_stems(v, i, sr, 20, 50, master=0.5, limiter="none")
    assert np.allclose(m, 0.5 * (0.2 * 0.2 + 0.5 * 0.3))
    with pytest.raises(mix.MixError):
        mix.mix_stems(v, i, sr, 120, 100)


def test_mix_bus_gain_keeps_ratio():
    v = np.array([0.8, 0.1], np.float32)
    i = np.array([0.8, 0.2], np.float32)
    m, rep = mix.mix_stems(v, i, 10, 100, 100, limiter="normalize_peak", ceiling_dbfs=0.0)
    assert rep.peak_before == pytest.approx(1.6)
    assert rep.bus_gain == pytest.approx(1 / 1.6)
    assert np.allclose(m[0], np.array([1.6, 0.3]) / 1.6, atol=1e-6)
    assert rep.clipped_samples == 0
    m2, rep2 = mix.mix_stems(v, i, 10, 100, 100, limiter="none")
    assert rep2.clipped_samples == 1 and rep2.bus_gain == 1.0


def test_mix_end_padding_and_missing_stem():
    v = np.ones(5, np.float32)
    i = np.ones(8, np.float32)
    m, rep = mix.mix_stems(v, i, 10, 100, 100, limiter="none")
    assert m.shape == (1, 8)
    assert np.allclose(m[0], [2, 2, 2, 2, 2, 1, 1, 1])
    assert rep.notes
    with pytest.raises(mix.MixError):
        mix.mix_stems(None, i, 10, 50)
    with pytest.raises(mix.MixError):
        mix.export_mix_wav(None, "x.wav", "o.wav", 50)


def test_export_mix_wav(tmp_path):
    sr = 8000
    v = np.full((1, sr), 0.1, np.float32)
    ins = np.full((1, sr - 100), 0.2, np.float32)
    io.write_wav(tmp_path / "v.wav", v, sr, "FLOAT")
    io.write_wav(tmp_path / "i.wav", ins, sr, "FLOAT")
    rep = mix.export_mix_wav(tmp_path / "v.wav", tmp_path / "i.wav", tmp_path / "m.wav", 20, 100,
                             original_num_samples=sr, subtype="FLOAT")
    y, ysr = io.load_audio(tmp_path / "m.wav")
    assert ysr == sr and y.shape == (1, sr)
    assert np.allclose(y[0, :100], 0.22, atol=1e-6)
    assert np.allclose(y[0, -50:], 0.02, atol=1e-6)
    assert rep.tracks["vocals"]["gain"] == pytest.approx(0.2)
    assert len(rep.tracks["output"]["sha256"]) == 64


# ---------------------------------------------------------------- sync
def test_estimate_lag():
    sr = 16000
    rng = np.random.default_rng(0)
    ref = rng.standard_normal(sr * 2).astype(np.float32)
    d = int(0.037 * sr)
    late = np.concatenate([np.zeros(d, np.float32), ref[:-d]])
    lag, corr = sync.estimate_lag(ref, late, sr)
    assert lag == pytest.approx(37.0, abs=0.5)
    assert corr > 0.8
    early = np.concatenate([ref[d:], np.zeros(d, np.float32)])
    lag, _ = sync.estimate_lag(ref, early, sr)
    assert lag == pytest.approx(-37.0, abs=0.5)


def test_check_stem_sync_equal_length_not_sync():
    sr = 16000
    rng = np.random.default_rng(1)
    v = rng.standard_normal(sr).astype(np.float32)
    i = rng.standard_normal(sr).astype(np.float32)
    orig = v + i
    shifted_v = np.concatenate([np.zeros(160, np.float32), v[:-160]])  # same length, 10 ms late
    rep = sync.check_stem_sync(orig, shifted_v, sr, "vocals")
    assert rep["length_diff_samples"] == 0 and not rep["ok"]
    good = sync.check_stem_sync(orig, v, sr, "vocals", other_stem=i)
    assert good["ok"] and good["sum_residual_db"] is None or good["sum_residual_db"] < -60


def test_derive_instrumental():
    sr = 16000
    rng = np.random.default_rng(2)
    v = rng.standard_normal(sr).astype(np.float32)
    i = 0.5 * rng.standard_normal(sr).astype(np.float32)
    orig = v + i
    assert np.allclose(sync.derive_instrumental(orig, v, sr), i, atol=1e-5)
    late = np.concatenate([np.zeros(50, np.float32), v[:-50]])
    with pytest.raises(sync.SyncError):
        sync.derive_instrumental(orig, late, sr)
    with pytest.raises(sync.SyncError):
        sync.derive_instrumental(orig, rng.standard_normal(sr).astype(np.float32), sr)


# ---------------------------------------------------------------- analysis
def test_envelope_timing():
    sr = 16000
    x = np.zeros(sr, np.float32)
    x[int(0.5 * sr):int(0.6 * sr)] = 0.5
    env = analysis.rms_envelope_db(x, sr, hop_ms=10, win_ms=30)
    assert len(env) == 100
    loud = np.where(env > -20)[0]
    # centred windows: symmetric spill of one frame on both sides of [500, 600) ms
    assert loud[0] == 49 and loud[-1] == 61
    assert env[50] > env[49] and env[59] > env[61]
    assert env[55] == pytest.approx(20 * np.log10(0.5), abs=0.1)
    assert env[10] <= -100


def test_waveform_peaks_and_json():
    x = np.array([0, 1, -1, 0.5, 0.2], np.float32)
    mins, maxs = analysis.waveform_peaks(x, 10, 2)
    assert np.allclose(mins, [0, -1, 0]) and np.allclose(maxs, [1, 0.5, 0.2])
    j = analysis.peaks_json(x, sr=10, samples_per_peak=2)
    assert j["num_samples"] == 5 and len(j["maxs"]) == 3


# ---------------------------------------------------------------- separation
def test_separation_missing_package(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, "audio_separator", None)
    with pytest.raises(separation.SeparationError, match="audio-separator"):
        separation.separate(tmp_path / "x.wav", tmp_path / "out")


def test_fix_stem_length():
    x = np.arange(12, dtype=np.float32)[None, :]
    y, a = separation.fix_stem_length(x, 10)
    assert y.shape == (1, 10) and a["end_trimmed"] == 2 and np.allclose(y[0], np.arange(10))
    y, a = separation.fix_stem_length(x, 14)
    assert y.shape == (1, 14) and a["end_padded"] == 2 and y[0, 0] == 0 and y[0, -1] == 0
    y, a = separation.fix_stem_length(x, 10, leading_padding=2)
    assert np.allclose(y[0], np.arange(2, 12)) and a["leading_padding_removed"] == 2
    assert not a["stretched"]
    with pytest.raises(separation.SeparationError):
        separation.fix_stem_length(x, 100, max_mismatch=10)


def test_classify_outputs(tmp_path):
    v, i, o = separation._classify_outputs(["s_(Vocals)_m.wav", "s_(Instrumental)_m.wav"], tmp_path)
    assert v.name.startswith("s_(Vocals)") and i.name.startswith("s_(Instrumental)")
    # multi-stem model: no (Instrumental) – caller merges the other stems instead
    v, i, o = separation._classify_outputs(
        ["s_(Vocals)_m.wav", "s_(Drums)_m.wav", "s_(Bass)_m.wav", "s_(Other)_m.wav"], tmp_path)
    assert i is None and [p.name for p in o] == ["s_(Drums)_m.wav", "s_(Bass)_m.wav", "s_(Other)_m.wav"]
    with pytest.raises(separation.SeparationError):
        separation._classify_outputs(["s_(Drums)_m.wav"], tmp_path)


def test_separate_merges_multi_stem_outputs(tmp_path, monkeypatch):
    """A multi-stem model (Demucs) outputs no (Instrumental): its non-vocal stems are summed."""
    import soundfile as sf

    from kara_align.audio import separation as S

    sr, samples = 8000, 4000
    rng = np.random.default_rng(0)
    src = tmp_path / "song.wav"
    sf.write(src, rng.standard_normal((samples, 2)).astype(np.float32) * 0.1, sr)
    monkeypatch.setattr(S, "ensure_available", lambda: "test")
    monkeypatch.setattr(S, "_CHILD_SCRIPT", """
import json, sys
from pathlib import Path
import soundfile as sf
args = json.loads(sys.argv[1])
audio, sr = sf.read(args["input"], always_2d=True)
out = Path(args["out_dir"])
name = Path(args["input"]).stem
files = []
for stem, gain in (("Vocals", 0.5), ("Drums", 0.1), ("Bass", 0.2), ("Other", 0.3)):
    p = out / f"{name}_({stem})_htdemucs_ft.wav"
    sf.write(p, audio * gain, sr)
    files.append(str(p))
print("@@RESULT@@" + json.dumps({"files": files}), flush=True)
""")

    result = S.separate(src, tmp_path / "separation", "demucs-htdemucs")

    original, osr = io.load_audio(src)
    instrumental, isr = io.load_audio(result.instrumental_path)
    vocals, vsr = io.load_audio(result.vocals_path)
    assert osr == isr == vsr == sr
    assert np.allclose(instrumental, 0.6 * original, atol=1e-4)
    assert np.allclose(vocals, 0.5 * original, atol=1e-4)
    assert result.report["instrumental_merged_from"] == [
        "input_(Drums)_htdemucs_ft.wav", "input_(Bass)_htdemucs_ft.wav", "input_(Other)_htdemucs_ft.wav"]


def test_presets():
    names = {p.name for p in separation.PRESETS}
    assert {"bs-roformer", "melband-roformer"} <= names
    assert {"mdx23c-instvoc", "kim-vocal-2", "instvoc-duality-v2",
            "melband-roformer-hi", "karaoke-roformer-hi"} <= names
    assert separation.get_preset("model_bs_roformer_ep_317_sdr_12.9755.ckpt").name == "bs-roformer"
    hi = separation.get_preset("melband-roformer-hi")
    assert hi.pitch_down_semitones == 3 and hi.cleanup_model_filename


def test_pitch_shift_round_trip_preserves_origin_and_length():
    sr = 44100
    x = np.zeros((2, sr), np.float32)
    x[:, int(0.5 * sr)] = 1.0
    lowered, shifted_sr = separation._pitch_down(x, sr, 3)
    assert shifted_sr > sr
    assert abs(lowered.shape[1] - round(sr * 2 ** 0.25)) <= 1
    restored = resample.resample(lowered, shifted_sr, sr)
    assert restored.shape == (2, sr)
    assert int(np.argmax(np.abs(restored[0]))) == int(0.5 * sr)


def test_separate_pitch_shift_and_cleanup_two_pass(tmp_path, monkeypatch):
    """-hi presets: input shifted down before pass 1, stems shifted back, then the instrumental
    is separated once more (cleanup) and what it catches joins the vocals stem."""
    import soundfile as sf

    from kara_align.audio import separation as S

    sr, samples = 44100, 352800
    rng = np.random.default_rng(0)
    source = rng.standard_normal((samples, 2)).astype(np.float32) * 0.1
    src = tmp_path / "song.wav"
    sf.write(src, source, sr, subtype="FLOAT")
    monkeypatch.setattr(S, "ensure_available", lambda: "test")
    monkeypatch.setattr(S, "_CHILD_SCRIPT", """
import json, sys
from pathlib import Path
import soundfile as sf
args = json.loads(sys.argv[1])
audio, sr = sf.read(args["input"], always_2d=True)
out = Path(args["out_dir"])
name = Path(args["input"]).stem
cleanup = name == "cleanup_input"
v, i = out / f"{name}_(Vocals).wav", out / f"{name}_(Instrumental).wav"
sf.write(v, audio * (0.1 if cleanup else 0.5), sr)
sf.write(i, audio * (0.9 if cleanup else 0.5), sr)
print("@@RESULT@@" + json.dumps({"files": [str(v), str(i)]}), flush=True)
""")

    result = S.separate(src, tmp_path / "separation", "melband-roformer-hi")

    vocals, vsr = io.load_audio(result.vocals_path)
    instrumental, isr = io.load_audio(result.instrumental_path)
    assert vsr == isr == sr
    assert vocals.shape == instrumental.shape == (2, samples)
    shifted_sr = round(sr * 2 ** 0.25)
    roundtrip = resample.resample(resample.resample(np.moveaxis(source, -1, 0), sr, shifted_sr), shifted_sr, sr)
    pass1_inst = 0.5 * roundtrip
    assert np.allclose(instrumental, 0.9 * pass1_inst, atol=1e-4)
    assert np.allclose(vocals, 0.5 * roundtrip + 0.1 * pass1_inst, atol=1e-4)
    assert result.report["config"]["pitch_down_semitones"] == 3
    assert result.report["cleanup_pass"]["model_filename"] == "MDX23C-8KFFT-InstVoc_HQ.ckpt"


def test_separator_reads_our_decoded_wav(tmp_path, monkeypatch):
    """The child process must get a WAV from our loader, never the source file
    (some FLACs break libsndfile, and the decode must match alignment's)."""
    import json as _json
    import subprocess as _sp

    import soundfile as _sf

    from kara_align.audio import separation as S

    src = tmp_path / "song.wav"
    _sf.write(src, np.zeros((4410, 2), dtype=np.float32), 44100)
    monkeypatch.setattr(S, "ensure_available", lambda: "test")
    seen = {}

    class FakeProc:
        returncode = 1

        def __init__(self, cmd, **kw):
            import io as streams
            self.stdout = streams.StringIO("")
            self.stderr = streams.TextIOWrapper(streams.BytesIO(b"boom"))
            seen["args"] = _json.loads(cmd[-1])

        def poll(self):
            return 1

        def kill(self):
            pass

    monkeypatch.setattr(S.subprocess, "Popen", FakeProc)
    with pytest.raises(S.SeparationError):
        S.separate(src, tmp_path / "out", "mdx-fast")
    assert seen["args"]["input"].endswith("input.wav")
    data, sr = _sf.read(seen["args"]["input"])
    assert sr == 44100 and data.shape == (4410, 2)


def test_short_melband_input_is_padded_to_model_window_and_cropped(tmp_path, monkeypatch):
    import soundfile as sf

    from kara_align.audio import separation as S

    sr, samples = 44100, 140238
    src = tmp_path / "short.wav"
    sf.write(src, np.zeros((samples, 2), dtype=np.float32), sr, subtype="FLOAT")
    monkeypatch.setattr(S, "ensure_available", lambda: "test")
    monkeypatch.setattr(S, "_CHILD_SCRIPT", """
import json, sys
from pathlib import Path
import soundfile as sf
args = json.loads(sys.argv[1])
audio, sr = sf.read(args["input"], always_2d=True)
assert audio.shape == (352800, 2), audio.shape
out = Path(args["out_dir"])
v, i = out / "short_(Vocals).wav", out / "short_(Instrumental).wav"
sf.write(v, audio, sr)
sf.write(i, audio, sr)
print("@@RESULT@@" + json.dumps({"files": [str(v), str(i)]}), flush=True)
""")

    result = S.separate(src, tmp_path / "separation", "melband-roformer")

    padded_input, _ = io.load_audio(tmp_path / "separation" / "input.wav")
    vocals, _ = io.load_audio(result.vocals_path)
    instrumental, _ = io.load_audio(result.instrumental_path)
    assert padded_input.shape == (2, 352800)
    assert vocals.shape == instrumental.shape == (2, samples)
    assert result.report["config"]["minimum_window_padding_samples"] == 352800 - samples


def test_separator_downmixes_av3a_input_and_reports_conversion(tmp_path, monkeypatch):
    import soundfile as sf

    from kara_align.audio import separation as S

    sr = 8000
    source = np.zeros((sr, 12), dtype=np.float32)
    source[:, 0] = 0.1
    source[:, 1] = 0.2
    source[:, 2] = 0.05
    src = tmp_path / "av3a.wav"
    sf.write(src, source, sr)
    child = """
import json, sys
from pathlib import Path
import numpy as np
import soundfile as sf
args = json.loads(sys.argv[1])
audio, sr = sf.read(args["input"], always_2d=True)
assert audio.shape[1] == 2, audio.shape
out = Path(args["out_dir"])
v, i = out / "song_(Vocals).wav", out / "song_(Instrumental).wav"
sf.write(v, audio * 0.5, sr)
sf.write(i, audio * 0.5, sr)
print("@@RESULT@@" + json.dumps({"files": [str(v), str(i)]}), flush=True)
"""
    monkeypatch.setattr(S, "ensure_available", lambda: "test")
    monkeypatch.setattr(S, "_CHILD_SCRIPT", child)

    result = S.separate(src, tmp_path / "separation", "melband-roformer")

    assert result.report["config"]["input_channels"] == 12
    assert result.report["config"]["separator_channels"] == 2
    assert result.report["config"]["channel_conversion"] == "12-channel AV3A speaker downmix"
    vocals, _ = io.load_audio(result.vocals_path)
    instrumental, _ = io.load_audio(result.instrumental_path)
    assert vocals.shape == instrumental.shape == (2, sr)


def test_separator_pipes_are_drained_and_progress_parsed(tmp_path, monkeypatch):
    """A child that floods stderr (tqdm) must not deadlock; its % is reported."""
    import soundfile as _sf

    from kara_align.audio import separation as S

    src = tmp_path / "song.wav"
    _sf.write(src, np.zeros((4410, 2), dtype=np.float32), 44100)
    monkeypatch.setattr(S, "ensure_available", lambda: "test")
    # a fake child: 400 KB of tqdm-like stderr, then an error exit
    fake = ("import sys,time\nprint('@@SEPARATING@@', file=sys.stderr, flush=True)\n"
            "sys.stderr.write('50%|#|'); sys.stderr.flush(); time.sleep(0.65)\nfor i in range(101):\n    sys.stderr.write(f'\\r{i:3d}%|' + '#' * 4000 + '|')\n"
            "sys.stderr.flush()\nsys.exit(3)\n")
    monkeypatch.setattr(S, "_CHILD_SCRIPT", fake)
    seen = []
    with pytest.raises(S.SeparationError):
        S.separate(src, tmp_path / "out", "mdx-fast", progress=lambda f, m: seen.append((f, m)), stall_s=60)
    assert any("50%" in m for _, m in seen)  # progress reported, no deadlock


def test_separation_is_stopped_only_when_it_makes_no_progress(tmp_path, monkeypatch):
    """A slow child that keeps reporting progress is waited for; a quiet one is stopped."""
    import time

    import soundfile as _sf

    from kara_align.audio import separation as S

    src = tmp_path / "song.wav"
    _sf.write(src, np.zeros((4410, 2), dtype=np.float32), 44100)
    monkeypatch.setattr(S, "ensure_available", lambda: "test")
    # slow but going: a progress line every 0.2 s for 2 s, far longer than the 0.8 s allowed without one
    slow = ("import sys, time\nfor i in range(10):\n    sys.stderr.write(f'\\r{i * 10:3d}%|#|'); sys.stderr.flush()\n"
            "    time.sleep(0.2)\nsys.exit(3)\n")
    monkeypatch.setattr(S, "_CHILD_SCRIPT", slow)
    t0 = time.monotonic()
    with pytest.raises(S.SeparationError, match="退出码 3"):  # ran to its end
        S.separate(src, tmp_path / "out", "mdx-fast", stall_s=0.8)
    assert time.monotonic() - t0 >= 1.8
    # The device, phase and model should survive a stalled child.
    monkeypatch.setattr(S, "_CHILD_SCRIPT", "import sys,time\nprint('@@LOADING@@', file=sys.stderr, flush=True)\ntime.sleep(30)\n")
    t0 = time.monotonic()
    with pytest.raises(S.SeparationError, match="加载模型.*没有任何进展.*UVR-MDX.*设备 auto"):
        S.separate(src, tmp_path / "out2", "mdx-fast", stall_s=0.8)
    assert time.monotonic() - t0 < 10


def test_separator_download_file_growth_counts_as_progress(tmp_path, monkeypatch):
    import time

    from kara_align.audio import separation as S

    src = tmp_path / "song.wav"
    io.write_wav(src, np.zeros((2, 4410), np.float32), 44100)
    monkeypatch.setattr(S, "ensure_available", lambda: "test")
    monkeypatch.setattr(S, "_CHILD_SCRIPT", (
        "import json,sys,time,pathlib\n"
        "a=json.loads(sys.argv[1]); p=pathlib.Path(a['model_dir'])/'download.part'\n"
        "for i in range(10):\n"
        "  with p.open('ab') as f: f.write(b'x'*1024)\n"
        "  time.sleep(0.2)\n"
        "sys.exit(3)\n"
    ))
    t0 = time.monotonic()
    with pytest.raises(S.SeparationError, match="退出码 3"):
        S.separate(src, tmp_path / "out", "mdx-fast", stall_s=0.8)
    assert time.monotonic() - t0 >= 1.8


def test_separator_repeated_log_chatter_does_not_hide_stall(tmp_path, monkeypatch):
    import time

    from kara_align.audio import separation as S

    src = tmp_path / "song.wav"
    io.write_wav(src, np.zeros((2, 4410), np.float32), 44100)
    monkeypatch.setattr(S, "ensure_available", lambda: "test")
    monkeypatch.setattr(S, "_CHILD_SCRIPT", (
        "import sys,time\n"
        "for i in range(50):\n"
        "  print('waiting', file=sys.stderr, flush=True)\n"
        "  time.sleep(0.2)\n"
    ))
    t0 = time.monotonic()
    with pytest.raises(S.SeparationError, match="没有任何进展"):
        S.separate(src, tmp_path / "out", "mdx-fast", stall_s=0.8)
    assert time.monotonic() - t0 < 3


def test_separator_cancel_stops_waiting_child(tmp_path, monkeypatch):
    import threading
    import time

    from kara_align.audio import separation as S
    from kara_align.interfaces import CancelToken, Cancelled

    src = tmp_path / "song.wav"
    io.write_wav(src, np.zeros((2, 4410), np.float32), 44100)
    monkeypatch.setattr(S, "ensure_available", lambda: "test")
    monkeypatch.setattr(S, "_CHILD_SCRIPT", "import time\ntime.sleep(30)\n")
    token = CancelToken()
    timer = threading.Timer(0.5, token.cancel)
    timer.start()
    t0 = time.monotonic()
    try:
        with pytest.raises(Cancelled):
            S.separate(src, tmp_path / "out", "mdx-fast", cancel=token, stall_s=10)
    finally:
        timer.join()
    assert time.monotonic() - t0 < 3


def test_write_stem_flac_and_float_fallback(tmp_path):
    from kara_align.audio.io import load_audio, write_stem

    sr = 44100
    t = np.arange(sr, dtype=np.float32) / sr
    x = (0.5 * np.sin(2 * np.pi * 440 * t))[None, :].repeat(2, 0)
    p = write_stem(tmp_path / "vocals", x, sr)
    assert p.suffix == ".flac"
    y, ysr = load_audio(p)
    assert ysr == sr and y.shape == x.shape and np.max(np.abs(y - x)) < 1e-6
    loud = x * 3  # above full scale: must not be clipped
    p2 = write_stem(tmp_path / "inst", loud, sr)
    assert p2.suffix == ".wav"
    z, _ = load_audio(p2)
    assert np.allclose(z, loud, atol=1e-6)


def test_cpu_only_separation_hides_the_gpu_without_breaking_torch(tmp_path):
    """"仅 CPU": the separator's child reports no GPU, and torch._dynamo (imported on the ONNX models'
    path, MDX-Net) still loads — it reads __wrapped__ from the functions the child replaces."""
    import importlib.util
    import json
    import subprocess
    import sys

    if importlib.util.find_spec("torch") is None:
        pytest.skip("needs torch (the separation extras)")

    from kara_align.audio import separation as S

    head = S._CHILD_SCRIPT.split("from audio_separator")[0]
    check = head + "import torch._dynamo\nprint(torch.cuda.is_available(), torch.backends.mps.is_available())\n"
    r = subprocess.run([sys.executable, "-c", check, json.dumps({"device": "cpu"})],
                       capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stderr[-2000:]
    assert r.stdout.split() == ["False", "False"]
