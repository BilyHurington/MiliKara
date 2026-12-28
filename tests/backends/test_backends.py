import builtins
import json
import logging
import os
import types

import numpy as np
import pytest

from kara_align.align import backends as B
from kara_align.align.backends.chunking import (chunk_plan, chunked_forward, conv_output_length,
                                                receptive_field)
from kara_align.align.backends.fake import ScriptedBackend
from kara_align.align.backends.wav2vec2_ctc import tokenize_chars
from kara_align.align.emission_cache import EmissionCache, emission_cache_key
from kara_align.interfaces import CancelToken, Cancelled
from kara_align.models import AlignConfig, BackendInfo

KERNELS = [10, 3, 3, 3, 3, 2, 2]
STRIDES = [5, 2, 2, 2, 2, 2, 2]
HOP, RF = 320, 400


def nframes(n):
    return conv_output_length(n, KERNELS, STRIDES)


# -- chunking arithmetic ----------------------------------------------------

def test_receptive_field_and_lengths():
    assert receptive_field(KERNELS, STRIDES) == RF
    assert int(np.prod(STRIDES)) == HOP
    assert nframes(399) == 0
    assert nframes(400) == 1
    assert nframes(16000) == 49
    for n in [400, 719, 720, 16000, 12345]:
        assert nframes(n) == (n - RF) // HOP + 1


def _position_forward(seg_start_holder):
    """Synthetic model: frame j of a segment encodes its absolute first sample."""
    def forward(seg):
        # the segment carries its absolute sample index as the signal value
        n = nframes(len(seg))
        starts = seg[np.arange(n) * HOP]
        ends = seg[np.arange(n) * HOP + RF - 1]
        return np.stack([starts, ends], axis=1).astype(np.float32)
    return forward


@pytest.mark.parametrize("n", [400, 5000, 16000 * 7 + 123, 16000 * 61 + 7])
@pytest.mark.parametrize("chunk,ctx", [(16000, 0), (16000, 3000), (20 * 16000, 3 * 16000), (1000, 50)])
def test_chunked_frames_contiguous(n, chunk, ctx):
    audio = np.arange(n, dtype=np.float64)  # value == absolute sample index
    out = chunked_forward(audio, _position_forward(None), hop=HOP, rf=RF, n_frames=nframes,
                          chunk_samples=chunk, context_samples=ctx)
    total = nframes(n)
    assert out.shape[0] == total
    # every global frame g must come from samples [g*hop, g*hop+rf)
    np.testing.assert_array_equal(out[:, 0], np.arange(total) * HOP)
    np.testing.assert_array_equal(out[:, 1], np.arange(total) * HOP + RF - 1)


def test_chunk_plan_covers_once():
    plan = chunk_plan(16000 * 50, HOP, RF, nframes, 16000 * 20, 16000 * 3)
    frames = [f for f0, f1, *_ in plan for f in range(f0, f1)]
    assert frames == list(range(nframes(16000 * 50)))
    for f0, f1, s0, s1 in plan:
        assert s0 % HOP == 0 and s0 <= f0 * HOP and (f1 - 1) * HOP + RF <= s1


def test_chunked_forward_cancel_and_progress():
    seen = []
    tok = CancelToken()

    def fwd(seg):
        tok.cancel()
        return np.zeros((nframes(len(seg)), 2), np.float32)

    with pytest.raises(Cancelled):
        chunked_forward(np.zeros(16000 * 5, np.float32), fwd, hop=HOP, rf=RF, n_frames=nframes,
                        chunk_samples=16000, context_samples=0, cancel=tok, progress=seen.append)
    assert seen == [pytest.approx(1 / 5)]


def test_chunked_forward_short_audio():
    out = chunked_forward(np.zeros(100, np.float32), lambda s: np.zeros((max(nframes(len(s)), 1), 3)),
                          hop=HOP, rf=RF, n_frames=nframes, chunk_samples=16000, context_samples=0)
    assert out.shape == (0, 3)


# -- tokenization -------------------------------------------------------------

def test_tokenize_unknown_chars_reported():
    vocab = {"|": 0, "a": 1, "k": 11, "i": 9, "'": 27, "[PAD]": 29, "[UNK]": 28}
    toks = tokenize_chars(["u1", "u2", "u3"], ["Ki", "kā", "a i"], vocab, {"[PAD]", "[UNK]", "|"})
    assert toks[0].token_ids == [11, 9] and toks[0].unknown == []
    assert toks[1].token_ids == [11] and toks[1].unknown == ["ā"]
    assert toks[2].token_ids == [1, 9]  # whitespace skipped, not reported
    assert tokenize_chars(["x"], ["|"], vocab, {"|"})[0].unknown == ["|"]


