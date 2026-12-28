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
import stat
import struct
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
from .hf_sources import SOURCE_LABELS, validate_custom_endpoint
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

    Returns ``None`` if ``model_id`` is already an absolute local directory/file path.
    """
    p = Path(model_id).expanduser()
    if p.is_absolute():
        try:
            if p.exists():
                return None
        except OSError:
            return None
    d = store.models_dir("asr")
    name = _repo_folder_name(model_id)
    if not (d / name).exists():
        hf_home = Path(os.environ.get("HF_HOME", Path.home() / ".cache" / "huggingface"))
        src = Path(os.environ.get("HF_HUB_CACHE", hf_home / "hub")) / name
        if src.is_dir():
            tmp = d / (name + ".part")
            try:
                _rmtree_force(tmp)
                shutil.copytree(src, tmp, symlinks=os.name != "nt")
                os.replace(tmp, d / name)
            except OSError:
                _rmtree_force(tmp)
    return d


_LFS_POINTER_PREFIX = b"version https://git-lfs.github.com/spec/"
_ARCHIVE_SUFFIXES = (".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz")
_DRIVE_REL_RE = re.compile(r"^[A-Za-z]:(?![\\/])")


def _strip_path_quotes(raw: str) -> str:
    s = (raw or "").strip()
    while len(s) >= 2 and ((s[0] == '"' and s[-1] == '"') or (s[0] == "'" and s[-1] == "'")):
        s = s[1:-1].strip()
    return s


def validate_local_dir_path(raw: str | Path) -> tuple[Optional[Path], Optional[str]]:
    """Validate user-supplied local model path (reject empty, UNC, drive-relative, non-absolute)."""
    s = _strip_path_quotes(str(raw or ""))
    if not s:
        return None, "请先选择或输入本地模型文件夹路径"
    if "\x00" in s:
        return None, "路径包含非法字符"
    if s.startswith(("\\\\", "//")):
        return None, "不支持网络共享路径（UNC 路径），请使用本机磁盘目录"
    if _DRIVE_REL_RE.match(s):
        return None, "本地模型目录必须是完整的绝对路径（例如 C:\\models\\...）"
    p = Path(s).expanduser()
    if not p.is_absolute():
        return None, "本地模型目录必须是绝对路径"
    return p, None


def _is_safe_shard_name(shard: str) -> bool:
    if not isinstance(shard, str) or not shard or "\x00" in shard:
        return False
    if "/" in shard or "\\" in shard or ":" in shard or shard in (".", ".."):
        return False
    p = Path(shard)
    return p.name == shard and not p.is_absolute() and ".." not in p.parts


def _allowed_symlink_roots(resolved: Path) -> tuple[Path, ...]:
    res = resolved.resolve()
    if res.parent.name == "snapshots" and (res.parent.parent / "blobs").is_dir():
        return (res, (res.parent.parent / "blobs").resolve())
    return (res,)


def _is_contained_path(path: Path, allowed_roots: tuple[Path, ...]) -> bool:
    try:
        real = path.resolve(strict=True)
        return any(real.is_relative_to(root) for root in allowed_roots)
    except (OSError, RuntimeError):
        return False


def _rmtree_force(path: Path) -> None:
    if not path.exists() and not path.is_symlink():
        return

    def _on_err(func, p, _exc):
        try:
            parent = os.path.dirname(p)
            if parent:
                os.chmod(parent, stat.S_IRWXU)
        except OSError:
            pass
        try:
            os.chmod(p, stat.S_IRWXU)
        except OSError:
            pass
        try:
            func(p)
        except OSError:
            pass

    try:
        if sys.version_info >= (3, 12):
            shutil.rmtree(path, onexc=_on_err)
        else:
            shutil.rmtree(path, onerror=_on_err)
    except OSError:
        pass


def cleanup_stale_import_dirs(max_age_s: float = 3600.0) -> None:
    """Remove leftover ``.<preset>.part-*`` or old ``.bak-*`` directories from interrupted imports."""
    try:
        root = store.models_dir("asr")
        if not root.is_dir():
            return
        now = time.time()
        for entry in root.iterdir():
            if not entry.is_dir():
                continue
            name = entry.name
            is_part = ".part-" in name and name.startswith(".")
            is_bak = ".bak-" in name and name.startswith(".")
            if not (is_part or is_bak):
                continue
            if max_age_s <= 0 and is_part:
                _rmtree_force(entry)
            elif max_age_s > 0:
                try:
                    if now - entry.stat().st_mtime >= max_age_s:
                        _rmtree_force(entry)
                except OSError:
                    pass
    except OSError:
        pass


def _is_git_lfs_pointer(path: Path) -> bool:
    try:
        with open(path, "rb") as f:
            head = f.read(64)
        return head.startswith(_LFS_POINTER_PREFIX)
    except OSError:
        return False


def _validate_safetensors_file(path: Path) -> Optional[str]:
    if _is_git_lfs_pointer(path):
        return f"权重文件 {path.name} 是 Git LFS 指针占位文件（未实际下载二进制权重），请使用 git lfs pull 或重新下载完整模型"
    try:
        size = path.stat().st_size
    except OSError as exc:
        return f"无法读取权重文件 {path.name}：{exc}"
    if size <= 0:
        return f"权重文件 {path.name} 为空（0 字节），文件可能损坏或复制不完整"
    if size < 8:
        return f"权重文件 {path.name} 大小异常（{size} 字节），文件已截断或损坏"
    try:
        with open(path, "rb") as f:
            hdr_len = struct.unpack("<Q", f.read(8))[0]
            if hdr_len <= 0 or hdr_len > 100 * 1024 * 1024 or 8 + hdr_len > size:
                return f"权重文件 {path.name} 文件头长度异常，文件可能已损坏或未完整复制"
            meta = json.loads(f.read(hdr_len).decode("utf-8"))
    except (OSError, ValueError, UnicodeDecodeError, struct.error):
        return f"权重文件 {path.name} 元数据损坏或格式无效"
    if not isinstance(meta, dict):
        return f"权重文件 {path.name} 元数据格式无效"
    max_end = 0
    for k, info in meta.items():
        if k == "__metadata__" or not isinstance(info, dict):
            continue
        offsets = info.get("data_offsets")
        if not isinstance(offsets, list) or len(offsets) != 2:
            return f"权重文件 {path.name} 张量索引格式无效"
        s0, s1 = offsets
        if not isinstance(s0, int) or not isinstance(s1, int) or s0 < 0 or s1 < s0:
            return f"权重文件 {path.name} 张量偏移量异常"
        if s1 > max_end:
            max_end = s1
    if 8 + hdr_len + max_end > size:
        return f"权重文件 {path.name} 数据不完整（文件被截断），请重新拷贝或下载"
    return None


def _validate_pytorch_bin_file(path: Path) -> Optional[str]:
    if _is_git_lfs_pointer(path):
        return f"权重文件 {path.name} 是 Git LFS 指针占位文件（未实际下载二进制权重）"
    try:
        size = path.stat().st_size
    except OSError as exc:
        return f"无法读取权重文件 {path.name}：{exc}"
    if size <= 0:
        return f"权重文件 {path.name} 为空（0 字节），文件可能损坏或复制不完整"
    try:
        with open(path, "rb") as f:
            magic = f.read(4)
    except OSError as exc:
        return f"无法读取权重文件 {path.name}：{exc}"
    if not (magic.startswith(b"PK") or magic[:1] == b"\x80"):
        return f"权重文件 {path.name} 不是有效的 PyTorch 权重文件"
    return None


def _weight_file_usable(path: Path) -> bool:
    try:
        return path.is_file() and path.stat().st_size > 0 and not _is_git_lfs_pointer(path)
    except OSError:
        return False


def _snapshot_has_weights(snap: Path) -> bool:
    try:
        if not snap.is_dir() or not (snap / "config.json").is_file():
            return False
        if not ((snap / "tokenizer.json").is_file() or (snap / "vocab.json").is_file()):
            return False
        if not ((snap / "preprocessor_config.json").is_file() or (snap / "processor_config.json").is_file()):
            return False
        allowed = _allowed_symlink_roots(snap)
        for single in ("model.safetensors", "pytorch_model.bin"):
            wf = snap / single
            if _weight_file_usable(wf) and _is_contained_path(wf, allowed):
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
            if not shards or any(not _is_safe_shard_name(shard) for shard in shards):
                return False
            return all(_weight_file_usable(snap / shard) and _is_contained_path(snap / shard, allowed) for shard in shards)
    except OSError:
        return False
    return False


def _detect_preset_from_config(cfg: dict[str, Any]) -> tuple[Optional[str], Optional[str]]:
    """Return ``(detected_asr_preset, detected_other_kind)`` from a parsed ``config.json``."""
    model_type = str(cfg.get("model_type") or "").strip().lower()
    archs = {str(a) for a in (cfg.get("architectures") or []) if a}
    thinker = cfg.get("thinker_config") if isinstance(cfg.get("thinker_config"), dict) else {}
    thinker_type = str(thinker.get("model_type") or "").strip().lower()

    if model_type == "qwen3_asr" or "Qwen3ASRForConditionalGeneration" in archs:
        return "qwen3-asr", None
    if (
        model_type == "qwen2_5_omni"
        or thinker_type == "qwen2_5_omni_thinker"
        or bool(archs & {"Qwen2_5OmniForConditionalGeneration", "Qwen2_5OmniThinkerForConditionalGeneration"})
    ):
        return "qwen2.5-omni", None
    if model_type == "whisper" or "WhisperForConditionalGeneration" in archs:
        return "kana-whisper", None
    if model_type == "wav2vec2" or "Wav2Vec2ForCTC" in archs:
        return None, "wav2vec2"
    return None, (model_type or (sorted(archs)[0] if archs else None))


def _config_compatible_with_preset(snap: Path, preset_name: str) -> bool:
    try:
        cfg = json.loads((snap / "config.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(cfg, dict):
        return False
    detected, _other = _detect_preset_from_config(cfg)
    return detected == preset_name


def _linked_paths_map() -> dict[str, str]:
    try:
        from .. import settings as app_settings

        return dict(app_settings.load().simple.asr_local_paths)
    except Exception:
        return {}


def _resolve_candidate_dir(root: Path) -> Optional[Path]:
    """Resolve user-selected directory (including HF repo/snapshots or single wrapper folder) to config dir."""
    try:
        if (root / "config.json").is_file():
            return root
        snaps = root / "snapshots"
        if snaps.is_dir():
            cands = []
            for c in snaps.iterdir():
                try:
                    if c.is_dir() and (c / "config.json").is_file():
                        cands.append(c)
                except OSError:
                    continue
            if cands:
                cands.sort(key=lambda x: x.stat().st_mtime, reverse=True)
                return cands[0]
        if root.is_dir():
            cands = []
            for c in root.iterdir():
                try:
                    if c.is_dir() and not c.name.startswith(".") and (c / "config.json").is_file():
                        cands.append(c)
                except OSError:
                    continue
            if len(cands) == 1:
                return cands[0]
    except OSError:
        return None
    return None


def _evict_asr_cache(model_id: str) -> None:
    with _LOCK:
        for k in [k for k in _ASR_CACHE if k[1] == model_id]:
            _ASR_CACHE.pop(k, None)


def find_local_snapshot_with_source(model_id: str) -> tuple[Optional[Path], Optional[str]]:
    p = Path(model_id).expanduser()
    if p.is_absolute():
        try:
            if p.is_dir():
                return (p, "local") if _snapshot_has_weights(p) else (None, None)
        except OSError:
            return None, None

    preset = next((pr for pr in ASR_PRESETS if pr.model_id == model_id), None)
    linked_missing = False
    if preset is not None:
        linked_raw = _linked_paths_map().get(preset.name)
        if linked_raw:
            lp, path_err = validate_local_dir_path(linked_raw)
            if lp is not None and path_err is None:
                try:
                    resolved = _resolve_candidate_dir(lp) if lp.is_dir() else None
                    if resolved is not None and _snapshot_has_weights(resolved) and _config_compatible_with_preset(resolved, preset.name):
                        return resolved, "linked"
                except OSError:
                    pass
            linked_missing = True

    d = store.models_dir("asr")
    if preset is not None:
        short_name = model_id.rsplit("/", 1)[-1] if "/" in model_id else model_id
        for flat_name in (preset.name, short_name):
            cand_root = d / flat_name
            try:
                if cand_root.is_dir():
                    resolved = _resolve_candidate_dir(cand_root)
                    if resolved is not None and _snapshot_has_weights(resolved) and _config_compatible_with_preset(resolved, preset.name):
                        return resolved, "local"
            except OSError:
                continue

    repo = _repo_folder_name(model_id)
    hf_home = Path(os.environ.get("HF_HOME", Path.home() / ".cache" / "huggingface"))
    hf_hub = Path(os.environ.get("HF_HUB_CACHE", hf_home / "hub"))
    for snaps in (d / repo / "snapshots", hf_hub / repo / "snapshots"):
        try:
            if not snaps.is_dir():
                continue
            for cand in sorted(snaps.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True):
                if _snapshot_has_weights(cand):
                    return cand, "hf_cache"
        except OSError:
            continue

    if "/" in model_id:
        org, repo_name = model_id.split("/", 1)
        ms_home = Path.home() / ".cache" / "modelscope" / "hub"
        for ms_dir in (ms_home / "models" / org / repo_name, ms_home / org / repo_name):
            try:
                if ms_dir.is_dir() and _snapshot_has_weights(ms_dir):
                    return ms_dir, "modelscope_cache"
            except OSError:
                continue
    return None, ("linked_missing" if linked_missing else None)


def find_local_snapshot(model_id: str) -> Optional[Path]:
    snap, _kind = find_local_snapshot_with_source(model_id)
    return snap


def is_preset_downloaded(name: str) -> bool:
    preset = get_preset(name)
    if not preset.requires_download:
        return True
    return find_local_snapshot(preset.model_id) is not None


def preset_dicts() -> list[dict[str, Any]]:
    models_root = store.models_dir("asr")
    linked = _linked_paths_map()
    out = []
    for p in ASR_PRESETS:
        snap, src_kind = find_local_snapshot_with_source(p.model_id) if p.requires_download else (None, "bundled")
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
            "models_dir": str(models_root),
            "manual_dir": str(models_root / p.name),
            "linked_path": linked.get(p.name),
            "source_kind": "bundled" if not p.requires_download else src_kind,
            "notes": p.notes,
        })
    return out


_DOWNLOAD_NETWORK_MARKERS = (
    "localentrynotfounderror", "connectionerror", "connecttimeout", "readtimeout",
    "timeout", "maxretryerror", "proxyerror", "sslerror", "newconnectionerror",
    "name or service not known", "getaddrinfo failed", "failed to resolve",
)


def _download_failure_message(model_id: str, detail: str) -> str:
    low = detail.lower()
    if any(marker in low for marker in _DOWNLOAD_NETWORK_MARKERS):
        original = detail if len(detail) <= 240 else detail[:240] + "…"
        return (
            f"下载 {model_id} 失败：无法连接 Hugging Face。请检查网络或开启系统代理（如 Clash / Mihomo）后重试；"
            f"也可以在启动 MiliKara 前设置 HTTPS_PROXY 或 HF_ENDPOINT 环境变量。原始错误：{original}"
        )
    return f"下载 {model_id} 失败：{detail}"


def _dry_run_load_config_and_processor(resolved: Path, preset_name: str) -> None:
    """Lightweight offline deserialization check of config & processor (no weight loading)."""
    _, transformers = _import_ml()
    if preset_name == "qwen3-asr":
        from . import qwen3_asr_backend

        qwen3_asr_backend.ensure_registered()
        transformers.AutoConfig.from_pretrained(str(resolved), local_files_only=True)
        try:
            transformers.AutoProcessor.from_pretrained(str(resolved), fix_mistral_regex=True, local_files_only=True)
        except TypeError:
            transformers.AutoProcessor.from_pretrained(str(resolved), local_files_only=True)
    elif preset_name == "qwen2.5-omni":
        transformers.AutoConfig.from_pretrained(str(resolved), local_files_only=True)
        transformers.Qwen2_5OmniProcessor.from_pretrained(str(resolved), local_files_only=True)
    else:
        transformers.AutoConfig.from_pretrained(str(resolved), local_files_only=True)
        transformers.AutoProcessor.from_pretrained(str(resolved), local_files_only=True)


def _collect_filenames_bounded(root: Path, *, max_depth: int = 3, max_entries: int = 5000) -> list[str]:
    """Bounded ``os.walk(followlinks=False)`` for Layer 1 format diagnosis without hanging on huge trees."""
    names: list[str] = []
    seen = 0
    root_depth = len(root.parts)

    def _on_err(_err: OSError) -> None:
        return None

    for dirpath, dirnames, filenames in os.walk(root, followlinks=False, onerror=_on_err):
        cur = Path(dirpath)
        depth = len(cur.parts) - root_depth
        pruned: list[str] = []
        for dn in dirnames:
            seen += 1
            if seen > max_entries:
                break
            if dn in (".git", ".locks"):
                continue
            if depth < max_depth:
                try:
                    if not (cur / dn).is_symlink():
                        pruned.append(dn)
                except OSError:
                    pass
        dirnames[:] = pruned
        for fn in filenames:
            seen += 1
            names.append(fn.lower())
            if seen > max_entries:
                return names
        if seen > max_entries:
            return names
    return names


def inspect_local_model(path: str | Path, expected_preset: str) -> dict[str, Any]:
    """4-layer validation of a user-provided local ASR model directory."""
    canon = normalize_preset_name(expected_preset)
    preset = get_preset(canon)
    if not preset.requires_download:
        raise ValueError(f"{preset.label} 为内置模型，无需导入")

    def _fail(msg: str, *, detected: Optional[str] = None, resolved: Optional[Path] = None) -> dict[str, Any]:
        return {
            "valid": False,
            "preset": preset.name,
            "detected_preset": detected,
            "resolved_path": str(resolved) if resolved else None,
            "link_target": None,
            "file_count": 0,
            "total_bytes": 0,
            "warnings": [],
            "error": msg,
        }

    p, path_err = validate_local_dir_path(path)
    if path_err or p is None:
        return _fail(path_err or "本地模型目录无效")
    try:
        if not p.exists():
            return _fail(f"找不到路径：{p}")
        if p.is_file():
            if p.name.lower().endswith(_ARCHIVE_SUFFIXES):
                return _fail("请先将压缩包解压后再选择解压后的文件夹")
            return _fail("请选择模型所在的文件夹，而不是单个文件")
        resolved = _resolve_candidate_dir(p)
    except PermissionError:
        return _fail("无权限访问所选目录（macOS 请在“系统设置 → 隐私与安全性”中授予访问权限，Windows 请检查受控文件夹访问设置）")
    except OSError as exc:
        return _fail(f"无法访问所选目录：{exc}")

    # Layer 1: Locate config.json or diagnose unsupported formats (bounded walk, followlinks=False)
    if resolved is None:
        try:
            all_names = _collect_filenames_bounded(p)
        except PermissionError:
            return _fail("无权限访问所选目录（macOS 请在“系统设置 → 隐私与安全性”中授予访问权限，Windows 请检查受控文件夹访问设置）")
        except OSError as exc:
            return _fail(f"无法读取所选目录：{exc}")
        if any(n.endswith(".gguf") for n in all_names):
            return _fail("检测到 GGUF 格式模型，本项目听音识别仅支持 Hugging Face Transformers 格式目录")
        if "model.bin" in all_names and any(n.startswith("vocabulary") for n in all_names):
            return _fail("检测到 faster-whisper (CTranslate2) 格式，请提供 Hugging Face Transformers 格式的完整目录")
        if any(n.endswith(".ckpt") for n in all_names):
            return _fail("检测到人声分离等非语音识别权重文件（.ckpt），本项目语音识别仅支持 Hugging Face Transformers 格式目录")
        if any(n.endswith(".onnx") for n in all_names):
            return _fail("检测到 ONNX 格式权重文件（.onnx），本项目语音识别仅支持 Hugging Face Transformers 格式目录")
        if any(n.endswith(_ARCHIVE_SUFFIXES) for n in all_names):
            return _fail("目录内是未解压的压缩包，请先解压后再选择模型文件夹")
        return _fail("所选目录中未找到 config.json，请确认选择了包含模型文件的完整目录")

    # Layer 2: Architecture fingerprint & preset match
    try:
        cfg = json.loads((resolved / "config.json").read_text(encoding="utf-8"))
    except PermissionError:
        return _fail("无权限读取模型配置文件（config.json）", resolved=resolved)
    except (OSError, ValueError) as exc:
        return _fail(f"config.json 无法解析为有效 JSON：{exc}", resolved=resolved)
    if not isinstance(cfg, dict):
        return _fail("config.json 格式无效", resolved=resolved)

    detected, other_kind = _detect_preset_from_config(cfg)
    if other_kind == "wav2vec2":
        return _fail("这是内置对齐模型（Wav2Vec2 CTC），不需要导入为语音识别（ASR）模型", resolved=resolved)
    if detected is None:
        kind_hint = other_kind or "未知"
        return _fail(
            f"不支持的模型架构（{kind_hint}），本项目仅支持 Kana Whisper、Qwen2.5-Omni 3B 和 Qwen3-ASR 1.7B",
            resolved=resolved,
        )
    if detected != preset.name:
        det_label = get_preset(detected).label
        return _fail(
            f"检测到这是「{det_label}」模型，与当前选择的「{preset.label}」不匹配，请先切换到对应模型后再导入",
            detected=detected,
            resolved=resolved,
        )

    if detected == "qwen3-asr":
        thinker = cfg.get("thinker_config")
        if not isinstance(thinker, dict) or not isinstance(thinker.get("audio_config"), dict) or not isinstance(thinker.get("text_config"), dict):
            return _fail("Qwen3-ASR 的 config.json 缺少 thinker_config 音频/文本结构配置", detected=detected, resolved=resolved)

    warnings: list[str] = []
    if cfg.get("auto_map"):
        warnings.append("该模型配置包含自定义代码映射（auto_map），出于安全考虑本项目不会执行其中的自定义代码，仅使用内置架构加载。")
    if detected == "kana-whisper":
        is_exact_kana_shape = (
            cfg.get("d_model") == 1280
            and cfg.get("encoder_layers") == 32
            and cfg.get("decoder_layers") == 4
            and cfg.get("num_mel_bins") == 128
        )
        name_hint = str(cfg.get("_name_or_path") or "").lower()
        looks_other_whisper = bool(name_hint) and "whisper" in name_hint and "kana-whisper" not in name_hint
        if not is_exact_kana_shape or looks_other_whisper:
            warnings.append(
                "检测到其他规格的 Whisper 模型（非原版 sbintuitions/kana-whisper），仍允许导入使用，但日语假名直出准确率可能有所差异。"
            )

    # Layer 3: Weights completeness, path safety, symlink containment & integrity
    allowed_roots = _allowed_symlink_roots(resolved)
    incompletes: list[str] = []
    for dirpath, dirnames, filenames in os.walk(resolved, followlinks=False):
        dirnames[:] = [dn for dn in dirnames if dn not in (".git", ".locks") and not (Path(dirpath) / dn).is_symlink()]
        for fn in filenames:
            if fn.endswith(".incomplete"):
                incompletes.append(fn)
                break
        if incompletes:
            break
    if not incompletes and resolved.parent.name == "snapshots":
        blobs_dir = resolved.parent.parent / "blobs"
        try:
            if blobs_dir.is_dir():
                for bf in blobs_dir.iterdir():
                    if bf.name.endswith(".incomplete") and bf.is_file():
                        incompletes.append(bf.name)
                        break
        except OSError:
            pass
    if incompletes:
        return _fail(f"目录中存在未下载完成的临时文件（{incompletes[0]}），请重新获取完整模型", detected=detected, resolved=resolved)

    weight_files: list[Path] = []
    single_st = resolved / "model.safetensors"
    single_bin = resolved / "pytorch_model.bin"
    if single_st.is_file():
        if not _is_contained_path(single_st, allowed_roots):
            return _fail("权重文件 model.safetensors 的符号链接指向模型目录之外或无效", detected=detected, resolved=resolved)
        weight_files = [single_st]
    elif single_bin.is_file():
        if not _is_contained_path(single_bin, allowed_roots):
            return _fail("权重文件 pytorch_model.bin 的符号链接指向模型目录之外或无效", detected=detected, resolved=resolved)
        weight_files = [single_bin]
    else:
        found_index = False
        for index_name in ("model.safetensors.index.json", "pytorch_model.bin.index.json"):
            idx_path = resolved / index_name
            if not idx_path.is_file():
                continue
            found_index = True
            try:
                idx_data = json.loads(idx_path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                return _fail(f"分片索引 {index_name} 损坏：{exc}", detected=detected, resolved=resolved)
            wmap = idx_data.get("weight_map")
            if not isinstance(wmap, dict) or not wmap:
                return _fail(f"分片索引 {index_name} 缺少有效的 weight_map", detected=detected, resolved=resolved)
            shards = sorted({str(v) for v in wmap.values() if v})
            unsafe = [s for s in shards if not _is_safe_shard_name(s)]
            if unsafe:
                return _fail(f"分片索引包含非法文件名（{unsafe[0]}）", detected=detected, resolved=resolved)
            missing = [s for s in shards if not (resolved / s).is_file()]
            if missing:
                return _fail(
                    f"模型权重分片不完整，缺少 {len(missing)} 个文件（例如 {missing[0]}）",
                    detected=detected,
                    resolved=resolved,
                )
            for s in shards:
                sp = resolved / s
                if not _is_contained_path(sp, allowed_roots):
                    return _fail(f"分片文件 {s} 的符号链接指向模型目录之外或无效", detected=detected, resolved=resolved)
            weight_files = [resolved / s for s in shards]
            break
        if not found_index:
            return _fail(
                "未找到模型权重文件（需要 model.safetensors、pytorch_model.bin 或完整的分片文件）",
                detected=detected,
                resolved=resolved,
            )

    for wf in weight_files:
        err = _validate_safetensors_file(wf) if wf.name.endswith(".safetensors") else _validate_pytorch_bin_file(wf)
        if err:
            return _fail(err, detected=detected, resolved=resolved)
    if weight_files and all(wf.name.endswith(".bin") for wf in weight_files):
        warnings.append("该模型使用 PyTorch .bin（pickle）格式权重而非 .safetensors，请仅导入来自可信来源的模型目录。")

    # Layer 4: Tokenizer + processor files + lightweight transformers check
    tok_candidates = [resolved / "tokenizer.json", resolved / "vocab.json"]
    existing_tok = [tp for tp in tok_candidates if tp.is_file()]
    if not existing_tok:
        return _fail("缺少分词器文件（tokenizer.json 或 vocab.json）", detected=detected, resolved=resolved)
    for tp in existing_tok:
        try:
            if not isinstance(json.loads(tp.read_text(encoding="utf-8")), dict):
                return _fail(f"分词器文件 {tp.name} 格式无效", detected=detected, resolved=resolved)
        except (OSError, ValueError) as exc:
            return _fail(f"分词器文件 {tp.name} 损坏：{exc}", detected=detected, resolved=resolved)
    if detected == "qwen3-asr" and not ((resolved / "tokenizer.json").is_file() or (resolved / "merges.txt").is_file()):
        return _fail("Qwen3-ASR 缺少分词器文件（merges.txt 或 tokenizer.json）", detected=detected, resolved=resolved)

    proc_candidates = [resolved / "preprocessor_config.json", resolved / "processor_config.json"]
    existing_proc = [pp for pp in proc_candidates if pp.is_file()]
    if not existing_proc:
        return _fail("缺少音频预处理器配置（preprocessor_config.json 或 processor_config.json）", detected=detected, resolved=resolved)
    for pp in existing_proc:
        try:
            if not isinstance(json.loads(pp.read_text(encoding="utf-8")), dict):
                return _fail(f"配置文件 {pp.name} 格式无效", detected=detected, resolved=resolved)
        except (OSError, ValueError) as exc:
            return _fail(f"配置文件 {pp.name} 损坏：{exc}", detected=detected, resolved=resolved)

    try:
        _dry_run_load_config_and_processor(resolved, detected)
    except RuntimeError as exc:
        if isinstance(exc.__cause__, ImportError) or "torch 和 transformers" in str(exc):
            warnings.append("当前环境未安装 torch/transformers，已跳过模型深度预加载检查（目录结构与权重完整性已通过）")
        else:
            return _fail(f"模型配置或分词器校验失败：{exc}", detected=detected, resolved=resolved)
    except Exception as exc:
        return _fail(f"模型配置或分词器校验失败：{exc}", detected=detected, resolved=resolved)

    file_count = 0
    total_bytes = 0
    skipped_ext_links = 0
    for dirpath, dirnames, filenames in os.walk(resolved, followlinks=False):
        cur = Path(dirpath)
        dirnames[:] = [
            dn for dn in sorted(dirnames)
            if dn not in (".git", ".locks") and not (cur / dn).is_symlink()
        ]
        for fn in sorted(filenames):
            fp = cur / fn
            try:
                if fp.is_symlink() and not _is_contained_path(fp, allowed_roots):
                    skipped_ext_links += 1
                    continue
                if fp.is_file():
                    file_count += 1
                    total_bytes += fp.resolve(strict=True).stat().st_size
            except OSError:
                continue
    if skipped_ext_links > 0:
        warnings.append(f"目录中存在 {skipped_ext_links} 个指向外部路径的符号链接，导入复制时将自动跳过")

    link_target = (
        resolved.parent.parent.resolve()
        if resolved.parent.name == "snapshots" and resolved.parent.parent.name.startswith("models--")
        else resolved.resolve()
    )
    return {
        "valid": True,
        "preset": preset.name,
        "detected_preset": detected,
        "resolved_path": str(resolved),
        "link_target": str(link_target),
        "file_count": file_count,
        "total_bytes": total_bytes,
        "warnings": warnings,
        "error": None,
    }


def _copy_file_chunked(src: Path, dst: Path, cancel: Optional[CancelToken], on_bytes: Callable[[int], None]) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    with open(src, "rb") as rf, open(dst, "wb") as wf:
        while True:
            if cancel is not None:
                cancel.check()
            buf = rf.read(4 * 1024 * 1024)
            if not buf:
                break
            wf.write(buf)
            on_bytes(len(buf))
    try:
        st = os.stat(src, follow_symlinks=True)
        os.utime(dst, ns=(st.st_atime_ns, st.st_mtime_ns))
    except OSError:
        pass


def _paths_same_or_nested(a: Path, b: Path) -> tuple[bool, bool]:
    """Return ``(is_same, is_nested)`` handling case-insensitive filesystems via ``samefile``."""
    try:
        if a.exists() and b.exists() and os.path.samefile(a, b):
            return True, False
    except OSError:
        pass
    if a == b:
        return True, False
    if a.is_relative_to(b) or b.is_relative_to(a):
        return False, True
    if a.exists() and b.exists():
        try:
            for parent in a.parents:
                if os.path.samefile(parent, b):
                    return False, True
            for parent in b.parents:
                if os.path.samefile(parent, a):
                    return False, True
        except OSError:
            pass
    return False, False


def import_local_model(
    preset_name: str,
    source_path: str | Path,
    *,
    mode: str = "copy",
    cancel: Optional[CancelToken] = None,
    progress: Optional[Callable[[float, str], None]] = None,
    prevalidated: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Validate and import a local ASR model directory (default: copy into ``models/asr/<preset>/``)."""
    from .. import settings as app_settings

    if cancel is not None:
        cancel.check()
    prog = progress or (lambda f, m="": None)
    preset = get_preset(preset_name)
    if prevalidated is not None and prevalidated.get("valid") and prevalidated.get("preset") == preset.name and prevalidated.get("resolved_path"):
        chk_p, chk_err = validate_local_dir_path(prevalidated["resolved_path"])
        if chk_err or chk_p is None or not chk_p.is_dir():
            info = inspect_local_model(source_path, preset_name)
        else:
            info = prevalidated
    else:
        prog(0.02, "正在校验本地模型文件…")
        info = inspect_local_model(source_path, preset_name)
    if not info["valid"]:
        raise ValueError(info["error"] or "本地模型校验失败")

    resolved = Path(info["resolved_path"]).resolve()
    link_target = Path(info.get("link_target") or resolved).resolve()
    warnings = list(info["warnings"])

    if mode == "link":
        app_settings.update({"simple": {"asr_local_paths": {preset.name: str(link_target)}}})
        _evict_asr_cache(preset.model_id)
        prog(1.0, "已关联本地模型")
        return {
            "preset": preset.name,
            "mode": "link",
            "downloaded": True,
            "local_path": str(resolved),
            "warnings": warnings,
        }
    if mode != "copy":
        raise ValueError(f"不支持的导入模式：{mode}")

    models_root = store.models_dir("asr").resolve()
    dst = (models_root / preset.name).resolve()
    is_same, is_nested = _paths_same_or_nested(resolved, dst)
    if is_same:
        app_settings.update({"simple": {"asr_local_paths": {preset.name: ""}}})
        _evict_asr_cache(preset.model_id)
        prog(1.0, "模型已在目标目录中")
        return {
            "preset": preset.name,
            "mode": "copy",
            "downloaded": True,
            "local_path": str(dst),
            "warnings": warnings,
        }
    if is_nested:
        raise ValueError("源目录与目标模型目录存在包含关系，无法直接复制，请将模型放在独立文件夹后再导入")

    allowed_roots = _allowed_symlink_roots(resolved)
    files_to_copy: list[tuple[Path, Path, int]] = []
    total_bytes = 0
    for dirpath, dirnames, filenames in os.walk(resolved, followlinks=False):
        cur = Path(dirpath)
        dirnames[:] = [
            dn for dn in sorted(dirnames)
            if dn not in (".git", ".locks") and not (cur / dn).is_symlink()
        ]
        for fn in sorted(filenames):
            fp = cur / fn
            try:
                if fp.is_symlink() and not _is_contained_path(fp, allowed_roots):
                    continue
                if fp.is_file():
                    real_item = fp.resolve(strict=True)
                    sz = real_item.stat().st_size
                    files_to_copy.append((real_item, fp.relative_to(resolved), sz))
                    total_bytes += sz
            except OSError:
                continue

    needed_bytes = int(total_bytes * 1.05)
    try:
        free_bytes = shutil.disk_usage(models_root).free
    except OSError:
        free_bytes = needed_bytes
    if free_bytes < needed_bytes:
        raise ValueError(
            f"目标磁盘空间不足：导入需要约 {needed_bytes / 1e9:.2f} GB，当前可用 {free_bytes / 1e9:.2f} GB（请清理磁盘空间或改用“仅关联路径”）"
        )

    part = models_root / f".{preset.name}.part-{os.getpid()}-{int(time.monotonic() * 1000)}"
    backup: Optional[Path] = None
    copied_bytes = 0
    try:
        part.mkdir(parents=True, exist_ok=True)
        for src_file, rel_path, _sz in files_to_copy:
            if cancel is not None:
                cancel.check()

            def _bump(n: int) -> None:
                nonlocal copied_bytes
                copied_bytes += n
                frac = 0.05 + 0.90 * (copied_bytes / max(1, total_bytes))
                prog(frac, f"正在复制模型文件（{copied_bytes / 1e9:.2f} / {max(total_bytes, 1) / 1e9:.2f} GB）…")

            _copy_file_chunked(src_file, part / rel_path, cancel, _bump)

        if cancel is not None:
            cancel.check()
        prog(0.97, "正在完成模型目录替换…")
        if dst.exists():
            backup = models_root / f".{preset.name}.bak-{os.getpid()}-{int(time.monotonic() * 1000)}"
            os.replace(dst, backup)
        os.replace(part, dst)
        if backup is not None and backup.exists():
            _rmtree_force(backup)
            backup = None
    except Exception:
        _rmtree_force(part)
        if backup is not None and backup.exists() and not dst.exists():
            try:
                os.replace(backup, dst)
            except OSError:
                pass
        raise

    app_settings.update({"simple": {"asr_local_paths": {preset.name: ""}}})
    _evict_asr_cache(preset.model_id)
    prog(1.0, "本地模型导入完成")
    return {
        "preset": preset.name,
        "mode": "copy",
        "downloaded": True,
        "local_path": str(dst),
        "warnings": warnings,
    }


