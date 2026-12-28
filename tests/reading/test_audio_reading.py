"""Tests for audio-grounded Japanese reading annotation (ASR + CTC verification + API)."""

from __future__ import annotations

import json
import os
import threading
import types
import wave
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from kara_align import pipeline as P
from kara_align import service as S
from kara_align.align.backends.fake import VOCAB, ScriptedBackend
from kara_align.interfaces import CancelToken, Cancelled
from kara_align.models import Line, LyricsDoc, Segment, Unit
from kara_align.reading import asr
from kara_align.reading.align_kana import extract_segment_readings
from kara_align.reading.audio_reading import analyze_audio_readings
from kara_align.reading.lyrics_dict import LYRICS_CANDIDATES, candidates_for_segment
from kara_align.reading.mora_ctc import decode_mora_ctc
from kara_align.reading.prepare import prepare_doc
from kara_align.settings import AiSettings
from kara_align.web.server import create_app


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("KARA_ALIGN_HOME", str(tmp_path / "home"))


def _write_wav(path: Path, duration_s: float = 4.0, sr: int = 16000) -> Path:
    n = int(duration_s * sr)
    t = np.linspace(0, duration_s, n, endpoint=False)
    sig = (0.2 * np.sin(2 * np.pi * 440.0 * t)).astype(np.float32)
    pcm = np.clip(sig * 32767.0, -32768, 32767).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())
    return path


def test_lyrics_dict_and_candidates():
    assert len(LYRICS_CANDIDATES) >= 120
    seg = Segment(surface="明日", reading="あした", lang="ja", units=[Unit(reading="あ"), Unit(reading="し"), Unit(reading="た")])
    cands = [r for r, _ in candidates_for_segment(seg)]
    assert "あした" in cands
    assert "あす" in cands

    seg_num = Segment(surface="4", reading="よん", lang="ja", units=[Unit(reading="よ"), Unit(reading="ん")])
    num_cands = [r for r, _ in candidates_for_segment(seg_num)]
    assert "よ" in num_cands and "ふぉー" in num_cands

    seg_let = Segment(surface="R", reading="あーる", lang="ja", units=[Unit(reading="あーる")])
    assert candidates_for_segment(seg_let)[0][0] == "あーる"


def test_align_kana_polyphone_long_mark_and_open_ateji():
    doc = LyricsDoc(
        language="ja",
        lines=[
            Line(id="L0001", text="明日も", imported_start_ms=0),
            Line(id="L0002", text="今日を逝く", imported_start_ms=1000),
            Line(id="L0003", text="この運命を", imported_start_ms=2000),
            Line(id="L0004", text="未知の場所", imported_start_ms=3000),
        ],
    )
    prepare_doc(doc)

    # 1. Polyphone disambiguation: あす vs あした
    r1 = extract_segment_readings(doc.lines[0], "あすも")
    assert len(r1.proposals) == 1
    assert r1.proposals[0].new_reading == "あす"
    assert r1.proposals[0].match_kind == "dict"

    # 2. Long vowel mark snapping (きょー -> きょう) + okurigana preservation (逝く -> ゆく)
    r2 = extract_segment_readings(doc.lines[1], "きょーをゆく")
    by_surf = {p.surface: p for p in r2.proposals}
    assert by_surf["今日"].new_reading == "きょう"
    assert by_surf["逝く"].new_reading == "ゆく"

    # 3. Leading/trailing bleed + ateji snapping (運命 -> さだめ)
    r3 = extract_segment_readings(doc.lines[2], "あこのさだめをん")
    assert r3.proposals[0].new_reading == "さだめ"
    assert r3.anchor_quality >= 0.5

    # 4. Open-set ASR when not in dictionary (場所 sung as せかい via ateji)
    r4 = extract_segment_readings(doc.lines[3], "みちのせかい")
    by_surf4 = {p.surface: p for p in r4.proposals}
    assert by_surf4["場所"].new_reading == "せかい"
    assert by_surf4["場所"].match_kind == "open_asr"


def test_align_kana_respects_locked_segments():
    doc = LyricsDoc(language="ja", lines=[Line(id="L0001", text="明日へ")])
    prepare_doc(doc)
    doc.lines[0].segments[0].confirmed = True
    res = extract_segment_readings(doc.lines[0], "あすえ")
    assert res.proposals == []


def test_mora_ctc_beam_search():
    backend = ScriptedBackend([("konosadameo", 100, 1900)])
    audio = np.zeros(int(2.2 * 16000), dtype=np.float32)
    em = backend.emissions(audio)
    kana = decode_mora_ctc(em.logp, VOCAB, em.blank_id)
    assert kana == "このさだめお"


def test_audio_reading_verification_and_apply(tmp_path):
    h = S.create_dir(tmp_path / "proj", "song", mode="lrc")
    wav = _write_wav(tmp_path / "song.wav", duration_s=4.5)
    S.add_media(h, wav, "original", filename="song.wav")

    lrc = "[00:00.50]この運命を\n[00:02.50]君と歩く\n"
    pv = S.parse_lyrics(h, lrc, mode="lrc")
    S.apply_lyrics(h, pv["preview_id"])
    S.calibration_op(h, "confirm-zero")

    # Scripted acoustic emissions actually sing "konosadameo" (さだめ) on line 1
    backend = ScriptedBackend([
        ("konosadameo", 500, 1900),
        ("kimitoaruku", 2500, 3900),
    ])

    call_idx = {"n": 0}

    def fake_transcribe_seq(slice_16k: np.ndarray) -> str:
        call_idx["n"] += 1
        return "このさだめを" if call_idx["n"] == 1 else "きみとあるく"

    out = analyze_audio_readings(
        h,
        preset="kana-whisper",
        use_ctc_verify=True,
        transcribe_fn=fake_transcribe_seq,
        backend=backend,
    )
    rep = out["report"]
    meta = out["audio_meta"]
    l1_id = h.project.lyrics.sung_lines()[0].id
    assert meta["lines"][l1_id]["confidence"] == "high"
    seg_info = meta["lines"][l1_id]["segments"][0]
    assert seg_info["surface"] == "運命"
    assert seg_info["old_reading"] == "うんめい"
    assert seg_info["new_reading"] == "さだめ"
    assert seg_info["delta_score"] is not None and seg_info["delta_score"] > 0

    # Apply with reading_source="asr"
    summary = S.apply_audio_readings(h, out["report_id"], [l1_id])
    assert l1_id in summary["applied"]
    seg_after = next(s for s in h.project.lyrics.lines[0].segments if s.surface == "運命")
    assert seg_after.reading == "さだめ"
    assert seg_after.reading_source == "asr"


def test_audio_reading_mms_dict_stage1_end_to_end(tmp_path):
    h = S.create_dir(tmp_path / "proj_dict", "song", mode="lrc")
    wav = _write_wav(tmp_path / "dict.wav", duration_s=2.8)
    S.add_media(h, wav, "original", filename="dict.wav")
    pv = S.parse_lyrics(h, "[00:00.40]この運命を\n", mode="lrc")
    S.apply_lyrics(h, pv["preview_id"])
    S.calibration_op(h, "confirm-zero")

    backend = ScriptedBackend([("konosadameo", 400, 2000)])
    out = analyze_audio_readings(
        h,
        preset="mms-dict",
        use_ctc_verify=True,
        backend=backend,
    )
    l1_id = h.project.lyrics.sung_lines()[0].id
    line_meta = out["audio_meta"]["lines"][l1_id]
    assert line_meta["confidence"] == "high"
    assert line_meta["segments"][0]["match_kind"] == "mms_dict"
    assert line_meta["segments"][0]["new_reading"] == "さだめ"


@pytest.mark.parametrize("language,reading", [("zh", "wo"), ("yue", "ngo")])
def test_listening_preserves_other_languages_and_custom_ruby(tmp_path, language, reading):
    h = S.create_dir(tmp_path / "song", "song", mode="lrc")
    S.add_media(h, _write_wav(tmp_path / "song.wav", 3.0), "original")
    pv = S.parse_lyrics(h, "[00:00.40]この運命を我\n", mode="lrc")
    S.apply_lyrics(h, pv["preview_id"])
    S.calibration_op(h, "confirm-zero")
    line = h.project.lyrics.sung_lines()[0]
    line.segments[-1] = Segment(surface="我", reading=reading, lang=language, units=[Unit(reading=reading)],
                                reading_source="rule", ruby_text="このまま")
    target = next(s for s in line.segments if s.surface == "運命")
    before = [s.model_dump() for s in line.segments if s.id != target.id]
    out = analyze_audio_readings(h, preset="mms-dict", backend=ScriptedBackend([("konosadameo", 400, 2000)]))
    assert out["report"]["lines"][0]["status"] == "ok"
    target.ruby_text = "custom"
    summary = S.apply_audio_readings(h, out["report_id"], [line.id])
    assert summary["applied"] == [line.id]
    updated = h.project.lyrics.sung_lines()[0].segments
    changed = next(s for s in updated if s.id == target.id)
    assert (changed.reading, changed.ruby_text) == ("さだめ", "custom")
    assert [s.model_dump() for s in updated if s.id != target.id] == before


def test_soba_dict_candidate_precedes_noisy_rescue(tmp_path):
    h = S.create_dir(tmp_path / "song", "song", mode="lrc")
    S.add_media(h, _write_wav(tmp_path / "song.wav", 3.0), "original")
    pv = S.parse_lyrics(h, "[00:00.40]君の傍で\n", mode="lrc")
    S.apply_lyrics(h, pv["preview_id"])
    S.calibration_op(h, "confirm-zero")
    line = h.project.lyrics.sung_lines()[0]
    seg = next(s for s in line.segments if s.surface == "傍")
    seg.reading = "かたわら"
    seg.units = [Unit(reading=m) for m in seg.reading]
    seg.candidates = []
    out = analyze_audio_readings(h, preset="mms-dict", backend=ScriptedBackend([("kiminosobade", 400, 2400)]))
    result = out["audio_meta"]["lines"][line.id]
    suggestion = next(s for s in result["segments"] if s["surface"] == "傍")
    assert (suggestion["new_reading"], suggestion["match_kind"]) == ("そば", "mms_dict")


@pytest.mark.parametrize("heard,confidence", [
    ("おっそそばばあっでで", "rejected"),
    ("そそばば", "rejected"),
    ("そばそばそば", "rejected"),
    ("せかい", "medium"),
    ("ささやき", "medium"),
])
def test_ctc_rescue_does_not_auto_apply_open_decodes(tmp_path, monkeypatch, heard, confidence):
    from kara_align.reading import audio_reading as ar

    h = S.create_dir(tmp_path / "song", "song", mode="lrc")
    S.add_media(h, _write_wav(tmp_path / "song.wav", 3.0), "original")
    pv = S.parse_lyrics(h, "[00:00.40]場所へ\n", mode="lrc")
    S.apply_lyrics(h, pv["preview_id"])
    S.calibration_op(h, "confirm-zero")
    line = h.project.lyrics.sung_lines()[0]
    original = line.segments[0].reading

    # Even a very large improvement on the decoder's own emissions is
    # insufficient evidence. Dictionary alternatives score like the baseline.
    def score(*args):
        value = -0.54 if len(args) == 7 and args[6][0][0] == heard else -4.603
        return {0: value}, value

    monkeypatch.setattr(ar, "_score_line_details", score)
    monkeypatch.setattr(ar, "decode_mora_ctc", lambda *_: heard + "へ")
    out = analyze_audio_readings(h, preset="mms-dict", backend=ScriptedBackend([("basyo", 400, 2400)]))
    meta = out["audio_meta"]["lines"][line.id]
    assert meta["segments"][0]["confidence"] == confidence
    assert meta["confidence"] == ("unchanged" if confidence == "rejected" else "medium")
    S.apply_audio_readings(h, out["report_id"], [line.id])
    assert h.project.lyrics.sung_lines()[0].segments[0].reading == (original if confidence == "rejected" else heard)