# -- scripted backend -----------------------------------------------------------

def test_scripted_backend_deterministic():
    script = [("kimi", 500, 900), ("to", 1000, 1200)]
    b1 = ScriptedBackend(script, noise=0.3, seed=7)
    b2 = ScriptedBackend(script, noise=0.3, seed=7)
    audio = np.zeros(16000 * 2, np.float32)
    e1, e2 = b1.emissions(audio), b2.emissions(audio)
    np.testing.assert_array_equal(e1.logp, e2.logp)
    assert e1.logp.shape == (100, 28)
    np.testing.assert_allclose(np.exp(e1.logp).sum(1), 1.0, rtol=1e-5)
    clean = ScriptedBackend(script).emissions(audio)
    arg = clean.logp.argmax(1)
    assert arg[:25].tolist() == [0] * 25
    assert arg[25] == 11  # 'k' starts at 500 ms == frame 25
    assert clean.frame_map.frame_start_ms(25) == 500
    toks = b1.tokenize(["a", "b"], ["ki", "n?"])
    assert toks[0].token_ids == [11, 9] and toks[1].unknown == ["?"]


def test_scripted_origin_offset():
    e = ScriptedBackend([("a", 1000, 1100)]).emissions(np.zeros(16000), origin_samples=8000)
    assert e.frame_map.frame_start_ms(0) == 500
    assert e.logp.argmax(1)[25] == 1  # 1000 ms original -> frame 25 of the stem


# -- registry --------------------------------------------------------------------

def test_registry_lists_and_builds_scripted():
    names = {b["name"] for b in B.list_backends()}
    assert {"mms-ja", "wav2vec2-ctc", "scripted"} <= names
    mms = next(b for b in B.list_backends() if b["name"] == "mms-ja")
    assert mms["default_revision"] and mms["license"]
    be = B.get_backend(AlignConfig(backend="scripted"))
    assert isinstance(be, ScriptedBackend)
    with pytest.raises(ValueError, match="未知的对齐后端"):
        B.get_backend(AlignConfig(backend="nope"))


def test_registry_error_without_torch(monkeypatch):
    import importlib.util as iu
    real = iu.find_spec
    monkeypatch.setattr(iu, "find_spec", lambda name, *a, **k: None if name in ("torch", "transformers") else real(name, *a, **k))
    with pytest.raises(RuntimeError, match=r"milikara\[ml\]"):
        B.get_backend(AlignConfig(backend="mms-ja"))
    mms = next(b for b in B.list_backends() if b["name"] == "mms-ja")
    assert mms["available"] is False and "torch" in mms["missing"]


def test_import_ml_error_message(monkeypatch):
    from kara_align.align.backends import wav2vec2_ctc as W
    real_import = builtins.__import__

    def fake_import(name, *a, **k):
        if name in ("torch", "transformers"):
            raise ImportError(name)
        return real_import(name, *a, **k)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    with pytest.raises(RuntimeError, match=r"pip install 'milikara\[ml\]'"):
        W._import_ml()


# -- emission cache -----------------------------------------------------------------

def _info(**kw):
    base = dict(name="mms-ja", model_id="m", model_revision="r1", profile="ja-hepburn", sample_rate=16000,
                frame_hop_samples=320, extra={"device": "cpu"})
    base.update(kw)
    return BackendInfo(**base)


def test_cache_key_sensitivity():
    k = lambda **kw: emission_cache_key(kw.pop("sha", "abc"), kw.pop("role", "original"), kw.pop("origin", 0),
                                        kw.pop("info", _info()), kw.pop("chunk", 20.0), kw.pop("ctx", 3.0),
                                        kw.pop("rs", "soxr16k"))
    base = k()
    assert base == k()
    assert base == k(info=_info(extra={"device": "mps", "notes": ["x"]}))  # device doesn't matter
    for variant in [k(sha="abd"), k(role="vocals"), k(origin=10), k(info=_info(model_id="m2")),
                    k(info=_info(model_revision="r2")), k(info=_info(profile="other")), k(chunk=10.0),
                    k(ctx=2.0), k(rs="poly")]:
        assert variant != base