def download_preset(
    name: str,
    *,
    cancel: Optional[CancelToken] = None,
    progress: Optional[Callable[[float, str], None]] = None,
    source: Optional[str] = None,
    custom_endpoint: Optional[str] = None,
) -> dict[str, Any]:
    """Download a Whisper ASR preset into ``<models>/asr`` via a subprocess."""
    from .. import settings as app_settings

    if cancel is not None:
        cancel.check()
    preset = get_preset(name)
    prog = progress or (lambda f, m="": None)
    if not preset.requires_download:
        prog(1.0, "内置模型无需额外下载")
        return {"preset": preset.name, "downloaded": True, "local_path": None}
    existing, src_kind = find_local_snapshot_with_source(preset.model_id)
    if existing is not None:
        if src_kind == "hf_cache":
            asr_cache_dir(preset.model_id)
        prog(1.0, "模型已存在")
        return {"preset": preset.name, "downloaded": True, "local_path": str(find_local_snapshot(preset.model_id) or existing)}

    if cancel is not None:
        cancel.check()
    if source is None or custom_endpoint is None:
        s = app_settings.load().simple
        if source is None:
            source = s.asr_download_source
        if custom_endpoint is None:
            custom_endpoint = s.asr_custom_endpoint
    if source == "custom":
        custom_endpoint = validate_custom_endpoint(custom_endpoint or "")
        if not custom_endpoint:
            raise ValueError("选择自定义镜像时请填写镜像地址")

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
        "--source",
        source or "auto",
    ]
    if custom_endpoint:
        argv.extend(["--custom-endpoint", custom_endpoint])
    prog(0.05, f"正在准备下载 {preset.label}（{preset.size_hint}）…")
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
    status_lock = threading.Lock()
    status_state = {"msg": "", "source_label": ""}

    def reader() -> None:
        assert proc.stdout is not None
        for raw in proc.stdout:
            s = raw.strip()
            if not s:
                continue
            lines.append(s)
            try:
                obj = json.loads(s)
                ev = obj.get("event")
                with status_lock:
                    if ev == "error":
                        nonlocal last_err
                        last_err = str(obj.get("message") or "")
                    elif ev in ("status", "fallback") and obj.get("message"):
                        status_state["msg"] = str(obj["message"])
                    elif ev == "source":
                        lbl = str(obj.get("label") or SOURCE_LABELS.get(str(obj.get("source") or ""), ""))
                        status_state["source_label"] = lbl
                        status_state["msg"] = ""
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
            with status_lock:
                cur_msg = status_state["msg"]
                src_lbl = status_state["source_label"]
            if cur_msg:
                prog(frac, cur_msg)
            elif src_lbl:
                prog(frac, f"正在从 {src_lbl} 下载 {preset.label}（{preset.size_hint} · 已用 {int(elapsed)}s）")
            else:
                prog(frac, f"正在下载 {preset.label}（{preset.size_hint} · 已用 {int(elapsed)}s）")
        done = True
    finally:
        if not done or proc.poll() is None:
            kill_tree(proc)
            t.join(5)

    if proc.returncode != 0:
        detail = last_err or (lines[-1] if lines else f"退出码 {proc.returncode}")
        if detail.startswith("下载模型 "):
            raise RuntimeError(detail)
        raise RuntimeError(_download_failure_message(preset.model_id, detail))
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
    builder: Callable[[Any, Any, str, dict[str, Any], str], tuple[Any, Any, str, Any]],
    *,
    cancel: Optional[CancelToken] = None,
) -> dict[str, Any]:
    if cancel is not None:
        cancel.check()
    torch_mod, transformers = _import_ml()
    if engine == "whisper":
        _install_whisper_warning_filter()
    dev = resolve_device(device)
    key = (engine, model_id, dev)
    with _LOCK:
        if cancel is not None:
            cancel.check()
        if key in _ASR_CACHE:
            return _ASR_CACHE[key]

        asr_cache_dir(model_id)
        snap = find_local_snapshot(model_id)
        if snap is None:
            preset = next((p for p in ASR_PRESETS if p.model_id == model_id), None)
            if preset is not None:
                raise AsrModelNotDownloadedError(preset)
            raise RuntimeError(f"本地未找到模型 {model_id}")

        if cancel is not None:
            cancel.check()
        source = str(snap)
        kwargs: dict[str, Any] = {"local_files_only": True}
        model, processor, actual_dev, actual_dtype = builder(torch_mod, transformers, source, kwargs, dev)
        entry = {"model": model, "processor": processor, "device": actual_dev, "dtype": actual_dtype}
        _ASR_CACHE[(engine, model_id, actual_dev)] = entry
        _ASR_CACHE[key] = entry
        return entry


