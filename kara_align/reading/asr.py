"""Local Japanese ASR engine for audio-grounded reading annotation.

Supports cross-platform (Windows + macOS) inference via Hugging Face
``transformers`` Whisper models (no extra pip dependencies beyond ``[ml]``),
plus a zero-download fallback using MiliKara's built-in ``mms-ja`` CTC model.

Important runtime constraints:
* Portable launchers (``MiliKara.command`` / ``MiliKara.bat``) set
  ``HF_HUB_OFFLINE=1`` and ``TRANSFORMERS_OFFLINE=1``.  Inference always loads
  strictly with ``local_files_only=True``.  On-demand downloading runs in a
  child subprocess (``kara_align.reading.asr_download``) with those offline env
  vars cleared.
* Portable bundles do not ship ``accelerate``, so ``from_pretrained`` must
  never be called with ``low_cpu_mem_usage=True`` or ``device_map=...``.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

import numpy as np

from ..align.backends.wav2vec2_ctc import DEFAULT_MODEL_ID as MMS_MODEL_ID
from ..align.backends.wav2vec2_ctc import ML_HINT, _import_ml, resolve_device
from ..gpu import is_rocm
from ..interfaces import CancelToken, Cancelled
from ..procs import NEW_GROUP, command, kill_tree
from ..project import store
from .japanese import is_kana_text, is_kanji, rule_segments, to_hiragana

DEFAULT_ASR_PRESET = "mms-dict"
MAX_SLICE_SECONDS = 28.0
MIN_SLICE_SECONDS = 0.1
SILENCE_RMS_DB = -60.0
LEGACY_PRESET_ALIASES: dict[str, str] = {
    "mms-ctc": "mms-dict",
    "kana-anime-whisper": "mms-dict",
    "kotoba-whisper": "mms-dict",
}

_ASR_CACHE: dict[tuple[str, str, str], dict[str, Any]] = {}
_LOCK = threading.Lock()
_BENIGN_GEN_WARNINGS_FILTERED = False


class _WhisperGenWarningFilter(logging.Filter):
    """Suppress known harmless transformers 4.5x Whisper `.generate()` chatter."""

    def filter(self, record: logging.LogRecord) -> bool:
        if record.levelno != logging.WARNING:
            return True
        msg = record.getMessage()
        if msg.startswith("`generation_config` default values have been modified"):
            return False
        if msg.startswith("A custom logits processor of type ") and "SuppressTokens" in msg:
            return False
        return True


def _install_whisper_warning_filter() -> None:
    global _BENIGN_GEN_WARNINGS_FILTERED
    if _BENIGN_GEN_WARNINGS_FILTERED:
        return
    logger = logging.getLogger("transformers.generation.utils")
    if not any(isinstance(f, _WhisperGenWarningFilter) for f in logger.filters):
        logger.addFilter(_WhisperGenWarningFilter())
    _BENIGN_GEN_WARNINGS_FILTERED = True


@dataclass(frozen=True)
class AsrPreset:
    name: str
    model_id: str
    label: str
    size_hint: str
    license: str
    output_script: str  # "mms_dict" | "kana" | "mixed"
    engine: str  # "mms_dict" | "whisper" | "qwen2_5_omni" | "qwen3_asr"
    requires_download: bool
    notes: str


ASR_PRESETS: tuple[AsrPreset, ...] = (
    AsrPreset(
        name="mms-dict",
        model_id=MMS_MODEL_ID,
        label="内置歌声词典优选（推荐 · 免额外下载）",
        size_hint="已内置",
        license="CC-BY-NC-SA-4.0",
        output_script="mms_dict",
        engine="mms_dict",
        requires_download=False,
        notes="先用自带日语歌声模型直接对词典多音字候选声学打分，零幻觉、免下载、速度快；极端异常词辅以音拍解码补救",
    ),
    AsrPreset(
        name="kana-whisper",
        model_id="sbintuitions/kana-whisper",
        label="Kana Whisper（假名直出 · 补抓当て字）",
        size_hint="约 3.2 GB",
        license="MIT",
        output_script="kana",
        engine="whisper",
        requires_download=True,
        notes="内置词典声学优选后，用假名直出 Whisper 补抓词典外当て字与特殊唱法",
    ),
    AsrPreset(
        name="qwen2.5-omni",
        model_id="Qwen/Qwen2.5-Omni-3B",
        label="Qwen2.5-Omni 3B（多模态 · 照歌词听读音）",
        size_hint="约 7 GB",
        license="Apache-2.0",
        output_script="mixed",
        engine="qwen2_5_omni",
        requires_download=True,
        notes="同时输入歌词原文与歌声，直接按实际唱音输出平假名，抓冷门当て字最强（仅加载 Thinker，建议 16 GB+ 内存）",
    ),
    AsrPreset(
        name="qwen3-asr",
        model_id="Qwen/Qwen3-ASR-1.7B",
        label="Qwen3-ASR 1.7B（歌声强抗噪 ASR）",
        size_hint="约 3.5 GB",
        license="Apache-2.0",
        output_script="mixed",
        engine="qwen3_asr",
        requires_download=True,
        notes="原生针对歌声与混响训练的新一代日语 ASR（内置 Apache-2.0 兼容层，离线开箱可用）",
    ),
)

_PRESETS_BY_NAME = {p.name: p for p in ASR_PRESETS}
ASR_PRESET_NAMES = tuple(p.name for p in ASR_PRESETS)


class AsrModelNotDownloadedError(RuntimeError):
    """Raised when a local ASR preset has not been downloaded to cache yet."""

    def __init__(self, preset: AsrPreset) -> None:
        super().__init__(f"本地语音识别模型「{preset.label}」尚未下载，请先点击“下载模型”")
        self.preset = preset


def normalize_preset_name(name: str) -> str:
    return LEGACY_PRESET_ALIASES.get(name, name)


def is_known_preset(name: str) -> bool:
    return normalize_preset_name(name) in _PRESETS_BY_NAME


def get_preset(name: str) -> AsrPreset:
    canon = normalize_preset_name(name)
    if canon not in _PRESETS_BY_NAME:
        raise ValueError(f"未知的语音识别预设 {name!r}（可选：{', '.join(ASR_PRESET_NAMES)}）")
    return _PRESETS_BY_NAME[canon]


def _repo_folder_name(model_id: str) -> str:
    return "models--" + model_id.replace("/", "--")


def asr_cache_dir(model_id: str) -> Optional[Path]:
    """Return ``<models>/asr`` for HF repo IDs, copying an existing HF hub cache if present.

    Returns ``None`` if ``model_id`` is already a local directory/file path.
    """
    if Path(model_id).expanduser().exists():
        return None
    d = store.models_dir("asr")
    name = _repo_folder_name(model_id)
    if not (d / name).exists():
        hf_home = Path(os.environ.get("HF_HOME", Path.home() / ".cache" / "huggingface"))
        src = Path(os.environ.get("HF_HUB_CACHE", hf_home / "hub")) / name
        if src.is_dir():
            tmp = d / (name + ".part")
            try:
                shutil.rmtree(tmp, ignore_errors=True)
                shutil.copytree(src, tmp, symlinks=os.name != "nt")
                os.replace(tmp, d / name)
            except OSError:
                shutil.rmtree(tmp, ignore_errors=True)
    return d


def _snapshot_has_weights(snap: Path) -> bool:
    if not snap.is_dir() or not (snap / "config.json").is_file():
        return False
    if (snap / "model.safetensors").is_file() or (snap / "pytorch_model.bin").is_file():
        return True
    for index_name in ("model.safetensors.index.json", "pytorch_model.bin.index.json"):
        idx_path = snap / index_name
        if not idx_path.is_file():
            continue
        try:
            data = json.loads(idx_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        weight_map = data.get("weight_map")
        if not isinstance(weight_map, dict) or not weight_map:
            return False
        shards = {str(v) for v in weight_map.values() if v}
        return bool(shards) and all((snap / shard).is_file() for shard in shards)
    return False


def find_local_snapshot(model_id: str) -> Optional[Path]:
    p = Path(model_id).expanduser()
    if p.exists():
        return p if _snapshot_has_weights(p) else None
    d = store.models_dir("asr")
    repo_dir = d / _repo_folder_name(model_id)
    snaps = repo_dir / "snapshots"
    if not snaps.is_dir():
        # also check standard HF cache without copying
        hf_home = Path(os.environ.get("HF_HOME", Path.home() / ".cache" / "huggingface"))
        snaps = Path(os.environ.get("HF_HUB_CACHE", hf_home / "hub")) / _repo_folder_name(model_id) / "snapshots"
    if not snaps.is_dir():
        return None
    for cand in sorted(snaps.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True):
        if _snapshot_has_weights(cand):
            return cand
    return None


def is_preset_downloaded(name: str) -> bool:
    preset = get_preset(name)
    if not preset.requires_download:
        return True
    return find_local_snapshot(preset.model_id) is not None


def preset_dicts() -> list[dict[str, Any]]:
    out = []
    for p in ASR_PRESETS:
        snap = find_local_snapshot(p.model_id) if p.requires_download else None
        out.append({
            "name": p.name,
            "model_id": p.model_id,
            "label": p.label,
            "size_hint": p.size_hint,
            "license": p.license,
            "output_script": p.output_script,
            "engine": p.engine,
            "requires_download": p.requires_download,
            "downloaded": True if not p.requires_download else snap is not None,
            "local_path": str(snap) if snap is not None else None,
            "notes": p.notes,
        })
    return out


def download_preset(
    name: str,
    *,
    cancel: Optional[CancelToken] = None,
    progress: Optional[Callable[[float, str], None]] = None,
) -> dict[str, Any]:
    """Download a Whisper ASR preset into ``<models>/asr`` via a subprocess."""
    preset = get_preset(name)
    prog = progress or (lambda f, m="": None)
    if not preset.requires_download:
        prog(1.0, "内置模型无需额外下载")
        return {"preset": preset.name, "downloaded": True, "local_path": None}
    existing = find_local_snapshot(preset.model_id)
    if existing is not None:
        # ensure copied into <models>/asr when it only existed in ~/.cache/huggingface
        asr_cache_dir(preset.model_id)
        prog(1.0, "模型已存在")
        return {"preset": preset.name, "downloaded": True, "local_path": str(find_local_snapshot(preset.model_id) or existing)}

    cache_dir = store.models_dir("asr")
    env = dict(os.environ)
    env.pop("HF_HUB_OFFLINE", None)
    env.pop("TRANSFORMERS_OFFLINE", None)
    env["PYTHONUNBUFFERED"] = "1"
    argv = [
        sys.executable,
        "-m",
        "kara_align.reading.asr_download",
        "--model-id",
        preset.model_id,
        "--cache-dir",
        str(cache_dir),
    ]
    prog(0.05, f"正在下载 {preset.label}（{preset.size_hint}）…")
    try:
        proc = subprocess.Popen(
            command(argv),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            **NEW_GROUP,
        )
    except OSError as exc:
        raise RuntimeError(f"无法启动模型下载进程：{exc}") from exc

    lines: list[str] = []
    last_err = ""

    def reader() -> None:
        assert proc.stdout is not None
        for raw in proc.stdout:
            s = raw.strip()
            if not s:
                continue
            lines.append(s)
            try:
                obj = json.loads(s)
                if obj.get("event") == "error":
                    nonlocal last_err
                    last_err = str(obj.get("message") or "")
            except ValueError:
                pass

    t = threading.Thread(target=reader, daemon=True)
    t.start()
    t0 = time.monotonic()
    done = False
    try:
        while t.is_alive():
            t.join(0.3)
            if cancel is not None and cancel.cancelled:
                raise Cancelled()
            elapsed = time.monotonic() - t0
            frac = min(0.92, 0.08 + elapsed / 180.0 * 0.84)
            prog(frac, f"正在下载 {preset.label}（{preset.size_hint} · 已用 {int(elapsed)}s）")
        done = True
    finally:
        if not done or proc.poll() is None:
            kill_tree(proc)
            t.join(5)

    if proc.returncode != 0:
        detail = last_err or (lines[-1] if lines else f"退出码 {proc.returncode}")
        raise RuntimeError(f"下载 {preset.model_id} 失败：{detail}")
    snap = find_local_snapshot(preset.model_id)
    prog(1.0, "下载完成")
    return {"preset": preset.name, "downloaded": snap is not None, "local_path": str(snap) if snap else None}


def _whisper_dtype(torch_mod: Any, device: str):
    if device == "cpu":
        return torch_mod.float32
    return torch_mod.float16


def _qwen_dtype(torch_mod: Any, device: str):
    if device == "cpu":
        return torch_mod.float32
    if device.startswith("cuda"):
        return torch_mod.bfloat16 if getattr(torch_mod.cuda, "is_bf16_supported", lambda: False)() else torch_mod.float16
    return torch_mod.bfloat16


def _move_model_with_fallback(model: Any, torch_mod: Any, dev: str, dtype: Any) -> tuple[str, Any]:
    try:
        model.eval().to(device=dev, dtype=dtype)
        return dev, dtype
    except (RuntimeError, NotImplementedError):
        if dev == "mps" and dtype == getattr(torch_mod, "bfloat16", None):
            try:
                model.eval().to(device="mps", dtype=torch_mod.float16)
                return "mps", torch_mod.float16
            except (RuntimeError, NotImplementedError):
                pass
        model.eval().to(device="cpu", dtype=torch_mod.float32)
        return "cpu", torch_mod.float32


def _load_cached_model(
    engine: str,
    model_id: str,
    device: str,
    builder: Callable[[Any, Any, dict[str, Any], str], tuple[Any, Any, str, Any]],
) -> dict[str, Any]:
    torch_mod, transformers = _import_ml()
    if engine == "whisper":
        _install_whisper_warning_filter()
    dev = resolve_device(device)
    key = (engine, model_id, dev)
    with _LOCK:
        if key in _ASR_CACHE:
            return _ASR_CACHE[key]

        cache_dir = asr_cache_dir(model_id)
        if find_local_snapshot(model_id) is None:
            preset = next((p for p in ASR_PRESETS if p.model_id == model_id), None)
            if preset is not None:
                raise AsrModelNotDownloadedError(preset)
            raise RuntimeError(f"本地未找到模型 {model_id}")

        kwargs: dict[str, Any] = {"local_files_only": True}
        if cache_dir is not None:
            kwargs["cache_dir"] = str(cache_dir)

        model, processor, actual_dev, actual_dtype = builder(torch_mod, transformers, kwargs, dev)
        entry = {"model": model, "processor": processor, "device": actual_dev, "dtype": actual_dtype}
        _ASR_CACHE[(engine, model_id, actual_dev)] = entry
        _ASR_CACHE[key] = entry
        return entry


def load_whisper_asr(model_id: str, device: str = "auto") -> dict[str, Any]:
    """Load a locally cached Whisper ASR model with ``local_files_only=True``.

    Never uses ``low_cpu_mem_usage=True`` or ``device_map`` so environments
    without ``accelerate`` (such as portable MiliKara builds) work reliably.
    """

    def _build(torch_mod, transformers, kwargs, dev):
        dtype = _whisper_dtype(torch_mod, dev)
        try:
            model = transformers.WhisperForConditionalGeneration.from_pretrained(model_id, **kwargs)
        except Exception:
            model = transformers.AutoModelForSpeechSeq2Seq.from_pretrained(model_id, **kwargs)
        processor = transformers.AutoProcessor.from_pretrained(model_id, **kwargs)
        actual_dev, actual_dtype = _move_model_with_fallback(model, torch_mod, dev, dtype)
        if getattr(model, "generation_config", None) is not None:
            model.generation_config.forced_decoder_ids = None
        return model, processor, actual_dev, actual_dtype

    return _load_cached_model("whisper", model_id, device, _build)


def load_qwen2_5_omni(model_id: str, device: str = "auto") -> dict[str, Any]:
    """Load ``Qwen2.5-Omni`` Thinker-only offline without ``accelerate``."""

    def _build(torch_mod, transformers, kwargs, dev):
        dtype = _qwen_dtype(torch_mod, dev)
        model = transformers.Qwen2_5OmniThinkerForConditionalGeneration.from_pretrained(model_id, **kwargs)
        processor = transformers.Qwen2_5OmniProcessor.from_pretrained(model_id, **kwargs)
        actual_dev, actual_dtype = _move_model_with_fallback(model, torch_mod, dev, dtype)
        return model, processor, actual_dev, actual_dtype

    return _load_cached_model("qwen2_5_omni", model_id, device, _build)


def load_qwen3_asr(model_id: str, device: str = "auto") -> dict[str, Any]:
    """Load ``Qwen3-ASR`` via the vendored Apache-2.0 backend without ``accelerate``."""

    def _build(torch_mod, transformers, kwargs, dev):
        from . import qwen3_asr_backend

        qwen3_asr_backend.ensure_registered()
        dtype = _qwen_dtype(torch_mod, dev)
        model = transformers.AutoModel.from_pretrained(model_id, **kwargs)
        try:
            processor = transformers.AutoProcessor.from_pretrained(model_id, fix_mistral_regex=True, **kwargs)
        except TypeError:
            processor = transformers.AutoProcessor.from_pretrained(model_id, **kwargs)
        actual_dev, actual_dtype = _move_model_with_fallback(model, torch_mod, dev, dtype)
        return model, processor, actual_dev, actual_dtype

    return _load_cached_model("qwen3_asr", model_id, device, _build)


def _collapse_elongations(hiragana: str) -> str:
    """Collapse excessive repeated vowels/long marks from held singing notes."""
    out = re.sub(r"ー{2,}", "ー", hiragana)
    # 3+ identical pure vowel characters -> 2 (preserve genuine double vowels like おおきい)
    out = re.sub(r"([あいうえお])\1{2,}", r"\1\1", out)
    return out


_NOISE_TAG_RE = re.compile(r"\[[^\]]*\]|<\|[^|]*\|>|\([^)]*\)")
_STRIP_PUNCT_RE = re.compile(r"[\s\u3000、。,.!?！？・…「」『』（）()【】\[\]\"'`~～〜\-‐‑–—]+")


def normalize_asr_to_hiragana(text: str, output_script: str = "kana") -> str:
    """Clean raw Whisper ASR output into pure hiragana."""
    if not text:
        return ""
    cleaned = _NOISE_TAG_RE.sub("", text).strip()
    if not cleaned:
        return ""
    if output_script == "mixed" and any(is_kanji(c) for c in cleaned):
        parts: list[str] = []
        for seg in rule_segments(cleaned):
            if seg.reading:
                parts.append(to_hiragana(seg.reading))
            elif is_kana_text(seg.surface):
                parts.append(to_hiragana(seg.surface))
        joined = "".join(parts)
    else:
        joined = to_hiragana(cleaned)
    joined = _STRIP_PUNCT_RE.sub("", joined)
    # keep only hiragana + long vowel mark
    joined = "".join(c for c in joined if ("ぁ" <= c <= "ゖ") or c == "ー")
    return _collapse_elongations(joined)


def _rms_db(x: np.ndarray) -> float:
    if x.size == 0:
        return -120.0
    rms = float(np.sqrt(np.mean(np.square(x, dtype=np.float64))))
    return float(20.0 * np.log10(max(rms, 1e-12)))


def _collapse_long_repeats(text: str, thresh: int = 12) -> str:
    if not text:
        return ""
    res: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        c = 1
        while i + c < n and text[i + c] == text[i]:
            c += 1
        res.append(text[i] if c > thresh else text[i : i + c])
        i += c
    return "".join(res)


def _parse_qwen3_asr_output(raw: str) -> str:
    """Extract transcribed Japanese text from Qwen3-ASR raw decoded string."""
    s = _collapse_long_repeats((raw or "").strip())
    if not s:
        return ""
    if "<asr_text>" in s:
        meta, txt = s.split("<asr_text>", 1)
        if "language none" in meta.lower():
            return ""
        return txt.strip()
    return s


def _build_qwen2_5_omni_prompt(lyric_text: str) -> tuple[str, str]:
    sys_prompt = (
        "You are Qwen, a virtual human developed by the Qwen Team, "
        "capable of perceiving auditory inputs and generating text."
    )
    clean_lyric = (lyric_text or "").strip()
    if clean_lyric:
        user_prompt = (
            f"参考歌词原文：{clean_lyric}\n"
            "请仔细听这段日语歌声的实际唱音，仅输出听到的平假名读音。"
            "遇到当て字、异读或多音字时以实际唱音为准，不要输出汉字、罗马音或解释。"
        )
    else:
        user_prompt = "请仔细听这段日语歌声的实际发音，仅输出听到的平假名读音，不要输出汉字或解释。"
    return sys_prompt, user_prompt


def _move_inputs(batch: Any, torch_mod: Any, dev: str, dtype: Any) -> dict[str, Any]:
    moved: dict[str, Any] = {}
    for k, v in dict(batch).items():
        if isinstance(v, torch_mod.Tensor):
            if v.is_floating_point():
                moved[k] = v.to(device=dev, dtype=dtype)
            else:
                moved[k] = v.to(device=dev)
        else:
            moved[k] = v
    return moved


def _run_with_cpu_fallback(
    p: AsrPreset,
    entry: dict[str, Any],
    device: str,
    loader: Callable[[str, str], dict[str, Any]],
    call_fn: Callable[[dict[str, Any]], Any],
):
    torch_mod, _ = _import_ml()
    dev = entry["device"]
    with torch_mod.inference_mode():
        try:
            return call_fn(entry)
        except (RuntimeError, NotImplementedError):
            rocm = dev.startswith("cuda") and is_rocm(torch_mod)
            if dev != "mps" and not rocm:
                raise
            cpu_entry = loader(p.model_id, "cpu")
            with _LOCK:
                _ASR_CACHE[(p.engine, p.model_id, resolve_device(device))] = cpu_entry
                _ASR_CACHE[(p.engine, p.model_id, dev)] = cpu_entry
            return call_fn(cpu_entry)


def _prep_slice(audio_16k: np.ndarray, *, min_s: float = MIN_SLICE_SECONDS) -> Optional[np.ndarray]:
    x = np.asarray(audio_16k, dtype=np.float32)
    if x.ndim != 1:
        raise ValueError("transcribe_slice() 需要单声道 16 kHz 音频")
    if x.size < int(MIN_SLICE_SECONDS * 16000) or _rms_db(x) < SILENCE_RMS_DB:
        return None
    max_len = int(MAX_SLICE_SECONDS * 16000)
    if x.size > max_len:
        x = x[:max_len]
    peak = float(np.max(np.abs(x))) if x.size else 0.0
    if peak > 1.0:
        x = np.clip(x / peak, -1.0, 1.0).astype(np.float32)
    min_len = int(min_s * 16000)
    if x.size < min_len:
        x = np.pad(x, (0, min_len - x.size), mode="constant", constant_values=0.0).astype(np.float32)
    return x


def _transcribe_whisper(p: AsrPreset, x: np.ndarray, device: str, cancel: Optional[CancelToken]) -> str:
    entry = load_whisper_asr(p.model_id, device=device)
    _install_whisper_warning_filter()
    processor = entry["processor"]
    fe = getattr(processor, "feature_extractor", processor)
    try:
        feats = fe(x, sampling_rate=16000, return_tensors="pt", return_attention_mask=True)
    except TypeError:
        feats = fe(x, sampling_rate=16000, return_tensors="pt")
    input_features = feats.input_features
    attention_mask = getattr(feats, "attention_mask", None)
    gen_kwargs: dict[str, Any] = {
        "max_new_tokens": 128,
        "num_beams": 2,
        "no_repeat_ngram_size": 4,
        "condition_on_prev_tokens": False,
    }
    if getattr(getattr(entry["model"], "generation_config", None), "lang_to_id", None):
        gen_kwargs["language"] = "ja"
        gen_kwargs["task"] = "transcribe"
    if cancel is not None:
        cancel.check()

    def _run(cur: dict[str, Any]):
        kw = dict(gen_kwargs)
        if attention_mask is not None:
            kw["attention_mask"] = attention_mask.to(device=cur["device"])
        return cur["model"].generate(input_features.to(device=cur["device"], dtype=cur["dtype"]), **kw)

    ids = _run_with_cpu_fallback(p, entry, device, load_whisper_asr, _run)
    raw = processor.batch_decode(ids, skip_special_tokens=True)[0]
    return normalize_asr_to_hiragana(raw, p.output_script)


def _transcribe_qwen2_5_omni(
    p: AsrPreset,
    x: np.ndarray,
    device: str,
    lyric_text: str,
    cancel: Optional[CancelToken],
) -> str:
    entry = load_qwen2_5_omni(p.model_id, device=device)
    torch_mod, _ = _import_ml()
    processor = entry["processor"]
    sys_prompt, user_prompt = _build_qwen2_5_omni_prompt(lyric_text)
    conversations = [
        {"role": "system", "content": [{"type": "text", "text": sys_prompt}]},
        {"role": "user", "content": [{"type": "audio", "audio": x}, {"type": "text", "text": user_prompt}]},
    ]
    text_prompt = processor.apply_chat_template(conversations, add_generation_prompt=True, tokenize=False)
    inputs = processor(text=[text_prompt], audio=[x], padding=True, return_tensors="pt")
    input_len = int(inputs["input_ids"].shape[1])
    tok = processor.tokenizer
    if cancel is not None:
        cancel.check()

    def _run(cur: dict[str, Any]):
        moved = _move_inputs(inputs, torch_mod, cur["device"], cur["dtype"])
        return cur["model"].generate(
            **moved,
            max_new_tokens=160,
            do_sample=False,
            eos_token_id=tok.eos_token_id,
            pad_token_id=tok.pad_token_id,
        )

    out_ids = _run_with_cpu_fallback(p, entry, device, load_qwen2_5_omni, _run)
    seqs = getattr(out_ids, "sequences", out_ids)
    raw = processor.batch_decode(seqs[:, input_len:], skip_special_tokens=True, clean_up_tokenization_spaces=False)[0]
    return normalize_asr_to_hiragana(raw, "mixed")


def _transcribe_qwen3_asr(p: AsrPreset, x: np.ndarray, device: str, cancel: Optional[CancelToken]) -> str:
    entry = load_qwen3_asr(p.model_id, device=device)
    torch_mod, _ = _import_ml()
    processor = entry["processor"]
    msgs = [
        {"role": "system", "content": ""},
        {"role": "user", "content": [{"type": "audio", "audio": ""}]},
    ]
    prompt = processor.apply_chat_template(msgs, add_generation_prompt=True, tokenize=False) + "language Japanese<asr_text>"
    inputs = processor(text=[prompt], audio=[x], return_tensors="pt", padding=True)
    input_len = int(inputs["input_ids"].shape[1])
    if cancel is not None:
        cancel.check()

    def _run(cur: dict[str, Any]):
        moved = _move_inputs(inputs, torch_mod, cur["device"], cur["dtype"])
        return cur["model"].generate(**moved, max_new_tokens=160)

    out_ids = _run_with_cpu_fallback(p, entry, device, load_qwen3_asr, _run)
    seqs = getattr(out_ids, "sequences", out_ids)
    raw = processor.batch_decode(seqs[:, input_len:], skip_special_tokens=True, clean_up_tokenization_spaces=False)[0]
    return normalize_asr_to_hiragana(_parse_qwen3_asr_output(raw), "mixed")


def transcribe_slice(
    audio_16k: np.ndarray,
    *,
    preset: str = DEFAULT_ASR_PRESET,
    device: str = "auto",
    lyric_text: str = "",
    cancel: Optional[CancelToken] = None,
) -> str:
    """Transcribe a 16 kHz mono audio slice to normalized hiragana."""
    if cancel is not None:
        cancel.check()
    p = get_preset(preset)
    if p.engine == "mms_dict":
        raise ValueError("mms-dict 预设无需调用神经 ASR 模型")
    min_s = 0.5 if p.engine == "qwen3_asr" else MIN_SLICE_SECONDS
    x = _prep_slice(audio_16k, min_s=min_s)
    if x is None:
        return ""
    if p.engine == "whisper":
        return _transcribe_whisper(p, x, device, cancel)
    if p.engine == "qwen2_5_omni":
        return _transcribe_qwen2_5_omni(p, x, device, lyric_text, cancel)
    if p.engine == "qwen3_asr":
        return _transcribe_qwen3_asr(p, x, device, cancel)
    raise ValueError(f"不支持的 ASR 引擎：{p.engine}")


def info_hint() -> str:
    return ML_HINT