def test_cache_roundtrip_and_refuse_partial(tmp_path):
    cache = EmissionCache(tmp_path / "em")
    e = ScriptedBackend([("ka", 100, 300)]).emissions(np.zeros(16000, np.float32), origin_samples=640)
    with pytest.raises(ValueError):
        cache.put("k1", e, complete=False)
    assert cache.get("k1") is None
    cache.put("k1", e, _info(), complete=True)
    got = cache.get("k1")
    np.testing.assert_array_equal(got.logp, e.logp)
    assert got.logp.dtype == np.float32
    assert got.frame_map == e.frame_map and got.blank_id == 0 and got.cache_key == "k1"
    assert cache.size_bytes() > 0
    assert not list((tmp_path / "em").rglob("*.tmp"))
    cache.clear()
    assert cache.get("k1") is None and cache.size_bytes() == 0


def test_cache_ignores_incomplete_or_corrupt(tmp_path):
    cache = EmissionCache(tmp_path)
    e = ScriptedBackend().emissions(np.zeros(3200, np.float32))
    cache.put("kk", e, complete=True)
    npz, meta = cache._paths("kk")
    m = json.loads(meta.read_text())
    m["complete"] = False
    meta.write_text(json.dumps(m))
    assert cache.get("kk") is None
    cache.put("kk", e, complete=True)
    npz.write_bytes(b"garbage")
    assert cache.get("kk") is None
    cache.put("kk", e, complete=True)
    meta.unlink()  # array without meta == crashed write
    assert cache.get("kk") is None


# -- real weights --------------------------------------------------------------------

@pytest.mark.ml
def test_mms_chunked_matches_unchunked():
    from kara_align.align.backends.wav2vec2_ctc import MMSJapaneseBackend
    rng = np.random.default_rng(0)
    t = np.arange(16000 * 6) / 16000
    audio = (0.3 * np.sin(2 * np.pi * 220 * t) * (1 + np.sin(2 * np.pi * 1.5 * t)) +
             0.02 * rng.normal(size=t.size)).astype(np.float32)
    whole = MMSJapaneseBackend(device="cpu", chunk_s=100, context_s=0).emissions(audio)
    chunked = MMSJapaneseBackend(device="cpu", chunk_s=2.0, context_s=2.0).emissions(audio)
    assert whole.logp.shape == chunked.logp.shape == (nframes(audio.size), 32)
    # identical frame grid; values close (context limited to 2 s)
    diff = np.abs(np.exp(whole.logp) - np.exp(chunked.logp)).max(axis=1)
    assert np.median(diff) < 0.05
    assert (whole.logp.argmax(1) == chunked.logp.argmax(1)).mean() > 0.9


@pytest.mark.ml
def test_mms_tokenize_and_info():
    from kara_align.align.backends.wav2vec2_ctc import DEFAULT_REVISION, MMSJapaneseBackend
    be = MMSJapaneseBackend(device="cpu")
    toks = be.tokenize(["u1", "u2"], ["kyo", "n-"])
    assert toks[0].unknown == [] and len(toks[0].token_ids) == 3
    assert toks[1].unknown == ["-"]
    info = be.info()
    assert info.model_revision == DEFAULT_REVISION and info.frame_hop_samples == 320
    assert info.license == "cc-by-nc-sa-4.0"
    assert be.hop_samples == 320 and be.sample_rate == 16000


def test_backend_info_names_the_device_without_loading_the_model():
    pytest.importorskip("torch")
    from kara_align.align.backends.wav2vec2_ctc import MMSJapaneseBackend

    b = MMSJapaneseBackend(device="cpu")
    assert b.info().extra["device"] == "cpu" and b._entry is None  # recorded in results, nothing loaded
    assert MMSJapaneseBackend(device="auto").info().extra["device"] in ("cpu", "mps", "cuda")