def load_whisper_asr(model_id: str, device: str = "auto", *, cancel: Optional[CancelToken] = None) -> dict[str, Any]:
    """Load a locally cached Whisper ASR model with ``local_files_only=True``.

    Never uses ``low_cpu_mem_usage=True`` or ``device_map`` so environments
    without ``accelerate`` (such as portable MiliKara builds) work reliably.
    """

    def _build(torch_mod, transformers, source, kwargs, dev):
        dtype = _whisper_dtype(torch_mod, dev)
        try:
            model = transformers.WhisperForConditionalGeneration.from_pretrained(source, **kwargs)
        except Exception:
            model = transformers.AutoModelForSpeechSeq2Seq.from_pretrained(source, **kwargs)
        processor = transformers.AutoProcessor.from_pretrained(source, **kwargs)
        actual_dev, actual_dtype = _move_model_with_fallback(model, torch_mod, dev, dtype)
        if getattr(model, "generation_config", None) is not None:
            model.generation_config.forced_decoder_ids = None
        return model, processor, actual_dev, actual_dtype

    return _load_cached_model("whisper", model_id, device, _build, cancel=cancel)


def load_qwen2_5_omni(model_id: str, device: str = "auto", *, cancel: Optional[CancelToken] = None) -> dict[str, Any]:
    """Load ``Qwen2.5-Omni`` Thinker-only offline without ``accelerate``."""

    def _build(torch_mod, transformers, source, kwargs, dev):
        dtype = _qwen_dtype(torch_mod, dev)
        model = transformers.Qwen2_5OmniThinkerForConditionalGeneration.from_pretrained(source, **kwargs)
        processor = transformers.Qwen2_5OmniProcessor.from_pretrained(source, **kwargs)
        actual_dev, actual_dtype = _move_model_with_fallback(model, torch_mod, dev, dtype)
        return model, processor, actual_dev, actual_dtype

    return _load_cached_model("qwen2_5_omni", model_id, device, _build, cancel=cancel)