def test_audio_reading_two_stage_synergy_protects_dict_word(tmp_path):
    """Stage 1 mms_dict locks common polyphone against noisy ASR while Stage 2 catches unknown ateji."""
    h = S.create_dir(tmp_path / "proj_2stage", "song", mode="lrc")
    wav = _write_wav(tmp_path / "song.wav", duration_s=5.0)
    S.add_media(h, wav, "original", filename="song.wav")
    pv = S.parse_lyrics(h, "[00:00.40]この運命を\n[00:02.50]未知の場所\n", mode="lrc")
    S.apply_lyrics(h, pv["preview_id"])
    S.calibration_op(h, "confirm-zero")

    backend = ScriptedBackend([
        ("konosadameo", 400, 2000),
        ("michinosekai", 2500, 4200),
    ])

    call_idx = {"n": 0}

    def noisy_asr(_slice: np.ndarray) -> str:
        call_idx["n"] += 1
        # ASR mishears Line 1 completely as うんめい / gibberish, while hearing Line 2 out-of-dict ateji せかい
        return "このうめえを" if call_idx["n"] == 1 else "みちのせかい"

    out = analyze_audio_readings(
        h,
        preset="kana-whisper",
        use_ctc_verify=True,
        transcribe_fn=noisy_asr,
        backend=backend,
    )
    lines = h.project.lyrics.sung_lines()
    m1 = out["audio_meta"]["lines"][lines[0].id]
    m2 = out["audio_meta"]["lines"][lines[1].id]
    assert m1["segments"][0]["match_kind"] == "mms_dict"
    assert m1["segments"][0]["new_reading"] == "さだめ"
    assert m1["segments"][0]["confidence"] == "high"

    assert m2["segments"][0]["surface"] == "場所"
    assert m2["segments"][0]["match_kind"] == "open_asr"
    assert m2["segments"][0]["new_reading"] == "せかい"
    assert m2["segments"][0]["confidence"] == "high"


def test_apply_audio_readings_with_inline_override(tmp_path):
    h = S.create_dir(tmp_path / "proj", "song", mode="lrc")
    wav = _write_wav(tmp_path / "song.wav", duration_s=3.0)
    S.add_media(h, wav, "original", filename="song.wav")
    pv = S.parse_lyrics(h, "[00:00.50]この運命を\n", mode="lrc")
    S.apply_lyrics(h, pv["preview_id"])
    S.calibration_op(h, "confirm-zero")

    backend = ScriptedBackend([("konosadameo", 500, 1900)])
    out = analyze_audio_readings(
        h,
        preset="kana-whisper",
        use_ctc_verify=True,
        transcribe_fn=lambda _a: "このさだめを",
        backend=backend,
    )
    l1 = h.project.lyrics.sung_lines()[0]
    seg_idx = next(i for i, s in enumerate(l1.segments) if s.surface == "運命")
    summary = S.apply_audio_readings(
        h,
        out["report_id"],
        [l1.id],
        segment_overrides={l1.id: {str(seg_idx): "うんめい"}},
    )
    assert l1.id in summary["applied"]
    seg_after = h.project.lyrics.lines[0].segments[seg_idx]
    assert seg_after.reading == "うんめい"
    assert seg_after.reading_source == "manual"
    assert seg_after.confirmed is True


@pytest.mark.parametrize("change", ["text", "resegment", "manual", "confirmed", "deleted"])
def test_audio_preview_rejects_changed_line_and_inline_override(tmp_path, change):
    h = S.create_dir(tmp_path / "proj", "song", mode="lrc")
    S.add_media(h, _write_wav(tmp_path / "song.wav", 3.0), "original", filename="song.wav")
    pv = S.parse_lyrics(h, "[00:00.50]この運命を\n", mode="lrc")
    S.apply_lyrics(h, pv["preview_id"])
    S.calibration_op(h, "confirm-zero")
    out = analyze_audio_readings(h, preset="kana-whisper", transcribe_fn=lambda _a: "このさだめを",
                                 backend=ScriptedBackend([("konosadameo", 500, 1900)]))
    ln = h.project.lyrics.sung_lines()[0]
    lid = ln.id
    idx = next(i for i, s in enumerate(ln.segments) if s.surface == "運命")
    if change == "text":
        ln.text = "この明日を"
    elif change == "resegment":
        ln.segments[idx].id = "new-segment"
    elif change == "manual":
        S.set_segment_reading(h, lid, ln.segments[idx].id, "うんめい")
    elif change == "confirmed":
        ln.segments[idx].confirmed = True
    else:
        S.delete_line(h, lid)
    summary = S.apply_audio_readings(h, out["report_id"], [lid], {lid: {str(idx): "きょう"}})
    assert summary["conflicts"] == [lid]
    assert lid not in summary["applied"]
    if change != "deleted":
        assert h.project.lyrics.lines[0].segments[idx].reading != "きょう"


def test_audio_preview_rejects_switched_track(tmp_path):
    h = S.create_dir(tmp_path / "proj", "song", mode="lrc")
    S.add_media(h, _write_wav(tmp_path / "song.wav", 3.0), "original", filename="song.wav")
    pv = S.parse_lyrics(h, "[00:00.50]この運命を\n", mode="lrc")
    S.apply_lyrics(h, pv["preview_id"])
    S.calibration_op(h, "confirm-zero")
    out = analyze_audio_readings(h, preset="kana-whisper", transcribe_fn=lambda _a: "このさだめを",
                                 backend=ScriptedBackend([("konosadameo", 500, 1900)]))
    S.add_media(h, _write_wav(tmp_path / "replacement.wav", 3.0), "original", filename="replacement.wav")
    with pytest.raises(S.ServiceError, match="音轨已切换"):
        S.apply_audio_readings(h, out["report_id"])


@pytest.mark.parametrize("align_backend", ["mms-ja", "mms-mixed", "mms-fa"])
def test_audio_recognition_uses_start_snapshot_and_japanese_backend(tmp_path, monkeypatch, align_backend):
    from kara_align.align import backends

    h = S.create_dir(tmp_path / "proj", "song", mode="lrc")
    S.add_media(h, _write_wav(tmp_path / "song.wav", 3.0), "original", filename="song.wav")
    pv = S.parse_lyrics(h, "[00:00.50]この運命を\n", mode="lrc")
    S.apply_lyrics(h, pv["preview_id"])
    S.calibration_op(h, "confirm-zero")
    h.project.config.backend = align_backend
    h.project.config.model_id = "custom-alignment-model"
    line = h.project.lyrics.sung_lines()[0]
    original_text = line.text
    seen = []

    def fake_backend(config):
        seen.append((config.backend, config.model_id))
        return ScriptedBackend([("konosadameo", 500, 1900)])

    def transcribe(_audio):
        line.text = "この明日を"  # edit while recognition is running
        return "このさだめを"

    monkeypatch.setattr(backends, "get_backend", fake_backend)
    out = analyze_audio_readings(h, preset="kana-whisper", transcribe_fn=transcribe)
    assert seen == [("mms-ja", None)]
    assert out["report"]["lines"][0]["status"] == "ok"
    assert out["report"]["lines"][0]["segments"][0]["surface"] in original_text
    summary = S.apply_audio_readings(h, out["report_id"], [line.id])
    assert summary["conflicts"] == [line.id]


def test_normalize_asr_and_presets():
    from kara_align.settings import SimpleSettings

    assert list(asr.ASR_PRESET_NAMES) == ["mms-dict", "kana-whisper", "qwen2.5-omni", "qwen3-asr"]
    assert asr.DEFAULT_ASR_PRESET == "mms-dict"
    assert asr.normalize_preset_name("mms-ctc") == "mms-dict"
    assert asr.normalize_preset_name("kana-anime-whisper") == "mms-dict"
    assert asr.normalize_preset_name("kotoba-whisper") == "mms-dict"
    assert SimpleSettings(asr_preset="kotoba-whisper").asr_preset == "mms-dict"
    assert asr.is_known_preset("mms-dict")
    assert asr.is_known_preset("kana-whisper")
    assert asr.is_known_preset("qwen2.5-omni")
    assert asr.is_known_preset("qwen3-asr")
    assert asr.normalize_asr_to_hiragana("キョーワ[music] イイテンキ！", "kana") == "きょーわいいてんき"
    assert asr.normalize_asr_to_hiragana("そおおおらーーー", "kana") == "そおおらー"


def test_download_failure_message_explains_unreachable_hub():
    detail = (
        "LocalEntryNotFoundError: An error happened while trying to locate the files on the Hub "
        "and we cannot find the appropriate snapshot folder for the specified revision on the local disk."
    )
    msg = asr._download_failure_message("sbintuitions/kana-whisper", detail)
    assert "下载 sbintuitions/kana-whisper 失败：无法连接 Hugging Face" in msg
    assert "HTTPS_PROXY" in msg and "HF_ENDPOINT" in msg and "LocalEntryNotFoundError" in msg
    assert asr._download_failure_message("org/m", "RuntimeError: disk full") == "下载 org/m 失败：RuntimeError: disk full"