def test_alignment_model_loads_local_snapshot_without_the_hub(tmp_path, monkeypatch, caplog):
    from kara_align.align.backends import wav2vec2_ctc as W

    snap = tmp_path / "local-model"
    snap.mkdir()
    (snap / "config.json").write_text("{}")
    (snap / "vocab.json").write_text('{"<pad>": 0}')
    (snap / "model.safetensors").write_bytes(b"w")

    calls = []

    class _Model:
        config = types.SimpleNamespace(conv_kernel=[3], conv_stride=[2], vocab_size=4, pad_token_id=0)

        def eval(self):
            return self

        def to(self, device):
            return self

    class _Tok:
        pad_token_id = 0
        all_special_tokens = ["[PAD]"]
        word_delimiter_token = "|"

        def get_vocab(self):
            return {"<pad>": 0}

    class _Fe:
        sampling_rate = 16000
        do_normalize = True

    def _from_pretrained(source, **kw):
        calls.append((source, kw))
        return _Model()

    def _tok_from_pretrained(source, **kw):
        calls.append((source, kw))
        return _Tok()

    def _fe_from_pretrained(source, **kw):
        calls.append((source, kw))
        return _Fe()

    fake_transformers = types.SimpleNamespace(
        Wav2Vec2ForCTC=types.SimpleNamespace(from_pretrained=_from_pretrained),
        AutoTokenizer=types.SimpleNamespace(from_pretrained=_tok_from_pretrained),
        AutoFeatureExtractor=types.SimpleNamespace(from_pretrained=_fe_from_pretrained),
    )
    monkeypatch.setattr(W, "_import_ml", lambda: (object(), fake_transformers))
    W._MODEL_CACHE.pop((str(snap), None, "cpu"), None)
    try:
        entry = W.load_model(str(snap), None, "cpu")
    finally:
        W._MODEL_CACHE.pop((str(snap), None, "cpu"), None)

    assert entry["sample_rate"] == 16000
    assert calls == [(str(snap), {"local_files_only": True})] * 3

    # Feature-extractor fallback logs a warning and uses safe defaults
    def _fe_fail(source, **kw):
        raise FileNotFoundError("no preprocessor_config.json")

    fake_transformers_no_fe = types.SimpleNamespace(
        Wav2Vec2ForCTC=types.SimpleNamespace(from_pretrained=_from_pretrained),
        AutoTokenizer=types.SimpleNamespace(from_pretrained=_tok_from_pretrained),
        AutoFeatureExtractor=types.SimpleNamespace(from_pretrained=_fe_fail),
    )
    monkeypatch.setattr(W, "_import_ml", lambda: (object(), fake_transformers_no_fe))
    W._MODEL_CACHE.pop((str(snap), None, "cpu"), None)
    try:
        with caplog.at_level(logging.WARNING, logger=W.__name__):
            entry2 = W.load_model(str(snap), None, "cpu")
        assert entry2["sample_rate"] == 16000 and entry2["do_normalize"] is True
        assert any("AutoFeatureExtractor load failed" in r.message for r in caplog.records)
    finally:
        W._MODEL_CACHE.pop((str(snap), None, "cpu"), None)

    # Configured model_id + revision remain in info() and emission cache keys when loaded from Hub snapshot
    cache_root = tmp_path / "models"
    hub_snap = cache_root / "alignment" / "models--org--m" / "snapshots" / "rev123"
    hub_snap.mkdir(parents=True)
    (hub_snap / "config.json").write_text("{}")
    (hub_snap / "vocab.json").write_text('{"<pad>": 0}')
    (hub_snap / "model.safetensors").write_bytes(b"w")
    monkeypatch.setenv("KARA_ALIGN_MODELS", str(cache_root))
    monkeypatch.setattr(W, "_import_ml", lambda: (object(), fake_transformers))
    calls.clear()
    W._MODEL_CACHE.pop(("org/m", "rev123", "cpu"), None)
    try:
        be = W.Wav2Vec2CTCBackend(model_id="org/m", revision="rev123", device="cpu")
        assert be.sample_rate == 16000
        assert calls == [(str(hub_snap), {"local_files_only": True})] * 3
        info = be.info()
        assert info.model_id == "org/m" and info.model_revision == "rev123"
        # Compare local snapshot load vs Hub fallback load: info() and emission cache key must be identical
        monkeypatch.setattr(W, "_local_snapshot_path", lambda *a: None)
        monkeypatch.setattr(W, "_download_hub_snapshot", lambda *a: None)
        W._MODEL_CACHE.pop(("org/m", "rev123", "cpu"), None)
        be_hub = W.Wav2Vec2CTCBackend(model_id="org/m", revision="rev123", device="cpu")
        be_hub.sample_rate
        info_hub = be_hub.info()
        assert info == info_hub
        assert emission_cache_key("sha", "vocals", 0, info, 20.0, 3.0, "resample_poly->16000") == emission_cache_key(
            "sha", "vocals", 0, info_hub, 20.0, 3.0, "resample_poly->16000"
        )
    finally:
        W._MODEL_CACHE.pop(("org/m", "rev123", "cpu"), None)