def load_qwen3_asr(model_id: str, device: str = "auto", *, cancel: Optional[CancelToken] = None) -> dict[str, Any]:
    """Load ``Qwen3-ASR`` via the vendored Apache-2.0 backend without ``accelerate``."""

    def _build(torch_mod, transformers, source, kwargs, dev):
        from . import qwen3_asr_backend

        qwen3_asr_backend.ensure_registered()
        dtype = _qwen_dtype(torch_mod, dev)
        model = transformers.AutoModel.from_pretrained(source, **kwargs)
        try:
            processor = transformers.AutoProcessor.from_pretrained(source, fix_mistral_regex=True, **kwargs)
        except TypeError:
            processor = transformers.AutoProcessor.from_pretrained(source, **kwargs)
        actual_dev, actual_dtype = _move_model_with_fallback(model, torch_mod, dev, dtype)
        return model, processor, actual_dev, actual_dtype

    return _load_cached_model("qwen3_asr", model_id, device, _build, cancel=cancel)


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
    *,
    cancel: Optional[CancelToken] = None,
):
    torch_mod, _ = _import_ml()
    dev = entry["device"]
    with torch_mod.inference_mode():
        try:
            return call_fn(entry)
        except Cancelled:
            raise
        except (RuntimeError, NotImplementedError):
            rocm = dev.startswith("cuda") and is_rocm(torch_mod)
            if dev != "mps" and not rocm:
                raise
            if cancel is not None:
                cancel.check()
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