def test_asr_download_checks_symlink_support_before_parallel_snapshot(tmp_path, monkeypatch):
    from huggingface_hub import file_download
    from kara_align.reading import asr_download

    cache = tmp_path / "asr"
    repo_cache = cache / "models--Qwen--Qwen3-ASR-1.7B"
    events: list[str] = []

    def fake_are_symlinks(d):
        events.append(f"prewarm:{d}")
        return False

    def fake_snapshot_download(repo_id, revision=None, cache_dir=None, local_files_only=False, **_kw):
        events.append(f"snapshot:{repo_id}")
        snap = Path(cache_dir) / ("models--" + repo_id.replace("/", "--")) / "snapshots" / "rev1"
        snap.mkdir(parents=True, exist_ok=True)
        (snap / "config.json").write_text("{}")
        return str(snap)

    monkeypatch.setattr(file_download, "are_symlinks_supported", fake_are_symlinks)
    monkeypatch.setattr("huggingface_hub.snapshot_download", fake_snapshot_download)
    monkeypatch.setattr(asr_download, "resolve_endpoints", lambda *a, **kw: ([("hf-mirror", "https://hf-mirror.com")], []))
    monkeypatch.setattr(asr_download, "probe_endpoint", lambda *a, **kw: (True, 0.01, "ok"))

    out = asr_download.download_model("Qwen/Qwen3-ASR-1.7B", cache)
    assert out.is_dir()
    assert events[0] == f"prewarm:{repo_cache}"
    assert events[1] == "snapshot:Qwen/Qwen3-ASR-1.7B"

    # Key equivalence check: repo_cache.resolve() == commonpath([blob, snap])
    blob_path = repo_cache / "blobs" / "deadbeef"
    snap_file = repo_cache / "snapshots" / "rev1" / "config.json"
    assert str(repo_cache.resolve()) == str(Path(os.path.commonpath([str(blob_path.resolve()), str(snap_file.resolve())])))

    # Concurrent threads race check: prewarm prevents WinError 1314 race across 8 threads
    race_cache = tmp_path / "race_asr"
    race_repo = race_cache / "models--Qwen--Qwen3-ASR-1.7B"
    race_repo.mkdir(parents=True)
    race_key = str(race_repo.resolve())
    file_download._are_symlinks_supported_in_dir.pop(race_key, None)

    call_n = {"n": 0}
    orig_symlink = os.symlink

    def slow_win1314_symlink(src, dst, *a, **kw):
        call_n["n"] += 1
        if call_n["n"] == 1:
            threading.Event().wait(0.05)
        err = OSError("privilege not held")
        err.winerror = 1314
        raise err

    monkeypatch.setattr(os, "symlink", slow_win1314_symlink)
    try:
        asr_download._prewarm_symlink_support(race_repo)
        (race_repo / "blobs").mkdir(exist_ok=True)
        (race_repo / "snapshots" / "r1").mkdir(parents=True, exist_ok=True)
        errs = []

        def worker(idx: int):
            b = race_repo / "blobs" / f"b{idx}"
            b.write_bytes(b"x")
            d = race_repo / "snapshots" / "r1" / f"f{idx}.txt"
            try:
                file_download._create_symlink(str(b), str(d), new_blob=False)
            except BaseException as exc:
                errs.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(5)
        assert errs == []
    finally:
        monkeypatch.setattr(os, "symlink", orig_symlink)
        file_download._are_symlinks_supported_in_dir.pop(race_key, None)

    # Prewarm exception must not block download, and single WinError 1314 triggers one retry
    monkeypatch.setattr(file_download, "are_symlinks_supported", lambda _d: (_ for _ in ()).throw(PermissionError("denied")))
    attempts = {"n": 0}

    def retry_once_snapshot(repo_id, revision=None, cache_dir=None, local_files_only=False, **_kw):
        attempts["n"] += 1
        if attempts["n"] == 1:
            e = OSError("symlink privilege missing")
            e.winerror = 1314
            raise e
        snap = Path(cache_dir) / ("models--" + repo_id.replace("/", "--")) / "snapshots" / "rev2"
        snap.mkdir(parents=True, exist_ok=True)
        return str(snap)

    monkeypatch.setattr("huggingface_hub.snapshot_download", retry_once_snapshot)
    assert asr_download.download_model("Qwen/Qwen3-ASR-1.7B", tmp_path / "retry_asr").is_dir()
    assert attempts["n"] == 2

    # rmdir cleanup: new empty repo_cache removed; non-empty kept; pre-existing empty kept
    def fail_empty(repo_id, revision=None, cache_dir=None, local_files_only=False, **_kw):
        (Path(cache_dir) / ("models--" + repo_id.replace("/", "--"))).mkdir(parents=True, exist_ok=True)
        raise RuntimeError("offline")

    monkeypatch.setattr("huggingface_hub.snapshot_download", fail_empty)
    c1 = tmp_path / "clean1"
    with pytest.raises(RuntimeError):
        asr_download.download_model("Qwen/Qwen3-ASR-1.7B", c1)
    assert not (c1 / "models--Qwen--Qwen3-ASR-1.7B").exists()

    def fail_partial(repo_id, revision=None, cache_dir=None, local_files_only=False, **_kw):
        p = Path(cache_dir) / ("models--" + repo_id.replace("/", "--")) / "blobs"
        p.mkdir(parents=True, exist_ok=True)
        (p / "part.incomplete").write_bytes(b"123")
        raise RuntimeError("interrupted")

    monkeypatch.setattr("huggingface_hub.snapshot_download", fail_partial)
    c2 = tmp_path / "clean2"
    with pytest.raises(RuntimeError):
        asr_download.download_model("Qwen/Qwen3-ASR-1.7B", c2)
    assert (c2 / "models--Qwen--Qwen3-ASR-1.7B" / "blobs" / "part.incomplete").is_file()

    c3 = tmp_path / "clean3"
    pre = c3 / "models--Qwen--Qwen3-ASR-1.7B"
    pre.mkdir(parents=True)
    monkeypatch.setattr("huggingface_hub.snapshot_download", fail_empty)
    with pytest.raises(RuntimeError):
        asr_download.download_model("Qwen/Qwen3-ASR-1.7B", c3)
    assert pre.is_dir()

    # Cancel before download_preset starts raises Cancelled without spawning subprocess
    tok = CancelToken()
    tok.cancel()
    with pytest.raises(Cancelled):
        asr.download_preset("qwen3-asr", cancel=tok)


def test_asr_loads_from_validated_snapshot_directly(tmp_path, monkeypatch):
    # Empty models/asr/models--X alongside a complete HF hub snapshot still finds & loads HF snapshot
    hf_hub = tmp_path / "hf_hub"
    monkeypatch.setenv("HF_HUB_CACHE", str(hf_hub))
    models_root = tmp_path / "app_models"
    monkeypatch.setenv("KARA_ALIGN_MODELS", str(models_root))

    repo = "models--sbintuitions--kana-whisper"
    (models_root / "asr" / repo / "snapshots").mkdir(parents=True)
    hf_snap = hf_hub / repo / "snapshots" / "rev_ok"
    hf_snap.mkdir(parents=True)
    (hf_snap / "config.json").write_text("{}")
    (hf_snap / "vocab.json").write_text("{}")
    (hf_snap / "preprocessor_config.json").write_text("{}")
    (hf_snap / "model.safetensors").write_bytes(b"w")

    # Missing refs/main still resolves and passes str(snap) directly
    assert asr.find_local_snapshot("sbintuitions/kana-whisper") == hf_snap

    # Incomplete snapshot without tokenizer or preprocessor_config reports not downloaded
    incomplete = tmp_path / "incomplete_snap"
    incomplete.mkdir()
    (incomplete / "config.json").write_text("{}")
    (incomplete / "model.safetensors").write_bytes(b"w")
    assert asr.find_local_snapshot(str(incomplete)) is None

    # All 3 builders pass str(snap) and local_files_only=True (no cache_dir)
    calls: list[tuple[str, str, dict]] = []

    class _FakeModel:
        generation_config = types.SimpleNamespace(forced_decoder_ids=[1])

        def eval(self):
            return self

        def to(self, **_kw):
            return self

    def _rec(tag):
        def _fn(src, **kw):
            calls.append((tag, src, kw))
            return _FakeModel() if "model" in tag else object()

        return _fn

    fake_torch = types.SimpleNamespace(float32="f32", float16="f16", bfloat16="bf16")
    fake_tf = types.SimpleNamespace(
        WhisperForConditionalGeneration=types.SimpleNamespace(from_pretrained=_rec("w_model")),
        AutoModelForSpeechSeq2Seq=types.SimpleNamespace(from_pretrained=_rec("w_seq")),
        AutoProcessor=types.SimpleNamespace(from_pretrained=_rec("proc")),
        Qwen2_5OmniThinkerForConditionalGeneration=types.SimpleNamespace(from_pretrained=_rec("q25_model")),
        Qwen2_5OmniProcessor=types.SimpleNamespace(from_pretrained=_rec("q25_proc")),
        AutoModel=types.SimpleNamespace(from_pretrained=_rec("q3_model")),
    )
    monkeypatch.setattr(asr, "_import_ml", lambda: (fake_torch, fake_tf))
    monkeypatch.setattr(asr, "resolve_device", lambda _d: "cpu")
    monkeypatch.setattr(asr, "asr_cache_dir", lambda _m: None)

    for idx, (preset_id, loader) in enumerate([
        ("sbintuitions/kana-whisper", asr.load_whisper_asr),
        ("Qwen/Qwen2.5-Omni-3B", asr.load_qwen2_5_omni),
        ("Qwen/Qwen3-ASR-1.7B", asr.load_qwen3_asr),
    ]):
        snap_dir = tmp_path / f"direct_{idx}"
        snap_dir.mkdir()
        (snap_dir / "config.json").write_text("{}")
        (snap_dir / "tokenizer.json").write_text("{}")
        (snap_dir / "preprocessor_config.json").write_text("{}")
        (snap_dir / "model.safetensors").write_bytes(b"w")
        monkeypatch.setattr(asr, "find_local_snapshot", lambda _m, p=snap_dir: p)
        asr._ASR_CACHE.clear()
        loader(preset_id, "cpu")
        assert all(src == str(snap_dir) and kw.get("local_files_only") is True and "cache_dir" not in kw for _t, src, kw in calls)
        calls.clear()
    asr._ASR_CACHE.clear()


def test_asr_stopping_criteria_follows_cancel_token(monkeypatch):
    import torch

    class _Base:
        pass

    fake_transformers = types.SimpleNamespace(StoppingCriteria=_Base)
    tok = CancelToken()
    criteria = asr._cancel_stopping_criteria(fake_transformers, tok)
    assert len(criteria) == 1 and isinstance(criteria[0], _Base)
    assert criteria[0](None, None) is False
    tok.cancel()
    assert criteria[0](None, None) is True
    assert asr._cancel_stopping_criteria(fake_transformers, None) == []

    # With real StoppingCriteriaList and torch tensor, returns BoolTensor on input_ids device/shape
    from transformers import StoppingCriteria, StoppingCriteriaList

    tok2 = CancelToken()
    real_tf = types.SimpleNamespace(StoppingCriteria=StoppingCriteria, StoppingCriteriaList=StoppingCriteriaList)
    scl = asr._cancel_stopping_criteria(real_tf, tok2, torch)
    assert isinstance(scl, StoppingCriteriaList)
    inp = torch.zeros((2, 3), dtype=torch.long)
    assert torch.equal(scl(inp, None), torch.tensor([False, False]))
    tok2.cancel()
    assert torch.equal(scl(inp, None), torch.tensor([True, True]))

    # _run_with_cpu_fallback must propagate Cancelled without reloading on CPU
    reload_calls = []
    preset = asr.get_preset("kana-whisper")
    with pytest.raises(Cancelled):
        asr._run_with_cpu_fallback(
            preset,
            {"device": "mps"},
            "mps",
            lambda *a: reload_calls.append(a) or {},
            lambda _cur: (_ for _ in ()).throw(Cancelled()),
            cancel=tok2,
        )
    assert reload_calls == []


def test_whisper_beam_search_stops_early_on_cancel(tmp_path, monkeypatch):
    import torch
    from transformers import WhisperConfig, WhisperFeatureExtractor, WhisperForConditionalGeneration, WhisperTokenizer

    cfg = WhisperConfig(
        vocab_size=51866,
        d_model=16,
        encoder_layers=1,
        decoder_layers=1,
        encoder_attention_heads=2,
        decoder_attention_heads=2,
        encoder_ffn_dim=32,
        decoder_ffn_dim=32,
        num_mel_bins=80,
    )
    model = WhisperForConditionalGeneration(cfg).eval()
    model.generation_config.forced_decoder_ids = None
    fe = WhisperFeatureExtractor(feature_size=80)
    tok = CancelToken()

    orig_generate = model.generate

    def cancel_after_start(*a, **kw):
        tok.cancel()
        return orig_generate(*a, **kw)

    monkeypatch.setattr(model, "generate", cancel_after_start)
    proc = types.SimpleNamespace(
        feature_extractor=fe,
        batch_decode=lambda *_a, **_kw: ["partial"],
    )
    monkeypatch.setattr(
        asr,
        "load_whisper_asr",
        lambda *_a, **_kw: {"model": model, "processor": proc, "device": "cpu", "dtype": torch.float32},
    )
    with pytest.raises(Cancelled):
        asr.transcribe_slice(np.ones(16000, dtype=np.float32), preset="kana-whisper", device="cpu", cancel=tok)