def test_local_snapshot_path_requires_complete_weights_and_tokenizer(tmp_path):
    from kara_align.align.backends import wav2vec2_ctc as W

    cache = tmp_path / "alignment"
    snap = cache / "models--org--m" / "snapshots" / "rev"
    snap.mkdir(parents=True)
    (snap / "config.json").write_text("{}")
    (snap / "vocab.json").write_text('{"<pad>": 0}')
    (snap / "model.safetensors").write_bytes(b"w")
    assert W._local_snapshot_path("org/m", "rev", str(cache)) == str(snap)

    # Missing vocab.json/tokenizer.json (even with tokenizer_config.json present) must fall back to Hub
    (snap / "vocab.json").unlink()
    (snap / "tokenizer_config.json").write_text("{}")
    assert W._local_snapshot_path("org/m", "rev", str(cache)) is None

    # tokenizer.json also satisfies tokenizer completeness
    (snap / "tokenizer.json").write_text("{}")
    assert W._local_snapshot_path("org/m", "rev", str(cache)) == str(snap)

    # Sharded weights must verify all shards exist
    (snap / "model.safetensors").unlink()
    (snap / "model.safetensors.index.json").write_text(json.dumps({"weight_map": {"a": "s1.safetensors", "b": "s2.safetensors"}}))
    (snap / "s1.safetensors").write_bytes(b"1")
    assert W._local_snapshot_path("org/m", "rev", str(cache)) is None
    (snap / "s2.safetensors").write_bytes(b"2")
    assert W._local_snapshot_path("org/m", "rev", str(cache)) == str(snap)

    # fetch_models.py dereferenced layout (no blobs/, no refs/) still resolves pinned revision
    fetch_cache = tmp_path / "fetch_models_layout" / "alignment"
    fetch_snap = fetch_cache / f"models--{W.DEFAULT_MODEL_ID.replace('/', '--')}" / "snapshots" / W.DEFAULT_REVISION
    fetch_snap.mkdir(parents=True)
    (fetch_snap / "config.json").write_text("{}")
    (fetch_snap / "vocab.json").write_text('{"<pad>": 0}')
    (fetch_snap / "model.safetensors").write_bytes(b"w")
    assert W._local_snapshot_path(W.DEFAULT_MODEL_ID, W.DEFAULT_REVISION, str(fetch_cache)) == str(fetch_snap)


def test_emissions_mps_fallback_respects_cancel(monkeypatch):
    from kara_align.align.backends import wav2vec2_ctc as W

    tok = CancelToken()
    load_calls = []

    class _FakeTensor:
        def __init__(self, arr):
            self.arr = arr

        def unsqueeze(self, _d):
            return self

        def to(self, _dev):
            return self

    class _FakeModel:
        def __call__(self, _inp):
            tok.cancel()
            raise RuntimeError("mps op unsupported")

    class _CM:
        def __enter__(self):
            return None

        def __exit__(self, *a):
            return False

    fake_torch = types.SimpleNamespace(
        inference_mode=lambda: _CM(),
        from_numpy=lambda arr: _FakeTensor(arr),
    )
    monkeypatch.setattr(W, "_import_ml", lambda: (fake_torch, object()))
    monkeypatch.setattr(W, "load_model", lambda *a: load_calls.append(a) or {})

    be = W.MMSJapaneseBackend(device="mps")
    be.device = "mps"
    be._entry = {
        "model": _FakeModel(),
        "vocab": {"<pad>": 0},
        "blank_id": 0,
        "word_delimiter": "|",
        "special": {"[PAD]"},
        "sample_rate": 16000,
        "do_normalize": False,
        "kernels": [10],
        "strides": [2],
        "vocab_size": 4,
    }

    with pytest.raises(Cancelled):
        be.emissions(np.zeros(3200, dtype=np.float32), cancel=tok)
    assert load_calls == []