def _cancel_stopping_criteria(
    transformers_mod: Any,
    cancel: Optional[CancelToken],
    torch_mod: Any = None,
) -> list[Any]:
    """Stop a ``generate`` step early on cancel (the caller then raises through ``cancel.check()``)."""
    if cancel is None:
        return []

    class _CancelCriteria(transformers_mod.StoppingCriteria):
        def __call__(self, input_ids, scores, **kwargs):
            stopped = bool(cancel.cancelled)
            if torch_mod is not None and input_ids is not None and hasattr(input_ids, "shape") and hasattr(input_ids, "device"):
                return torch_mod.full((input_ids.shape[0],), stopped, dtype=torch_mod.bool, device=input_ids.device)
            return stopped

    list_cls = getattr(transformers_mod, "StoppingCriteriaList", list)
    return list_cls([_CancelCriteria()])


def _transcribe_whisper(p: AsrPreset, x: np.ndarray, device: str, cancel: Optional[CancelToken]) -> str:
    entry = load_whisper_asr(p.model_id, device=device, cancel=cancel)
    if cancel is not None:
        cancel.check()
    _install_whisper_warning_filter()
    torch_mod, transformers_mod = _import_ml()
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
    criteria = _cancel_stopping_criteria(transformers_mod, cancel, torch_mod)
    if criteria:
        gen_kwargs["stopping_criteria"] = criteria
    if cancel is not None:
        cancel.check()

    def _run(cur: dict[str, Any]):
        kw = dict(gen_kwargs)
        if attention_mask is not None:
            kw["attention_mask"] = attention_mask.to(device=cur["device"])
        return cur["model"].generate(input_features.to(device=cur["device"], dtype=cur["dtype"]), **kw)

    ids = _run_with_cpu_fallback(p, entry, device, load_whisper_asr, _run, cancel=cancel)
    if cancel is not None:
        cancel.check()
    raw = processor.batch_decode(ids, skip_special_tokens=True)[0]
    return normalize_asr_to_hiragana(raw, p.output_script)