def test_audio_reading_cancel_checkpoints_and_lrc_trial(tmp_path, monkeypatch):
    h = S.create_dir(tmp_path / "proj_cancel", "song", mode="lrc")
    wav = _write_wav(tmp_path / "cancel.wav", duration_s=2.8)
    S.add_media(h, wav, "original", filename="cancel.wav")
    pv = S.parse_lyrics(h, "[00:00.40]この運命を\n", mode="lrc")
    S.apply_lyrics(h, pv["preview_id"])
    S.calibration_op(h, "confirm-zero")

    backend = ScriptedBackend([("konosadameo", 400, 2000)])
    tok = CancelToken()

    def cancel_during_transcription(_slice: np.ndarray) -> str:
        tok.cancel()
        return "このさだめを"

    with pytest.raises(Cancelled):
        analyze_audio_readings(
            h,
            preset="kana-whisper",
            use_ctc_verify=True,
            transcribe_fn=cancel_during_transcription,
            cancel=tok,
            backend=backend,
        )

    # Pre-cancelled token aborts immediately before audio loading
    tok_early = CancelToken()
    tok_early.cancel()
    with pytest.raises(Cancelled):
        analyze_audio_readings(h, preset="mms-dict", cancel=tok_early, backend=backend)

    # Cancelled during LRC trial alignment must NOT trigger plain fallback alignment
    from kara_align.align import runner

    trial_calls = []

    def cancel_on_trial(*a, **kw):
        trial_calls.append(1)
        raise Cancelled()

    monkeypatch.setattr(runner, "run_alignment", cancel_on_trial)
    with pytest.raises(Cancelled):
        analyze_audio_readings(h, preset="mms-dict", cancel=CancelToken(), backend=backend)
    assert len(trial_calls) == 1


def test_llm_localhost_allows_empty_key(monkeypatch):
    from kara_align.reading import llm

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return json.dumps({"choices": [{"message": {"content": "OK"}}], "model": "qwen"}).encode("utf-8")

    monkeypatch.setattr(llm.urllib.request, "urlopen", lambda req, timeout=60: _Resp())
    cfg = AiSettings(enabled=True, provider="openai", base_url="http://127.0.0.1:11434/v1", model="qwen2.5", api_key="")
    rep = llm.ask(cfg, "hi")
    assert rep.text == "OK"

    remote_cfg = AiSettings(enabled=True, provider="openai", base_url="https://api.openai.com/v1", model="gpt-4.1-mini", api_key="", api_key_env="NONEXISTENT_TEST_KEY")
    with pytest.raises(llm.LlmError, match="API Key"):
        llm.ask(remote_cfg, "hi")


def test_pipeline_stages_and_rerun_after_readings(tmp_path):
    # Default 7 stages preserved when audio_readings=False
    s7 = P.task_stages("manual", audio_readings=False)
    assert [s.key for s in s7] == ["import", "lyrics", "calibrate", "readings", "separate", "align", "export"]

    # 8 stages when audio_readings=True (placed right before align)
    s8 = P.task_stages("manual", audio_readings=True)
    assert [s.key for s in s8] == ["import", "lyrics", "calibrate", "readings", "separate", "audio_readings", "align", "export"]

    s8_auto = P.task_stages("auto", audio_readings=True)
    assert [s.key for s in s8_auto] == ["import", "lyrics", "readings", "separate", "calibrate", "audio_readings", "align", "export"]

    # Separate-only mode never inserts audio_readings and rejects rerun_after_readings
    s_sep = P.task_stages("manual", "separate", audio_readings=True)
    assert [s.key for s in s_sep] == ["import", "separate", "export"]

    ws = S.Workspace(tmp_path / "ws")
    tq = P.TaskQueue(ws)
    try:
        h = ws.create("test", mode="plain")
        t = P.PipelineTask(
            name="test",
            mode="plain",
            media_filename="a.wav",
            lyrics_input="君",
            status="succeeded",
            project_id=h.project.id,
            stages=[P.Stage(key=k, label=k, status="done", progress=1.0) for k in ("import", "lyrics", "readings", "separate", "calibrate", "audio_readings", "align", "export")],
        )
        tq.tasks.append(t)
        tq._save()

        updated = tq.rerun_after_readings(t.id, updated_lines=3)
        st = {s.key: s.status for s in updated.stages}
        assert st["separate"] == "done"
        assert st["audio_readings"] == "done"
        assert st["align"] == "pending"
        assert st["export"] == "pending"
        assert updated.status in ("queued", "running")

        t_sep = P.PipelineTask(
            name="sep",
            mode="separate",
            media_filename="a.mp4",
            status="succeeded",
            project_id=h.project.id,
            stages=[P.Stage(key=k, label=k, status="done", progress=1.0) for k in ("import", "separate", "export")],
        )
        tq.tasks.append(t_sep)
        with pytest.raises(S.ServiceError, match="只分离人声"):
            tq.rerun_after_readings(t_sep.id, updated_lines=1)
    finally:
        tq.shutdown()


def test_server_asr_routes_and_task_reexport(tmp_path, monkeypatch):
    monkeypatch.setattr(P.TaskQueue, "_worker", lambda self: None)
    monkeypatch.setattr(P.TaskQueue, "_prepare", lambda self, t: None)
    app = create_app(root=tmp_path / "ws")
    with TestClient(app) as client:
        r_info = client.get("/api/info")
        assert r_info.status_code == 200
        assert any(p["name"] == "kana-whisper" for p in r_info.json()["asr_presets"])

        r_presets = client.get("/api/asr/presets")
        assert r_presets.status_code == 200
        mms = next(p for p in r_presets.json() if p["name"] == "mms-dict")
        assert mms["downloaded"] is True

        # Create a task with audio_readings=true
        wav = _write_wav(tmp_path / "t.wav", duration_s=2.0)
        with open(wav, "rb") as f:
            r_task = client.post(
                "/api/tasks",
                files={"file": ("t.wav", f, "audio/wav")},
                data={"lyrics": "君と歩いた", "mode": "plain", "audio_readings": "true"},
            )
        assert r_task.status_code == 200
        tjson = r_task.json()
        assert tjson["processing"]["audio_readings"] is True
        assert any(s["key"] == "audio_readings" for s in tjson["stages"])


def test_whisper_warning_filter_and_attention_mask(caplog):
    import logging
    from transformers import WhisperConfig, WhisperFeatureExtractor, WhisperForConditionalGeneration

    flt = asr._WhisperGenWarningFilter()
    rec_benign_1 = logging.LogRecord(
        "transformers.generation.utils",
        logging.WARNING,
        "",
        0,
        "`generation_config` default values have been modified to match model-specific defaults: {}",
        (),
        None,
    )
    rec_benign_2 = logging.LogRecord(
        "transformers.generation.utils",
        logging.WARNING,
        "",
        0,
        "A custom logits processor of type <class 'SuppressTokensAtBeginLogitsProcessor'> has been passed to `.generate()`",
        (),
        None,
    )
    rec_real_warn = logging.LogRecord("transformers.generation.utils", logging.WARNING, "", 0, "real warning", (), None)
    rec_real_err = logging.LogRecord(
        "transformers.generation.utils",
        logging.ERROR,
        "",
        0,
        "`generation_config` default values have been modified",
        (),
        None,
    )
    assert flt.filter(rec_benign_1) is False
    assert flt.filter(rec_benign_2) is False
    assert flt.filter(rec_real_warn) is True
    assert flt.filter(rec_real_err) is True

    asr._install_whisper_warning_filter()
    cfg = WhisperConfig(
        vocab_size=51866,
        d_model=16,
        encoder_layers=1,
        decoder_layers=1,
        encoder_attention_heads=2,
        decoder_attention_heads=2,
        encoder_ffn_dim=32,
        decoder_ffn_dim=32,
        num_mel_bins=80,
    )
    model = WhisperForConditionalGeneration(cfg)
    model.generation_config.forced_decoder_ids = None
    fe = WhisperFeatureExtractor(feature_size=80)
    feats = fe(np.zeros(16000, dtype=np.float32), sampling_rate=16000, return_tensors="pt", return_attention_mask=True)

    with caplog.at_level(logging.WARNING, logger="transformers.generation.utils"):
        out = model.generate(
            feats.input_features,
            attention_mask=feats.attention_mask,
            max_new_tokens=4,
            num_beams=2,
            no_repeat_ngram_size=4,
            condition_on_prev_tokens=False,
        )
    assert out.shape[0] == 1
    assert [r for r in caplog.records if r.name == "transformers.generation.utils"] == []