def test_wav2vec2_fast_path_respects_hf_endpoint_offline_and_shard_safety(tmp_path, monkeypatch):
    from pathlib import Path
    from kara_align import settings as app_settings
    from kara_align.align.backends import wav2vec2_ctc as W
    from kara_align.reading import hf_sources

    # 1. Shard path traversal rejected in _local_snapshot_path
    cache = tmp_path / "alignment"
    trav = cache / "models--org--trav" / "snapshots" / "rev"
    trav.mkdir(parents=True)
    (trav / "config.json").write_text("{}")
    (trav / "vocab.json").write_text('{"<pad>": 0}')
    (trav / "model.safetensors.index.json").write_text(json.dumps({"weight_map": {"w": "../escape.safetensors"}}))
    assert W._local_snapshot_path("org/trav", "rev", str(cache)) is None

    # 2. Setting HF_ENDPOINT still uses _download_hub_snapshot fast path & passes token=False for mirrors
    monkeypatch.setenv("KARA_ALIGN_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("KARA_ALIGN_MODELS", str(tmp_path / "models"))
    monkeypatch.setenv("HF_ENDPOINT", "https://hf-mirror.example")
    monkeypatch.delenv("HF_HUB_OFFLINE", raising=False)
    monkeypatch.delenv("TRANSFORMERS_OFFLINE", raising=False)

    resolve_calls = []
    snap_calls = []

    def fake_resolve(source, model_id, *, custom_endpoint="", timeout=4.5, **_kw):
        resolve_calls.append((source, custom_endpoint))
        return [("custom", custom_endpoint or "https://hf-mirror.example")], []

    def fake_snap(**kw):
        snap_calls.append((kw.get("endpoint"), kw.get("token"), os.environ.get("HF_HUB_DISABLE_XET")))
        s = Path(kw["cache_dir"]) / ("models--" + kw["repo_id"].replace("/", "--")) / "snapshots" / (kw["revision"] or "main")
        s.mkdir(parents=True, exist_ok=True)
        (s / "config.json").write_text("{}")
        (s / "vocab.json").write_text('{"<pad>": 0}')
        (s / "model.safetensors").write_bytes(b"w")
        return str(s)

    monkeypatch.setattr(hf_sources, "resolve_endpoints", fake_resolve)
    monkeypatch.setattr("huggingface_hub.snapshot_download", fake_snap)

    out_snap = W._download_hub_snapshot("org/fast", "rev1", str(tmp_path / "dl_cache"))
    assert out_snap is not None
    assert resolve_calls == [("custom", "https://hf-mirror.example")]
    assert snap_calls == [("https://hf-mirror.example", False, "1")]

    # 3. Custom with empty endpoint in settings falls back to auto instead of crashing
    monkeypatch.delenv("HF_ENDPOINT", raising=False)
    app_settings.update({"simple": {"asr_download_source": "custom", "asr_custom_endpoint": ""}})
    resolve_calls.clear()
    monkeypatch.setattr(
        hf_sources,
        "resolve_endpoints",
        lambda source, mid, custom_endpoint="", timeout=4.5, **_kw: resolve_calls.append((source, custom_endpoint))
        or ([("hf-mirror", "https://hf-mirror.com")], []),
    )
    W._download_hub_snapshot("org/empty_custom", "rev2", str(tmp_path / "dl_cache2"))
    assert resolve_calls == [("auto", "")]

    # 4. HF_HUB_OFFLINE=1 skips _download_hub_snapshot entirely (zero Hub download calls)
    monkeypatch.setenv("HF_HUB_OFFLINE", "1")
    monkeypatch.setattr(W, "_local_snapshot_path", lambda *a: None)
    monkeypatch.setattr(W, "_download_hub_snapshot", lambda *a: (_ for _ in ()).throw(AssertionError("should not download offline")))

    class _Model:
        config = types.SimpleNamespace(conv_kernel=[3], conv_stride=[2], vocab_size=4, pad_token_id=0)

        def eval(self):
            return self

        def to(self, _d):
            return self

    class _Tok:
        pad_token_id = 0
        all_special_tokens = ["[PAD]"]
        word_delimiter_token = "|"

        def get_vocab(self):
            return {"<pad>": 0}

    fake_tf = types.SimpleNamespace(
        Wav2Vec2ForCTC=types.SimpleNamespace(from_pretrained=lambda *a, **kw: _Model()),
        AutoTokenizer=types.SimpleNamespace(from_pretrained=lambda *a, **kw: _Tok()),
        AutoFeatureExtractor=types.SimpleNamespace(from_pretrained=lambda *a, **kw: types.SimpleNamespace(sampling_rate=16000, do_normalize=True)),
    )
    monkeypatch.setattr(W, "_import_ml", lambda: (object(), fake_tf))
    W._MODEL_CACHE.pop(("org/offline", None, "cpu"), None)
    try:
        W.load_model("org/offline", None, "cpu")
    finally:
        W._MODEL_CACHE.pop(("org/offline", None, "cpu"), None)
