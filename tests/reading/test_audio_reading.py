"""Tests for audio-grounded Japanese reading annotation (ASR + CTC verification + API)."""

from __future__ import annotations

import json
import wave
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from kara_align import pipeline as P
from kara_align import service as S
from kara_align.align.backends.fake import VOCAB, ScriptedBackend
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