def test_qwen_backends_offline_smoke():
    import torch
    from transformers import Qwen2_5OmniThinkerConfig, Qwen2_5OmniThinkerForConditionalGeneration, WhisperFeatureExtractor
    from kara_align.reading import qwen3_asr_backend

    qwen3_asr_backend.ensure_registered()
    assert asr._parse_qwen3_asr_output("language Japanese<asr_text>この運命を") == "この運命を"
    assert asr._parse_qwen3_asr_output("language None<asr_text>") == ""
    sys_p, user_p = asr._build_qwen2_5_omni_prompt("この運命を")
    assert "Qwen" in sys_p and "この運命を" in user_p

    cfg = qwen3_asr_backend.Qwen3ASRConfig(
        thinker_config={
            "audio_token_id": 10,
            "audio_start_token_id": 11,
            "audio_end_token_id": 12,
            "audio_config": {
                "d_model": 16,
                "encoder_layers": 1,
                "encoder_attention_heads": 2,
                "encoder_ffn_dim": 32,
                "output_dim": 16,
                "num_mel_bins": 128,
                "downsample_hidden_size": 16,
            },
            "text_config": {
                "vocab_size": 256,
                "hidden_size": 16,
                "intermediate_size": 32,
                "num_hidden_layers": 1,
                "num_attention_heads": 2,
                "num_key_value_heads": 2,
                "head_dim": 8,
                "rope_scaling": {"type": "default", "mrope_section": [2, 1, 1]},
            },
        }
    )
    m3 = qwen3_asr_backend.Qwen3ASRForConditionalGeneration(cfg).eval()
    fe = WhisperFeatureExtractor(feature_size=128)
    feats = fe(np.zeros(16000, dtype=np.float32), sampling_rate=16000, return_tensors="pt", padding=True, truncation=False, return_attention_mask=True)
    from kara_align.reading.qwen3_asr_backend.processing_qwen3_asr import _get_feat_extract_output_lengths

    alen = int(_get_feat_extract_output_lengths(feats["attention_mask"].sum(-1)).item())
    ids3 = torch.tensor([[1, 11] + [10] * alen + [12, 2]], dtype=torch.long)
    with torch.inference_mode():
        out3 = m3.generate(
            input_ids=ids3,
            attention_mask=torch.ones_like(ids3),
            input_features=feats["input_features"],
            feature_attention_mask=feats["attention_mask"],
            max_new_tokens=3,
            eos_token_id=[2],
            pad_token_id=0,
        )
    assert out3.sequences.shape[0] == 1

    tcfg = Qwen2_5OmniThinkerConfig(
        audio_token_index=10,
        audio_start_token_id=11,
        audio_end_token_id=12,
        vision_start_token_id=13,
        image_token_index=14,
        video_token_index=15,
        position_id_per_seconds=25,
        seconds_per_chunk=2,
        audio_config={"d_model": 16, "encoder_layers": 1, "encoder_attention_heads": 2, "encoder_ffn_dim": 32, "output_dim": 16, "num_mel_bins": 128},
        vision_config={"depth": 1, "hidden_size": 16, "out_hidden_size": 16, "num_heads": 2},
        text_config={
            "vocab_size": 256,
            "hidden_size": 16,
            "intermediate_size": 32,
            "num_hidden_layers": 1,
            "num_attention_heads": 2,
            "num_key_value_heads": 2,
            "rope_scaling": {"type": "default", "mrope_section": [2, 1, 1]},
        },
    )
    m2 = Qwen2_5OmniThinkerForConditionalGeneration(tcfg).eval()
    feats2 = fe(np.zeros(16000, dtype=np.float32), sampling_rate=16000, return_tensors="pt", padding="max_length", return_attention_mask=True)
    inp_lens = (feats2["attention_mask"].sum(-1) - 1) // 2 + 1
    alen2 = int(((inp_lens - 2) // 2 + 1).item())
    ids2 = torch.tensor([[1, 11] + [10] * alen2 + [12, 2]], dtype=torch.long)
    with torch.inference_mode():
        out2 = m2.generate(
            input_ids=ids2,
            attention_mask=torch.ones_like(ids2),
            input_features=feats2["input_features"],
            feature_attention_mask=feats2["attention_mask"],
            max_new_tokens=3,
            do_sample=False,
            eos_token_id=2,
            pad_token_id=0,
        )
    assert out2.shape[0] == 1


def test_hf_sources_concurrent_race_and_error_formatting():
    import time
    from kara_align.reading import hf_sources

    # 1. Auto mode returns the fast winner immediately without waiting for a hanging slow endpoint
    def slow_official_fast_mirror(ep, _model_id, *, timeout=4.0):
        if "huggingface.co" in ep:
            time.sleep(2.5)
            return True, 2.5, "ok"
        return True, 0.02, "ok"

    t0 = time.monotonic()
    cands, failures = hf_sources.resolve_endpoints("auto", "Qwen/Qwen3-ASR-1.7B", timeout=3.0, probe_fn=slow_official_fast_mirror)
    dt = time.monotonic() - t0
    assert dt < 0.8
    assert cands[0] == ("hf-mirror", hf_sources.HF_MIRROR_ENDPOINT)
    assert ("huggingface", hf_sources.HF_OFFICIAL_ENDPOINT) in cands
    assert failures == []

    # 2. Both fail -> immediate empty candidates + clear Chinese failure reasons
    def all_fail(ep, _model_id, *, timeout=4.0):
        return (False, 0.1, "连接超时") if "huggingface.co" in ep else (False, 0.1, "HTTP 503")

    cands2, failures2 = hf_sources.resolve_endpoints("auto", "Qwen/Qwen3-ASR-1.7B", timeout=1.0, probe_fn=all_fail)
    assert cands2 == [] and len(failures2) == 2
    err_msg = hf_sources.format_download_error("Qwen/Qwen3-ASR-1.7B", failures2)
    assert "Hugging Face 官方：连接超时" in err_msg and "HF-Mirror 国内镜像" in err_msg
    assert "选择本地模型文件夹" in err_msg

    # 3. Custom endpoint validation
    assert hf_sources.validate_custom_endpoint(" https://mirror.example.com/ ") == "https://mirror.example.com"
    with pytest.raises(ValueError):
        hf_sources.validate_custom_endpoint("ftp://bad.example.com")
    with pytest.raises(ValueError):
        hf_sources.validate_custom_endpoint("https://user:pass@bad.example.com")
    with pytest.raises(ValueError):
        hf_sources.resolve_endpoints("custom", "Qwen/Qwen3-ASR-1.7B", custom_endpoint="")


def test_asr_download_source_fallback_mid_download(tmp_path, monkeypatch):
    from huggingface_hub import file_download
    from kara_align.reading import asr_download

    monkeypatch.setattr(file_download, "are_symlinks_supported", lambda _d: False)
    monkeypatch.setattr(
        asr_download,
        "resolve_endpoints",
        lambda *_a, **_kw: ([("huggingface", "https://huggingface.co"), ("hf-mirror", "https://hf-mirror.com")], []),
    )
    monkeypatch.setattr(asr_download, "probe_endpoint", lambda *_a, **_kw: (True, 0.01, "ok"))

    tried_eps: list[str | None] = []

    def fail_first_succeed_second(repo_id, revision=None, cache_dir=None, local_files_only=False, endpoint=None, **_kw):
        tried_eps.append(endpoint)
        if endpoint == "https://huggingface.co":
            raise ConnectionError("reset by peer")
        snap = Path(cache_dir) / ("models--" + repo_id.replace("/", "--")) / "snapshots" / "rev_fb"
        snap.mkdir(parents=True, exist_ok=True)
        return str(snap)

    monkeypatch.setattr("huggingface_hub.snapshot_download", fail_first_succeed_second)
    out = asr_download.download_model("Qwen/Qwen3-ASR-1.7B", tmp_path / "dl", source="auto")
    assert out.is_dir()
    assert tried_eps == ["https://huggingface.co", "https://hf-mirror.com"]


def _write_valid_safetensors(path: Path) -> None:
    import struct

    header = json.dumps({"weight": {"dtype": "F16", "shape": [1], "data_offsets": [0, 2]}}).encode("utf-8")
    payload = b"\x00\x00"
    path.write_bytes(struct.pack("<Q", len(header)) + header + payload)


def _make_whisper_dir(d: Path, *, d_model: int = 1280, enc: int = 32, dec: int = 4, mel: int = 128, name_hint: str = "") -> Path:
    d.mkdir(parents=True, exist_ok=True)
    cfg: dict = {
        "model_type": "whisper",
        "architectures": ["WhisperForConditionalGeneration"],
        "d_model": d_model,
        "encoder_layers": enc,
        "decoder_layers": dec,
        "num_mel_bins": mel,
        "vocab_size": 51866,
    }
    if name_hint:
        cfg["_name_or_path"] = name_hint
    (d / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
    (d / "tokenizer.json").write_text(json.dumps({"model": {"vocab": {"a": 0}}}), encoding="utf-8")
    (d / "preprocessor_config.json").write_text(json.dumps({"feature_size": mel, "sampling_rate": 16000}), encoding="utf-8")
    _write_valid_safetensors(d / "model.safetensors")
    return d


def test_local_model_four_layer_validation_and_import(tmp_path, monkeypatch):
    from kara_align import settings as app_settings

    models_root = tmp_path / "models"
    monkeypatch.setenv("KARA_ALIGN_MODELS", str(models_root))
    monkeypatch.setattr(asr, "_dry_run_load_config_and_processor", lambda _p, _k: None)

    # 1. Exact kana-whisper layout passes with 0 warnings
    kana_src = _make_whisper_dir(tmp_path / "kana_ok")
    res_kana = asr.inspect_local_model(kana_src, "kana-whisper")
    assert res_kana["valid"] is True and res_kana["warnings"] == []

    # 2. Other Whisper model (e.g. openai/whisper-small) is allowed WITH yellow warning
    other_whisper = _make_whisper_dir(
        tmp_path / "whisper_small", d_model=768, enc=12, dec=12, mel=80, name_hint="openai/whisper-small"
    )
    res_other = asr.inspect_local_model(other_whisper, "kana-whisper")
    assert res_other["valid"] is True
    assert len(res_other["warnings"]) == 1 and "非原版" in res_other["warnings"][0]

    # 3. Wrong preset (Whisper imported into qwen3-asr) rejected with clear mismatch message
    res_mismatch = asr.inspect_local_model(kana_src, "qwen3-asr")
    assert res_mismatch["valid"] is False
    assert res_mismatch["detected_preset"] == "kana-whisper"
    assert "不匹配" in res_mismatch["error"]

    # 4. Unsupported formats: GGUF, faster-whisper, separation ckpt, zip archive, wav2vec2, text LLM
    gguf_dir = tmp_path / "gguf"
    gguf_dir.mkdir()
    (gguf_dir / "qwen.gguf").write_bytes(b"GGUF")
    assert "GGUF" in asr.inspect_local_model(gguf_dir, "qwen3-asr")["error"]

    fw_dir = tmp_path / "faster_whisper"
    fw_dir.mkdir()
    (fw_dir / "model.bin").write_bytes(b"123")
    (fw_dir / "vocabulary.json").write_text("{}")
    assert "faster-whisper" in asr.inspect_local_model(fw_dir, "kana-whisper")["error"]

    sep_dir = tmp_path / "sep"
    sep_dir.mkdir()
    (sep_dir / "roformer.ckpt").write_bytes(b"123")
    assert "人声分离" in asr.inspect_local_model(sep_dir, "qwen3-asr")["error"]

    zip_file = tmp_path / "model.zip"
    zip_file.write_bytes(b"PK")
    assert "解压" in asr.inspect_local_model(zip_file, "qwen3-asr")["error"]

    w2v_dir = tmp_path / "w2v"
    w2v_dir.mkdir()
    (w2v_dir / "config.json").write_text(json.dumps({"model_type": "wav2vec2", "architectures": ["Wav2Vec2ForCTC"]}))
    assert "对齐模型" in asr.inspect_local_model(w2v_dir, "qwen3-asr")["error"]

    llm_dir = tmp_path / "text_llm"
    llm_dir.mkdir()
    (llm_dir / "config.json").write_text(json.dumps({"model_type": "qwen3", "architectures": ["Qwen3ForCausalLM"]}))
    assert "不支持的模型架构" in asr.inspect_local_model(llm_dir, "qwen3-asr")["error"]

    # 5. Integrity checks: Git LFS pointer, truncated safetensors, missing shard, .incomplete
    lfs_dir = _make_whisper_dir(tmp_path / "lfs")
    (lfs_dir / "model.safetensors").write_text("version https://git-lfs.github.com/spec/v1\noid sha256:00\nsize 123\n")
    assert "Git LFS" in asr.inspect_local_model(lfs_dir, "kana-whisper")["error"]

    trunc_dir = _make_whisper_dir(tmp_path / "trunc")
    raw_st = (trunc_dir / "model.safetensors").read_bytes()
    (trunc_dir / "model.safetensors").write_bytes(raw_st[:-1])
    assert "不完整" in asr.inspect_local_model(trunc_dir, "kana-whisper")["error"]

    inc_dir = _make_whisper_dir(tmp_path / "inc")
    (inc_dir / "blob.incomplete").write_bytes(b"part")
    assert "临时文件" in asr.inspect_local_model(inc_dir, "kana-whisper")["error"]

    shard_dir = _make_whisper_dir(tmp_path / "sharded")
    (shard_dir / "model.safetensors").unlink()
    (shard_dir / "model.safetensors.index.json").write_text(
        json.dumps({"weight_map": {"a": "s1.safetensors", "b": "s2.safetensors"}})
    )
    _write_valid_safetensors(shard_dir / "s1.safetensors")
    assert "缺少 1 个文件" in asr.inspect_local_model(shard_dir, "kana-whisper")["error"]

    # 6. Copy import (default) places files into models/asr/<preset>/ & discovers automatically; cancel cleans .part
    wrapped = tmp_path / "usb_drive" / "extracted_wrapper"
    _make_whisper_dir(wrapped)
    tok_cancel = CancelToken()
    tok_cancel.cancel()
    with pytest.raises(Cancelled):
        asr.import_local_model("kana-whisper", tmp_path / "usb_drive", mode="copy", cancel=tok_cancel)
    assert not list((models_root / "asr").glob(".kana-whisper.part-*"))

    prog_events = []
    imp = asr.import_local_model("kana-whisper", tmp_path / "usb_drive", mode="copy", progress=lambda f, m="": prog_events.append((f, m)))
    assert imp["mode"] == "copy"
    assert Path(imp["local_path"]) == (models_root / "asr" / "kana-whisper").resolve()
    assert asr.is_preset_downloaded("kana-whisper") is True
    assert any(f == 1.0 for f, _ in prog_events)

    # 7. Link mode persists in settings and unlink removes it
    q3_dir = tmp_path / "external_q3"
    q3_dir.mkdir()
    (q3_dir / "config.json").write_text(json.dumps({
        "model_type": "qwen3_asr",
        "architectures": ["Qwen3ASRForConditionalGeneration"],
        "thinker_config": {"audio_config": {}, "text_config": {}},
    }))
    (q3_dir / "tokenizer.json").write_text("{}")
    (q3_dir / "preprocessor_config.json").write_text("{}")
    _write_valid_safetensors(q3_dir / "model.safetensors")
    imp_link = asr.import_local_model("qwen3-asr", q3_dir, mode="link")
    assert imp_link["mode"] == "link"
    assert app_settings.load().simple.asr_local_paths["qwen3-asr"] == str(q3_dir.resolve())
    snap_q3, kind_q3 = asr.find_local_snapshot_with_source("Qwen/Qwen3-ASR-1.7B")
    assert snap_q3 == q3_dir.resolve() and kind_q3 == "linked"

    app_settings.update({"simple": {"asr_local_paths": {"qwen3-asr": ""}}})
    assert "qwen3-asr" not in app_settings.load().simple.asr_local_paths


def test_server_asr_source_and_local_import_routes(tmp_path, monkeypatch):
    monkeypatch.setattr(P.TaskQueue, "_worker", lambda self: None)
    monkeypatch.setattr(P.TaskQueue, "_prepare", lambda self, t: None)
    monkeypatch.setenv("KARA_ALIGN_MODELS", str(tmp_path / "models"))
    monkeypatch.setattr(asr, "_dry_run_load_config_and_processor", lambda _p, _k: None)

    app = create_app(root=tmp_path / "ws")
    ext_whisper = _make_whisper_dir(tmp_path / "ext_whisper", d_model=768, enc=12, dec=12, mel=80)

    dl_calls = []

    def fake_download_preset(name, *, cancel=None, progress=None, source=None, custom_endpoint=None):
        dl_calls.append((name, source, custom_endpoint))
        return {"preset": name, "downloaded": True, "local_path": None}

    monkeypatch.setattr(asr, "download_preset", fake_download_preset)

    with TestClient(app) as client:
        # Custom invalid URL rejected immediately with 400
        bad = client.post("/api/asr/download", json={"preset": "qwen3-asr", "source": "custom", "custom_endpoint": "ftp://x"})
        assert bad.status_code == 400

        ok = client.post("/api/asr/download", json={"preset": "qwen3-asr", "source": "hf-mirror"})
        assert ok.status_code == 200
        # Wait briefly for background job
        jid = ok.json()["id"]
        for _ in range(50):
            st = client.get(f"/api/jobs/{jid}").json()
            if st["status"] == "succeeded":
                break
        assert dl_calls == [("qwen3-asr", "hf-mirror", None)]

        # Inspect returns valid=True + yellow warning
        r_insp = client.post("/api/asr/local/inspect", json={"preset": "kana-whisper", "path": str(ext_whisper)})
        assert r_insp.status_code == 200
        assert r_insp.json()["valid"] is True and len(r_insp.json()["warnings"]) == 1

        # Import link mode then unlink
        r_imp = client.post("/api/asr/local/import", json={"preset": "kana-whisper", "path": str(ext_whisper), "mode": "link"})
        assert r_imp.status_code == 200
        imp_id = r_imp.json()["id"]
        for _ in range(50):
            st = client.get(f"/api/jobs/{imp_id}").json()
            if st["status"] == "succeeded":
                break
        assert st["status"] == "succeeded"

        r_un = client.post("/api/asr/local/unlink", json={"preset": "kana-whisper"})
        assert r_un.status_code == 200
        kana_info = next(p for p in r_un.json() if p["name"] == "kana-whisper")
        assert kana_info["downloaded"] is False

        # Non-local host header/client check: pick route works for testclient when mocked
        monkeypatch.setattr("subprocess.run", lambda *a, **kw: types.SimpleNamespace(returncode=0, stdout=str(ext_whisper) + "\n", stderr=""))
        r_pick = client.post("/api/asr/local/pick")
        assert r_pick.status_code == 200 and r_pick.json()["path"] == str(ext_whisper)


def test_opus_review_hf_sources_and_download_security(tmp_path, monkeypatch):
    import errno
    import sys
    import time
    from huggingface_hub import constants as hf_constants
    from huggingface_hub import file_download
    from kara_align.reading import asr_download, hf_sources

    # M1: missing requests does not break _friendly_request_error or resolve_endpoints
    monkeypatch.setitem(sys.modules, "requests", None)
    assert "RuntimeError: boom" in hf_sources._friendly_request_error(RuntimeError("boom"))

    def non_httpx_probe(ep, _mid, *, timeout=4.0):
        raise ValueError(f"bad {ep}")

    cands, fails = hf_sources.resolve_endpoints("auto", "Qwen/Qwen3-ASR-1.7B", timeout=0.5, probe_fn=non_httpx_probe)
    assert cands == [] and len(fails) == 2

    # M2: Single-source mode still returns within deadline even when probe hangs
    def hung_dns(ep, _mid, *, timeout=4.0):
        time.sleep(3.0)
        return True, 3.0, "ok"

    t0 = time.monotonic()
    cands_single, fails_single = hf_sources.resolve_endpoints("hf-mirror", "Qwen/Qwen3-ASR-1.7B", timeout=0.2, probe_fn=hung_dns)
    assert time.monotonic() - t0 < 1.2
    assert cands_single == [] and fails_single[0][1] == "连接超时"

    # Auto mode: fallback "others" excludes failed source and includes pending source
    def one_fail_one_slow(ep, _mid, *, timeout=4.0):
        if "huggingface.co" in ep:
            return False, 0.01, "HTTP 503"
        time.sleep(0.05)
        return True, 0.05, "ok"

    cands_fb, fails_fb = hf_sources.resolve_endpoints("auto", "Qwen/Qwen3-ASR-1.7B", timeout=1.0, probe_fn=one_fail_one_slow)
    assert cands_fb == [("hf-mirror", hf_sources.HF_MIRROR_ENDPOINT)]
    assert len(fails_fb) == 1

    # Captive portal 200 (HTML or mismatched id) rejected by probe_endpoint
    class _FakeResp:
        def __init__(self, code, data=None, bad_json=False):
            self.status_code = code
            self._data = data
            self._bad = bad_json

        def json(self):
            if self._bad:
                raise ValueError("not json")
            return self._data

    monkeypatch.setattr(hf_sources.httpx, "get", lambda *a, **kw: _FakeResp(200, bad_json=True))
    ok_cp, _dt, msg_cp = hf_sources.probe_endpoint("https://hf-mirror.com", "Qwen/Qwen3-ASR-1.7B")
    assert ok_cp is False and "拦截" in msg_cp
    monkeypatch.setattr(hf_sources.httpx, "get", lambda *a, **kw: _FakeResp(200, data={"id": "other/model"}))
    ok_mm, _dt, _msg = hf_sources.probe_endpoint("https://hf-mirror.com", "Qwen/Qwen3-ASR-1.7B")
    assert ok_mm is False
    monkeypatch.setattr(hf_sources.httpx, "get", lambda *a, **kw: _FakeResp(200, data={"id": "Qwen/Qwen3-ASR-1.7B"}))
    assert hf_sources.probe_endpoint("https://hf-mirror.com", "Qwen/Qwen3-ASR-1.7B")[0] is True

    # validate_custom_endpoint edge cases
    for bad in ("ftp://mirror.x", "https://u:p@mirror.x", "https://mirror.x?a=1", "https://mirror.x#frag", "https://bad host.x"):
        with pytest.raises(ValueError):
            hf_sources.validate_custom_endpoint(bad)
    assert hf_sources.validate_custom_endpoint("https://mirror.x///") == "https://mirror.x"

    # C1 + H7 + H6: token=False & HF_HUB_DISABLE_XET=1 on mirror, restored on exit
    monkeypatch.setattr(file_download, "are_symlinks_supported", lambda _d: False)
    seen_calls: list[dict] = []

    def inspect_snap_kw(**kw):
        seen_calls.append({
            "endpoint": kw.get("endpoint"),
            "token": kw.get("token"),
            "env_xet": os.environ.get("HF_HUB_DISABLE_XET"),
            "const_xet": hf_constants.HF_HUB_DISABLE_XET,
        })
        snap = Path(kw["cache_dir"]) / ("models--" + kw["repo_id"].replace("/", "--")) / "snapshots" / "r1"
        snap.mkdir(parents=True, exist_ok=True)
        return str(snap)

    monkeypatch.setattr("huggingface_hub.snapshot_download", inspect_snap_kw)
    monkeypatch.setattr(asr_download, "resolve_endpoints", lambda *_a, **_kw: ([("hf-mirror", hf_sources.HF_MIRROR_ENDPOINT)], []))
    monkeypatch.delenv("HF_HUB_DISABLE_XET", raising=False)
    monkeypatch.setenv("HF_HUB_OFFLINE", "1")
    asr_download.download_model("Qwen/Qwen3-ASR-1.7B", tmp_path / "dl_mirror", source="hf-mirror")
    assert seen_calls[-1] == {
        "endpoint": hf_sources.HF_MIRROR_ENDPOINT,
        "token": False,
        "env_xet": "1",
        "const_xet": True,
    }
    assert os.environ.get("HF_HUB_DISABLE_XET") is None
    assert os.environ.get("HF_HUB_OFFLINE") == "1"

    # Official endpoint passes token=None (default Hub token resolution) and does not force disable XET
    monkeypatch.setattr(asr_download, "resolve_endpoints", lambda *_a, **_kw: ([("huggingface", hf_sources.HF_OFFICIAL_ENDPOINT)], []))
    asr_download.download_model("Qwen/Qwen3-ASR-1.7B", tmp_path / "dl_official", source="huggingface")
    assert seen_calls[-1]["endpoint"] == hf_sources.HF_OFFICIAL_ENDPOINT
    assert seen_calls[-1]["token"] is None

    # M4: ENOSPC & non-retryable 404 do NOT fall back to next candidate
    tried_fb: list[str] = []

    def fail_enospc(**kw):
        tried_fb.append(kw["endpoint"])
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(
        asr_download,
        "resolve_endpoints",
        lambda *_a, **_kw: ([("huggingface", "https://huggingface.co"), ("hf-mirror", "https://hf-mirror.com")], []),
    )
    monkeypatch.setattr("huggingface_hub.snapshot_download", fail_enospc)
    with pytest.raises(RuntimeError, match="磁盘空间不足"):
        asr_download.download_model("Qwen/Qwen3-ASR-1.7B", tmp_path / "dl_enospc")
    assert tried_fb == ["https://huggingface.co"]

    tried_404: list[str] = []

    class RepositoryNotFoundError(Exception):
        pass

    def fail_404(**kw):
        tried_404.append(kw["endpoint"])
        raise RepositoryNotFoundError("404 missing")

    monkeypatch.setattr("huggingface_hub.snapshot_download", fail_404)
    with pytest.raises(RuntimeError, match="404"):
        asr_download.download_model("Qwen/Qwen3-ASR-1.7B", tmp_path / "dl_404")
    assert tried_404 == ["https://huggingface.co"]


def test_opus_review_settings_and_local_model_hardening(tmp_path, monkeypatch):
    import shutil
    import stat
    import struct
    from kara_align import settings as app_settings

    home = tmp_path / "home"
    models_root = tmp_path / "models"
    monkeypatch.setenv("KARA_ALIGN_HOME", str(home))
    monkeypatch.setenv("KARA_ALIGN_MODELS", str(models_root))
    monkeypatch.setattr(asr, "_dry_run_load_config_and_processor", lambda _p, _k: None)

    # H5: invalid keys/URLs already on disk still load cleanly and preserve valid links
    valid_q3 = tmp_path / "valid_q3"
    valid_q3.mkdir()
    home.mkdir(parents=True, exist_ok=True)
    app_settings.settings_path().write_text(
        json.dumps({
            "version": 1,
            "simple": {
                "asr_custom_endpoint": "ftp://bad.mirror",
                "asr_local_paths": {
                    "kana-whisper": str(valid_q3),
                    "removed-preset": "/tmp/foo",
                    "qwen3-asr": r"\\evil-server\share\model",
                },
            },
        }),
        encoding="utf-8",
    )
    loaded = app_settings.load()
    assert loaded.simple.asr_custom_endpoint == ""
    assert loaded.simple.asr_local_paths == {"kana-whisper": str(valid_q3)}

    # Strict validation rejects UNC, //unc, C:foo, relative path on update()
    for bad_path in (r"\\server\share\model", "//server/share/model", r"\\?\UNC\s\m", "C:rel", "relative/dir"):
        with pytest.raises(ValueError):
            app_settings.update({"simple": {"asr_local_paths": {"qwen3-asr": bad_path}}})
        assert asr.inspect_local_model(bad_path, "kana-whisper")["valid"] is False

    # Partial update preserves sibling links; "" unlinks one without wiping others
    other_q3 = tmp_path / "other_q3"
    other_q3.mkdir()
    app_settings.update({"simple": {"asr_local_paths": {"qwen3-asr": str(other_q3)}}})
    s_both = app_settings.load().simple.asr_local_paths
    assert s_both["kana-whisper"] == str(valid_q3) and s_both["qwen3-asr"] == str(other_q3)
    app_settings.update({"simple": {"asr_local_paths": {"kana-whisper": ""}}})
    assert list(app_settings.load().simple.asr_local_paths.keys()) == ["qwen3-asr"]

    # H3: Shard path traversal rejected
    trav_dir = _make_whisper_dir(tmp_path / "trav_shard")
    (trav_dir / "model.safetensors").unlink()
    for bad_shard in ("../secret.safetensors", "/etc/passwd", r"C:\evil.safetensors"):
        (trav_dir / "model.safetensors.index.json").write_text(
            json.dumps({"weight_map": {"w": bad_shard}})
        )
        r_trav = asr.inspect_local_model(trav_dir, "kana-whisper")
        assert r_trav["valid"] is False and "非法文件名" in r_trav["error"]
        assert asr._snapshot_has_weights(trav_dir) is False

    # H2: Symlink escape on shard / weight rejected, external symlink NOT copied during import, symlink loop safe
    outside = tmp_path / "outside_secret.txt"
    outside.write_text("SECRET_SSH_KEY")
    sym_weight = _make_whisper_dir(tmp_path / "sym_weight")
    (sym_weight / "model.safetensors").unlink()
    (sym_weight / "model.safetensors").symlink_to(outside)
    assert "模型目录之外" in asr.inspect_local_model(sym_weight, "kana-whisper")["error"]

    sym_loop = tmp_path / "sym_loop"
    sym_loop.mkdir()
    (sym_loop / "loop").symlink_to(sym_loop)
    assert asr.inspect_local_model(sym_loop, "kana-whisper")["valid"] is False

    # External extra file symlink is skipped (NOT copied) + warned during inspect & copy import
    sym_extra = _make_whisper_dir(tmp_path / "sym_extra")
    (sym_extra / "extra_secret.json").symlink_to(outside)
    insp_sym = asr.inspect_local_model(sym_extra, "kana-whisper")
    assert insp_sym["valid"] is True and any("符号链接" in w for w in insp_sym["warnings"])
    imp_sym = asr.import_local_model("kana-whisper", sym_extra, mode="copy")
    assert not (Path(imp_sym["local_path"]) / "extra_secret.json").exists()

    # Corrupt safetensors headers (0, 2^63, reversed offsets, bad .bin magic)
    st_bad = _make_whisper_dir(tmp_path / "st_hdr")
    (st_bad / "model.safetensors").write_bytes(struct.pack("<Q", 0) + b"abcdefgh")
    assert "文件头长度异常" in asr.inspect_local_model(st_bad, "kana-whisper")["error"]
    (st_bad / "model.safetensors").write_bytes(struct.pack("<Q", 1 << 62) + b"abcdefgh")
    assert "文件头长度异常" in asr.inspect_local_model(st_bad, "kana-whisper")["error"]
    bad_meta = json.dumps({"w": {"dtype": "F16", "shape": [1], "data_offsets": [4, 2]}}).encode()
    (st_bad / "model.safetensors").write_bytes(struct.pack("<Q", len(bad_meta)) + bad_meta + b"\x00\x00\x00\x00")
    assert "张量偏移量异常" in asr.inspect_local_model(st_bad, "kana-whisper")["error"]

    bin_bad = _make_whisper_dir(tmp_path / "bin_bad")
    (bin_bad / "model.safetensors").unlink()
    (bin_bad / "pytorch_model.bin").write_bytes(b"HTML")
    assert "PyTorch 权重" in asr.inspect_local_model(bin_bad, "kana-whisper")["error"]

    # .incomplete inside sibling blobs/ of HF snapshot
    hf_snap = tmp_path / "models--sbintuitions--kana-whisper" / "snapshots" / "rev_inc"
    blobs_d = hf_snap.parent.parent / "blobs"
    blobs_d.mkdir(parents=True)
    _make_whisper_dir(hf_snap)
    (blobs_d / "deadbeef.incomplete").write_bytes(b"123")
    assert "临时文件" in asr.inspect_local_model(hf_snap, "kana-whisper")["error"]
    (blobs_d / "deadbeef.incomplete").unlink()

    # Link mode on HF snapshot stores repo root (parent.parent)
    imp_hf_link = asr.import_local_model("kana-whisper", hf_snap, mode="link")
    assert imp_hf_link["mode"] == "link"
    assert app_settings.load().simple.asr_local_paths["kana-whisper"] == str(hf_snap.parent.parent.resolve())

    # .onnx does not say 人声分离, auto_map + .bin emit warnings, quoted Windows path works
    onnx_d = tmp_path / "onnx_d"
    onnx_d.mkdir()
    (onnx_d / "encoder_model.onnx").write_bytes(b"onnx")
    onnx_err = asr.inspect_local_model(onnx_d, "kana-whisper")["error"]
    assert "ONNX" in onnx_err and "人声分离" not in onnx_err

    bin_ok = _make_whisper_dir(tmp_path / "bin_ok")
    (bin_ok / "model.safetensors").unlink()
    (bin_ok / "pytorch_model.bin").write_bytes(b"PK\x03\x04dummy")
    cfg_bin = json.loads((bin_ok / "config.json").read_text())
    cfg_bin["auto_map"] = {"AutoModel": "evil.py"}
    (bin_ok / "config.json").write_text(json.dumps(cfg_bin))
    res_bin = asr.inspect_local_model(f'"{bin_ok}"', "kana-whisper")
    assert res_bin["valid"] is True
    assert any("auto_map" in w for w in res_bin["warnings"])
    assert any("pickle" in w for w in res_bin["warnings"])

    # M9: missing torch downgrades Layer 4 to warning instead of error
    monkeypatch.setattr(asr, "_dry_run_load_config_and_processor", lambda _p, _k: (_ for _ in ()).throw(RuntimeError(asr.ML_HINT)))
    res_noml = asr.inspect_local_model(bin_ok, "kana-whisper")
    assert res_noml["valid"] is True and any("torch/transformers" in w for w in res_noml["warnings"])
    monkeypatch.setattr(asr, "_dry_run_load_config_and_processor", lambda _p, _k: None)

    # M5 + M6 + M11: PermissionError friendly message, read-only re-copy succeeds, low disk space rejected
    ro_src = _make_whisper_dir(tmp_path / "ro_src")
    (ro_src / "model.safetensors").chmod(stat.S_IRUSR)
    try:
        imp_ro = asr.import_local_model("kana-whisper", ro_src, mode="copy")
        assert Path(imp_ro["local_path"]).is_dir()
        # Verify copy cleared previous link!
        assert "kana-whisper" not in app_settings.load().simple.asr_local_paths
        # Re-copy overwrites previous copy cleanly
        asr.import_local_model("kana-whisper", ro_src, mode="copy")
    finally:
        (ro_src / "model.safetensors").chmod(stat.S_IRWXU)

    with monkeypatch.context() as m:
        m.setattr(shutil, "disk_usage", lambda _p: types.SimpleNamespace(total=100, used=99, free=1))
        with pytest.raises(ValueError, match="磁盘空间不足"):
            asr.import_local_model("kana-whisper", ro_src, mode="copy")

    # Broken link reports source_kind == "linked_missing"
    missing_dir = tmp_path / "gone_link"
    app_settings.update({"simple": {"asr_local_paths": {"qwen3-asr": str(missing_dir)}}})
    snap_m, kind_m = asr.find_local_snapshot_with_source("Qwen/Qwen3-ASR-1.7B")
    assert snap_m is None and kind_m == "linked_missing"

    # PermissionError during inspect_local_model returns friendly message instead of raising
    monkeypatch.setattr(Path, "exists", lambda _self: (_ for _ in ()).throw(PermissionError("denied")))
    perm_res = asr.inspect_local_model(tmp_path / "perm", "kana-whisper")
    assert perm_res["valid"] is False and "无权限" in perm_res["error"]


def test_opus_review_server_security_concurrency_and_picker(tmp_path, monkeypatch):
    import subprocess
    import threading
    import time
    from kara_align import settings as app_settings

    monkeypatch.setattr(P.TaskQueue, "_worker", lambda self: None)
    monkeypatch.setattr(P.TaskQueue, "_prepare", lambda self, t: None)
    monkeypatch.setenv("KARA_ALIGN_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("KARA_ALIGN_MODELS", str(tmp_path / "models"))
    monkeypatch.setattr(asr, "_dry_run_load_config_and_processor", lambda _p, _k: None)

    # Create a stale .part dir to verify lifespan cleanup
    stale_part = tmp_path / "models" / "asr" / ".kana-whisper.part-999-0"
    stale_part.mkdir(parents=True)

    ext_whisper = _make_whisper_dir(tmp_path / "ext_whisper")
    app = create_app(root=tmp_path / "ws", allowed_hosts={"lan.local"})

    with TestClient(app) as client:
        assert not stale_part.exists()

        # H1: non-local Host (e.g. lan.local) is rejected with 403 on all local ASR routes
        for route, body in (
            ("/api/asr/local/pick", {}),
            ("/api/asr/local/open-dir", {}),
            ("/api/asr/local/inspect", {"preset": "kana-whisper", "path": str(ext_whisper)}),
            ("/api/asr/local/import", {"preset": "kana-whisper", "path": str(ext_whisper), "mode": "link"}),
            ("/api/asr/local/unlink", {"preset": "kana-whisper"}),
            ("/api/asr/download", {"preset": "kana-whisper", "source": "hf-mirror"}),
        ):
            res = client.post(route, json=body, headers={"Host": "lan.local"})
            assert res.status_code == 403, (route, res.status_code, res.text)

        # H1 + M15: PUT /api/settings strips asr_local_paths so generic settings PUT cannot inject/overwrite links
        app_settings.update({"simple": {"asr_local_paths": {"kana-whisper": str(ext_whisper)}}})
        r_put = client.put("/api/settings", json={"simple": {"asr_download_source": "hf-mirror", "asr_local_paths": {"qwen3-asr": str(ext_whisper)}}})
        assert r_put.status_code == 200
        assert r_put.json()["simple"]["asr_local_paths"] == {"kana-whisper": str(ext_whisper)}

        # M10: BOM stripped & TimeoutExpired -> 400
        monkeypatch.setattr(
            "subprocess.run",
            lambda *a, **kw: types.SimpleNamespace(returncode=0, stdout="\ufeff" + str(ext_whisper) + "\n", stderr=""),
        )
        r_bom = client.post("/api/asr/local/pick")
        assert r_bom.status_code == 200 and r_bom.json()["path"] == str(ext_whisper)

        def timeout_pick(*a, **kw):
            raise subprocess.TimeoutExpired(cmd="osascript", timeout=120)

        monkeypatch.setattr("subprocess.run", timeout_pick)
        assert client.post("/api/asr/local/pick").status_code == 400

        # M14: source=None forwarded cleanly and download_preset resolves saved setting ("hf-mirror"); custom empty -> 400
        dl_gate = threading.Event()
        dl_calls = []
        orig_download_preset = asr.download_preset

        def blocking_download(name, *, cancel=None, progress=None, source=None, custom_endpoint=None):
            dl_calls.append((name, source, custom_endpoint))
            dl_gate.wait(timeout=3.0)
            return {"preset": name, "downloaded": True, "local_path": None}

        monkeypatch.setattr(asr, "download_preset", blocking_download)
        assert client.post("/api/asr/download", json={"preset": "qwen3-asr", "source": "custom", "custom_endpoint": ""}).status_code == 400

        r_dl1 = client.post("/api/asr/download", json={"preset": "qwen3-asr"})
        assert r_dl1.status_code == 200
        # M12: GET /api/asr/jobs exposes running download with preset metadata
        r_jobs = client.get("/api/asr/jobs")
        assert r_jobs.status_code == 200
        assert any(j["id"] == r_dl1.json()["id"] and j["meta"]["preset"] == "qwen3-asr" for j in r_jobs.json())
        # H4: Concurrent download on same preset -> 409
        r_dl2 = client.post("/api/asr/download", json={"preset": "qwen3-asr"})
        assert r_dl2.status_code == 409
        dl_gate.set()
        for _ in range(50):
            if client.get(f"/api/jobs/{r_dl1.json()['id']}").json()["status"] == "succeeded":
                break
            time.sleep(0.02)
        assert dl_calls[0][:2] == ("qwen3-asr", None)

        # Verify real orig_download_preset(source=None) resolves saved setting ("hf-mirror") and passes valid argv
        popen_cmds: list[list[str]] = []

        class _FakeProc:
            returncode = 0
            stdout = iter(['{"event": "done", "model_id": "Qwen/Qwen3-ASR-1.7B"}\n'])

            def poll(self):
                return 0

        monkeypatch.setattr(asr, "find_local_snapshot_with_source", lambda _mid: (None, None))
        monkeypatch.setattr(asr, "find_local_snapshot", lambda _mid: None)
        monkeypatch.setattr(asr.subprocess, "Popen", lambda cmd, **kw: popen_cmds.append(cmd) or _FakeProc())
        orig_download_preset("qwen3-asr", source=None)
        assert popen_cmds and "--source" in popen_cmds[0]
        assert popen_cmds[0][popen_cmds[0].index("--source") + 1] == "hf-mirror"

        # H4: Concurrent import on same preset -> 409
        imp_gate = threading.Event()
        orig_import = asr.import_local_model

        def slow_import(*a, **kw):
            imp_gate.wait(timeout=3.0)
            return orig_import(*a, **kw)

        monkeypatch.setattr(asr, "import_local_model", slow_import)
        r_imp1 = client.post("/api/asr/local/import", json={"preset": "kana-whisper", "path": str(ext_whisper), "mode": "link"})
        assert r_imp1.status_code == 200
        r_imp2 = client.post("/api/asr/local/import", json={"preset": "kana-whisper", "path": str(ext_whisper), "mode": "link"})
        assert r_imp2.status_code == 409
        imp_gate.set()
        for _ in range(50):
            if client.get(f"/api/jobs/{r_imp1.json()['id']}").json()["status"] == "succeeded":
                break
            time.sleep(0.02)


@pytest.mark.parametrize("second_start,second_end", [(500, 3900), (500, 2300), (1300, 4900)])
def test_listening_windows_respect_each_voice(second_start, second_end):
    from kara_align.models import Calibration, LineTiming
    from kara_align.reading.audio_reading import _windows_from_lrc, _windows_from_result

    doc = LyricsDoc(lines=[
        Line(text="傍が好き", imported_start_ms=500),
        Line(text="傍が好き", voice="secondary", imported_start_ms=second_start),
        Line(text="明日", imported_start_ms=4000),
        Line(text="今日", voice="secondary", imported_start_ms=5000),
    ])
    result = types.SimpleNamespace(issues=[], lines=[
        LineTiming(line_id=ln.id, start_ms=ln.imported_start_ms, end_ms=end)
        for ln, end in zip(doc.lines, [3900, second_end, 6000, 6800])
    ])
    aligned = _windows_from_result(result, doc, 8000)
    lrc = _windows_from_lrc(doc, Calibration(), 8000)
    for ln, timing in zip(doc.lines, result.lines):
        for windows in (aligned, lrc):
            start, end = windows[ln.id]
            assert start < timing.start_ms < timing.end_ms < end
    assert lrc[doc.lines[0].id] == (200, 4200)
    assert lrc[doc.lines[1].id] == (second_start - 300, 5200)


@pytest.mark.parametrize("change", ["anchor", "voice", "sing", "shift", "aligned", "offset", "lrc_neighbor"])
def test_listening_rechecks_timing_before_apply(tmp_path, monkeypatch, change):
    from kara_align.models import LineAnchor

    h = S.create_dir(tmp_path / "proj", "song", mode="lrc")
    S.add_media(h, _write_wav(tmp_path / "song.wav", 8.0), "original")
    pv = S.parse_lyrics(h, "[00:00.50]この運命を\n[00:03.00]君と歩く", mode="lrc")
    S.apply_lyrics(h, pv["preview_id"])
    S.calibration_op(h, "confirm-zero")
    script = [("konosadameo", 500, 1900), ("kimitoaruku", 3000, 4400)]
    if change == "aligned":
        S.update_settings(h, config={"backend": "scripted"})
        monkeypatch.setattr(ScriptedBackend, "default_script", script)
        S.run_align(h)
    elif change == "lrc_neighbor":
        def no_alignment(*args, **kwargs):
            raise ValueError("force LRC fallback")

        monkeypatch.setattr("kara_align.align.runner.run_alignment", no_alignment)
    line, neighbor = h.project.lyrics.sung_lines()
    out = analyze_audio_readings(h, preset="mms-dict", line_ids=[line.id], backend=ScriptedBackend(script))
    assert out["audio_meta"]["lines"][line.id]["confidence"] == "high"
    if change == "anchor":
        line.anchor = LineAnchor(abs_ms=5500)
    elif change == "voice":
        line.voice = "secondary"
    elif change == "sing":
        line.sing = False
    elif change == "shift":
        h.project.calibration.user_shift_ms = 1500
    elif change == "lrc_neighbor":
        neighbor.anchor = LineAnchor(abs_ms=5500)
    elif change == "aligned":
        h.project.result().lines[0].start_ms += 400
    else:
        h.project.asset("original").origin_offset_samples += 2000
        with pytest.raises(S.ServiceError, match="偏移"):
            S.apply_audio_readings(h, out["report_id"])
        return
    with pytest.raises(S.ServiceError, match="听音"):
        S.ai_apply(h, out["report_id"])
    summary = S.apply_audio_readings(h, out["report_id"])
    assert summary["conflicts"] == [line.id]
    assert not summary["applied"]
    reopened = S.open_dir(h.dir).project.lyrics.line(line.id)
    assert next(seg.reading for seg in reopened.segments if seg.surface == "運命") == "うんめい"


def test_trial_window_is_invalidated_by_decode_settings(tmp_path):
    h = S.create_dir(tmp_path / "proj", "song", mode="lrc")
    S.add_media(h, _write_wav(tmp_path / "song.wav", 8.0), "original")
    pv = S.parse_lyrics(h, "[00:02.00]この運命を\n[00:05.00]君と歩く", mode="lrc")
    S.apply_lyrics(h, pv["preview_id"])
    S.calibration_op(h, "confirm-zero")
    lid = h.project.lyrics.sung_lines()[0].id
    backend = ScriptedBackend([("konosadameo", 500, 1900), ("kimitoaruku", 5000, 6400)])
    old = analyze_audio_readings(h, preset="mms-dict", line_ids=[lid], backend=backend)
    S.update_settings(h, config={"decode": {"left_margin_ms": 0}})
    new = analyze_audio_readings(h, preset="mms-dict", line_ids=[lid], backend=backend)
    assert old["audio_meta"]["lines"][lid]["confidence"] == "high"
    assert new["audio_meta"]["lines"][lid]["confidence"] == "unchanged"
    assert old["audio_meta"]["lines"][lid]["start_ms"] < new["audio_meta"]["lines"][lid]["start_ms"]
    summary = S.apply_audio_readings(h, old["report_id"])
    assert summary["conflicts"] == [lid] and not summary["applied"]
    assert not S.apply_audio_readings(h, new["report_id"])["conflicts"]
    saved = S.open_dir(h.dir).project.lyrics.line(lid)
    assert next(seg.reading for seg in saved.segments if seg.surface == "運命") == "うんめい"