def _transcribe_qwen2_5_omni(
    p: AsrPreset,
    x: np.ndarray,
    device: str,
    lyric_text: str,
    cancel: Optional[CancelToken],
) -> str:
    entry = load_qwen2_5_omni(p.model_id, device=device, cancel=cancel)
    if cancel is not None:
        cancel.check()
    torch_mod, transformers_mod = _import_ml()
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

    criteria = _cancel_stopping_criteria(transformers_mod, cancel, torch_mod)

    def _run(cur: dict[str, Any]):
        moved = _move_inputs(inputs, torch_mod, cur["device"], cur["dtype"])
        return cur["model"].generate(
            **moved,
            max_new_tokens=160,
            do_sample=False,
            eos_token_id=tok.eos_token_id,
            pad_token_id=tok.pad_token_id,
            **({"stopping_criteria": criteria} if criteria else {}),
        )

    out_ids = _run_with_cpu_fallback(p, entry, device, load_qwen2_5_omni, _run, cancel=cancel)
    if cancel is not None:
        cancel.check()
    seqs = getattr(out_ids, "sequences", out_ids)
    raw = processor.batch_decode(seqs[:, input_len:], skip_special_tokens=True, clean_up_tokenization_spaces=False)[0]
    return normalize_asr_to_hiragana(raw, "mixed")


def _transcribe_qwen3_asr(p: AsrPreset, x: np.ndarray, device: str, cancel: Optional[CancelToken]) -> str:
    entry = load_qwen3_asr(p.model_id, device=device, cancel=cancel)
    if cancel is not None:
        cancel.check()
    torch_mod, transformers_mod = _import_ml()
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

    criteria = _cancel_stopping_criteria(transformers_mod, cancel, torch_mod)

    def _run(cur: dict[str, Any]):
        moved = _move_inputs(inputs, torch_mod, cur["device"], cur["dtype"])
        return cur["model"].generate(
            **moved,
            max_new_tokens=160,
            **({"stopping_criteria": criteria} if criteria else {}),
        )

    out_ids = _run_with_cpu_fallback(p, entry, device, load_qwen3_asr, _run, cancel=cancel)
    if cancel is not None:
        cancel.check()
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
