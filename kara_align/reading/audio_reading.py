"""Audio-grounded reading recognition: Stage 1 ``mms-ja`` dict selection + Stage 2 ASR.

Given a project with audio (preferring separated vocals), this module:
1. Resolves per-line time windows (from current alignment, a fast throwaway
   alignment that warms EmissionCache, or calibrated LRC anchors).
2. **Stage 1 (always runs)**: Evaluates curated ``lyrics_dict`` candidates
   directly on the built-in singing-trained ``mms-ja`` CTC emissions, resolving
   common polyphones/poetic readings without free-form transcription.
3. **Stage 2 (preset-dependent)**: Runs the configured ASR preset (or ``mms-ja``
   mora-CTC rescue for severe outliers in ``mms-dict`` mode) to catch out-of-dict
   ateji on remaining unlocked segments, then verifies acoustically on ``mms-ja``.
4. Outputs a validated ``kara-align/reading-patch`` preview report.
"""

from __future__ import annotations

import copy
import time
from typing import Any, Callable, Optional, Sequence

import numpy as np

from ..align.calibration import effective_line_ends, effective_line_starts
from ..align.decoding import decode_task, prepare
from ..align.emission_cache import EmissionCache, emission_cache_key
from ..align.planning import Task
from ..audio.io import load_audio
from ..interfaces import CancelToken, Cancelled, Emission
from ..models import FMT_READING_PATCH, AlignmentResult, AudioAsset, Line, LyricsDoc, Project, Segment, new_id, stable_hash
from ..project import store
from . import ai as reading_ai
from . import asr
from .align_kana import LineAlignmentResult, SegmentProposal, extract_segment_readings
from .japanese import is_kana_text, split_morae, to_hiragana, to_katakana
from .lyrics_dict import candidates_for_segment
from .mora_ctc import decode_mora_ctc
from .prepare import _assign_surfaces, prepare_doc, units_from_spec
from .profiles import get_profile, is_hold

ASR_SAMPLE_RATE = 16000
PAD_LEFT_MS = 150
PAD_RIGHT_MS = 200
MAX_WINDOW_MS = 26000


def _stems_current(project) -> bool:
    orig = project.asset("original")
    voc = project.asset("vocals")
    return bool(orig and voc and voc.path and (not voc.source.parent_sha256 or voc.source.parent_sha256 == orig.sha256))


def _is_locked(seg: Segment) -> bool:
    return seg.confirmed or seg.reading_source == "manual"


def _has_variable_ja_segment(line: Line) -> bool:
    from .japanese import is_kana_text

    return any(
        not seg.hidden
        and seg.lang == "ja"
        and not _is_locked(seg)
        and (not is_kana_text(seg.surface) or not seg.units)
        for seg in line.segments
    )


def _timeline_mono_16k(h, asset: AudioAsset, target_duration_ms: int) -> np.ndarray:
    """Load ``asset`` at 16 kHz mono placed onto the original audio's timeline."""
    from .. import service as S

    path = S.asset_path(h, asset)
    data, sr = load_audio(path, mono=True, target_sr=ASR_SAMPLE_RATE)
    mono = np.asarray(data[0], dtype=np.float32)
    total = max(mono.shape[0], int(round(target_duration_ms * ASR_SAMPLE_RATE / 1000.0)))
    offset = int(round(asset.origin_offset_samples * ASR_SAMPLE_RATE / asset.sample_rate))
    out = np.zeros(total, dtype=np.float32)
    start = max(0, offset)
    end = min(total, offset + mono.shape[0])
    if end > start:
        out[start:end] = mono[start - offset : end - offset]
    return out


def _voice_neighbors(doc: LyricsDoc, timed: dict):
    """Return adjacent timed entries within each independent singing part."""
    voices = {}
    for line in doc.sung_lines():
        if line.id in timed:
            voices.setdefault(line.voice, []).append(line.id)
    for ids in voices.values():
        for i, lid in enumerate(ids):
            yield (lid, timed[ids[i - 1]] if i else None,
                   timed[ids[i + 1]] if i + 1 < len(ids) else None)


def _windows_from_result(result: AlignmentResult, doc: LyricsDoc, duration_ms: int) -> dict[str, tuple[int, int]]:
    windows: dict[str, tuple[int, int]] = {}
    timed = [lt for lt in result.lines if lt.start_ms is not None and lt.end_ms is not None and lt.end_ms > lt.start_ms]
    by_id = {lt.line_id: lt for lt in timed}
    flagged_lines = {
        i.line_id
        for i in result.issues
        if i.line_id and i.code in ("low_confidence", "token_gap", "short_unit", "long_unit", "line_incomplete")
    }
    for lid, prev, nxt in _voice_neighbors(doc, by_id):
        lt = by_id[lid]
        is_flagged = lt.line_id in flagged_lines or bool(lt.flags)
        s = lt.start_ms - PAD_LEFT_MS
        e = lt.end_ms + (1000 if is_flagged else 350)
        if prev is not None:
            # Even overlapping lines in one voice must retain their first word.
            s = max(s, min(lt.start_ms, (prev.end_ms + lt.start_ms) // 2))
        if nxt is not None:
            nxt_s = nxt.start_ms
            bound = max((lt.end_ms + nxt_s) // 2, nxt_s - 100) if is_flagged else (lt.end_ms + nxt_s) // 2
            e = min(e, max(lt.end_ms + 100, bound))
        s = max(0, s)
        e = min(duration_ms, max(s + 300, e))
        if e - s > MAX_WINDOW_MS:
            e = s + MAX_WINDOW_MS
        windows[lt.line_id] = (int(s), int(e))
    return windows


def _windows_from_lrc(doc: LyricsDoc, calibration, duration_ms: int) -> dict[str, tuple[int, int]]:
    eff = effective_line_starts(doc, calibration)
    ends = effective_line_ends(doc, calibration)
    windows: dict[str, tuple[int, int]] = {}
    for lid, _, nxt in _voice_neighbors(doc, eff):
        s = max(0, eff[lid][0] - 300)
        end_hint = ends.get(lid, nxt[0] if nxt else None)
        e = max(s + 800, end_hint + PAD_RIGHT_MS) if end_hint is not None else s + 8000
        windows[lid] = (s, min(duration_ms, e, s + MAX_WINDOW_MS))
    return windows


def preview_tracks(project: Project, role: str) -> tuple:
    def identity(asset):
        if not asset:
            return None
        return (asset.id, asset.sha256, asset.duration_ms, asset.sample_rate,
                asset.origin_offset_samples, asset.source.parent_sha256)

    return identity(project.asset("original")), identity(project.asset(role))


def _trial_inputs(project: Project) -> dict[str, str]:
    """A throwaway alignment cannot be rerun under the apply lock. Check its
    inputs per independent voice, including the neighbours that set the window."""
    doc = project.lyrics
    starts = effective_line_starts(doc, project.calibration)
    ends = effective_line_ends(doc, project.calibration)
    voices = {}
    for ln in doc.sung_lines():
        voices.setdefault(ln.voice, []).append((
            ln.id, reading_ai.audio_line_fingerprint(ln), starts.get(ln.id), ends.get(ln.id),
            ln.anchor.tolerance_ms if ln.anchor else None,
        ))
    # Listening supplies its own backend, model and track. The remaining
    # settings feed emission generation, planning, retries and window padding.
    settings = project.config.model_dump(
        mode="json", exclude={"backend", "backend_auto", "model_id", "model_revision", "audio_role"}
    )
    return {voice: stable_hash([settings, entries]) for voice, entries in voices.items()}


def current_preview_windows(project: Project, context: dict) -> dict[str, tuple[int, int]]:
    """Resolve windows again when possible, otherwise require identical trial inputs."""
    from .. import service as S

    original = project.asset("original")
    if not original or context["mode"] != project.mode:
        return {}
    result = project.result()
    if result is not None and not S.staleness(project, result):
        aligned = _windows_from_result(result, project.lyrics, original.duration_ms)
        if aligned:
            return aligned if context["source"] == "result" else {}
    if context["source"] == "lrc":
        return _windows_from_lrc(project.lyrics, project.calibration, original.duration_ms)
    if context["source"] == "trial":
        inputs = _trial_inputs(project)
        return {ln.id: context["windows"][ln.id] for ln in project.lyrics.sung_lines()
                if ln.id in context["windows"] and inputs[ln.voice] == context["trial_inputs"].get(ln.voice)}
    return {}


def _select_target_lines(
    doc: LyricsDoc,
    *,
    line_ids: Optional[Sequence[str]],
    scope: str,
    result: Optional[AlignmentResult],
) -> list[Line]:
    sung = doc.sung_lines()
    if line_ids is not None:
        wanted = set(line_ids)
        return [ln for ln in sung if ln.id in wanted]
    if scope == "uncertain":
        return [
            ln
            for ln in sung
            if any(
                not seg.hidden and not _is_locked(seg) and (seg.uncertain or (not seg.units and any(c.isalnum() for c in seg.surface)))
                for seg in ln.segments
            )
        ]
    if scope == "issues" and result is not None:
        bad_codes = {"low_confidence", "token_gap", "short_unit", "long_unit", "line_incomplete", "segment_no_reading"}
        flagged = {i.line_id for i in result.issues if i.line_id and i.code in bad_codes}
        return [
            ln
            for ln in sung
            if ln.id in flagged
            or any(not seg.hidden and not _is_locked(seg) and seg.uncertain for seg in ln.segments)
        ]
    return sung


def _score_line_details(
    line: Line,
    emission: Emission,
    backend,
    profile,
    start_ms: int,
    end_ms: int,
    override_seg_readings: Optional[dict[int, tuple[str, list[str], Optional[bool]]]] = None,
) -> Optional[tuple[dict[int, float], float]]:
    """Run single-line CTC forced alignment over ``[start_ms, end_ms]``.

    Returns ``(mean_score_per_segment_index, line_mean_score)`` or ``None``.
    """
    fm = emission.frame_map
    f0 = max(0, int(np.floor(fm.ms_to_frame(start_ms))))
    f1 = min(emission.num_frames, int(np.ceil(fm.ms_to_frame(end_ms))))
    if f1 <= f0:
        return None

    test_line = line.model_copy(deep=True)
    if override_seg_readings:
        for idx, (r_h, unit_list, kata) in override_seg_readings.items():
            seg = test_line.segments[idx]
            seg.reading = r_h
            seg.lang = "ja"
            if kata is not None:
                seg.katakana = kata
            seg.units = units_from_spec(r_h, unit_list, "ja")
            _assign_surfaces(seg)

    tmp_doc = LyricsDoc(language="ja", lines=[test_line])
    prep = prepare(tmp_doc, profile, backend.tokenize, getattr(backend, "supports_language", None))
    task = Task(
        id="verify",
        voice="main",
        participating_line_ids=[test_line.id],
        retained_line_ids=[test_line.id],
        start_frame=f0,
        end_frame=f1,
    )
    from ..models import DecodeConfig

    out = decode_task(task, emission, prep, DecodeConfig(), role="verify")
    if not out.feasible:
        return None

    seg_id_to_idx = {seg.id: i for i, seg in enumerate(test_line.segments)}
    scores_by_idx: dict[int, list[float]] = {}
    all_scores: list[float] = []
    for uid in prep.line_units.get(test_line.id, []):
        uinfo = prep.units[uid]
        if is_hold(uinfo.reading):
            continue
        sp = out.units.get(uid)
        if sp is None:
            continue
        sc = float(sp.score)
        all_scores.append(sc)
        sidx = seg_id_to_idx.get(uinfo.segment_id)
        if sidx is not None:
            scores_by_idx.setdefault(sidx, []).append(sc)

    if not all_scores:
        return None
    seg_means = {idx: float(np.mean(vals)) for idx, vals in scores_by_idx.items() if vals}
    return seg_means, float(np.mean(all_scores))


def _implausible_open_reading(proposal: SegmentProposal) -> bool:
    """Reject open decodes that absorb neighbouring words or repeat CTC peaks.

    Only check novel kana. A dictionary reading can legitimately repeat morae
    or be much longer than another pronunciation of the same word.
    """
    if proposal.match_kind != "open_asr":
        return False
    morae = [m.text for m in split_morae(proposal.new_reading)]
    baseline = len(split_morae(proposal.old_reading or ""))
    if len(morae) > max(6, 2 * baseline):
        return True
    # A single double (e.g. こころ) is normal. Repeated doubled peaks or
    # three consecutive copies of a short phrase are typical decoder loops.
    doubles = sum(a == b for a, b in zip(morae, morae[1:]))
    if doubles >= 2 and doubles * 4 >= len(morae):
        return True
    return any(
        morae[i:i + 3 * size] == morae[i:i + size] * 3
        for size in (1, 2, 3)
        for i in range(len(morae) - 3 * size + 1)
    )


def _classify_confidence(
    match_kind: str,
    old_score: Optional[float],
    new_score: Optional[float],
    *,
    line_delta: Optional[float] = None,
) -> str:
    if old_score is None or new_score is None:
        return "medium"
    delta = new_score - old_score
    if delta < -0.25 and old_score > -1.8:
        return "rejected"
    if line_delta is not None and line_delta < -0.15 and delta < 0.25:
        return "rejected"
    if match_kind == "dict" and delta >= -0.05:
        return "high"
    if delta >= 0.15:
        return "high"
    if old_score < -3.5 and delta >= 0.50:
        return "high"
    return "medium"


def _apply_proposals_to_line_copy(line: Line, accepted: dict[int, tuple[SegmentProposal, str]]) -> Line:
    copy_ln = line.model_copy(deep=True)
    for idx, (prop, _conf) in accepted.items():
        seg = copy_ln.segments[idx]
        units = [m.text for m in split_morae(prop.new_reading)]
        seg.reading = prop.new_reading
        seg.lang = "ja"
        seg.katakana = prop.katakana
        seg.units = units_from_spec(prop.new_reading, units, "ja")
        _assign_surfaces(seg)
    return copy_ln


def _stage1_mms_dict_select(
    line: Line,
    emission: Optional[Emission],
    backend,
    profile,
    start_ms: int,
    end_ms: int,
) -> tuple[dict[int, tuple[SegmentProposal, str, float, float]], dict[int, float], Optional[float]]:
    """Stage 1: directly score ``lyrics_dict`` candidates on ``mms-ja`` emissions."""
    if emission is None or backend is None or profile is None:
        return {}, {}, None
    base = _score_line_details(line, emission, backend, profile, start_ms, end_ms)
    if base is None:
        return {}, {}, None
    base_scores, base_line_mean = base
    winners: dict[int, tuple[SegmentProposal, str, float, float]] = {}

    for idx, seg in enumerate(line.segments):
        if seg.hidden or seg.lang != "ja" or _is_locked(seg):
            continue
        if is_kana_text(seg.surface) and seg.units:
            continue
        old_h = to_hiragana(seg.reading or "")
        old_sc = base_scores.get(idx)
        if old_sc is None:
            continue

        best: Optional[tuple[float, str, bool, float, float, float]] = None
        for cand_h, cand_kata in candidates_for_segment(seg):
            if not cand_h or cand_h == old_h:
                continue
            units = [m.text for m in split_morae(cand_h)]
            if not units:
                continue
            cand_res = _score_line_details(
                line, emission, backend, profile, start_ms, end_ms, {idx: (cand_h, units, cand_kata)}
            )
            if cand_res is None:
                continue
            cand_scores, cand_line_mean = cand_res
            cand_sc = cand_scores.get(idx)
            if cand_sc is None:
                continue
            seg_delta = cand_sc - old_sc
            line_delta = cand_line_mean - base_line_mean
            if not ((seg_delta >= 0.25 and line_delta >= -0.05) or (old_sc < -2.5 and seg_delta >= 0.15 and line_delta >= 0.0)):
                continue
            rank = seg_delta + 0.5 * line_delta
            if best is None or rank > best[0]:
                best = (rank, cand_h, cand_kata, cand_sc, seg_delta, line_delta)

        if best is not None:
            _, cand_h, cand_kata, cand_sc, seg_delta, line_delta = best
            conf = (
                "high"
                if ((seg_delta >= 0.45 and line_delta >= 0.0) or (old_sc < -2.8 and seg_delta >= 0.30 and line_delta >= 0.0))
                else "medium"
            )
            prop = SegmentProposal(
                seg_index=idx,
                surface=seg.surface,
                old_reading=seg.reading,
                new_reading=cand_h,
                heard_reading=cand_h,
                katakana=cand_kata,
                match_kind="mms_dict",
                distance=0.0,
            )
            winners[idx] = (prop, conf, old_sc, cand_sc)

    return winners, base_scores, base_line_mean


def _build_line_patch_segments(
    line: Line,
    proposals: dict[int, tuple[SegmentProposal, str]],
) -> list[dict[str, Any]]:
    """Convert line + accepted proposals into ``kara-align/reading-patch`` segment specs."""
    out: list[dict[str, Any]] = []
    for idx, seg in enumerate(line.segments):
        prop_pair = proposals.get(idx)
        if prop_pair is not None and seg.lang == "ja" and not seg.hidden and not _is_locked(seg):
            prop, _conf = prop_pair
            r = prop.new_reading
            units = [m.text for m in split_morae(r)]
            out_r = to_katakana(r) if prop.katakana else r
            out_units = [to_katakana(u) for u in units] if prop.katakana else units
            out.append({
                "surface": seg.surface,
                "reading": out_r,
                "units": out_units,
                "candidates": list(seg.candidates),
                "uncertain": False,
                "wrap": bool(seg.wrap_before),
            })
            continue
        # An unchanged word may have non-kana units or a custom display.
        # Reference its original segment rather than reinterpreting it as Japanese.
        out.append({"surface": seg.surface, "keep_id": seg.id})
    return out


def analyze_audio_readings(
    h,
    *,
    line_ids: Optional[Sequence[str]] = None,
    scope: str = "all",
    preset: str = asr.DEFAULT_ASR_PRESET,
    device: str = "auto",
    audio_role: Optional[str] = None,
    use_ctc_verify: bool = True,
    cancel: Optional[CancelToken] = None,
    progress: Optional[Callable[[float, str], None]] = None,
    transcribe_fn: Optional[Callable[[np.ndarray], str]] = None,
    backend=None,
) -> dict[str, Any]:
    """Listen to the song's audio and build a validated reading-patch report."""
    from .. import service as S

    t0 = time.monotonic()
    prog = progress or (lambda f, m="": None)
    preset = asr.normalize_preset_name(preset)
    preset_info = asr.get_preset(preset)
    if transcribe_fn is None and preset_info.requires_download and not asr.is_preset_downloaded(preset):
        raise S.ServiceError(str(asr.AsrModelNotDownloadedError(preset_info)))

    def check_cancel() -> None:
        if cancel is not None:
            cancel.check()

    check_cancel()
    prog(0.02, "准备歌词与读音")
    with h.lock:
        if any(not ln.units() for ln in h.project.lyrics.sung_lines()):
            prepare_doc(h.project.lyrics, overwrite_rule=False)
            h.save()
        snap = copy.deepcopy(h.project)

    if not snap.lyrics.sung_lines():
        raise S.ServiceError("没有可识别读音的歌词行")
    original = snap.asset("original")
    if original is None:
        raise S.ServiceError("请先上传原曲音频或视频")

    has_vocals = S.stems_current(snap)
    role = audio_role or ("vocals" if has_vocals else "original")
    if role == "vocals" and not has_vocals:
        raise S.ServiceError("当前没有可用的人声分轨，请先分离人声或改用原曲")
    asset = snap.asset(role)
    if asset is None:
        raise S.ServiceError(f"找不到音轨 {role}")

    warnings: list[str] = []
    if role == "original":
        warnings.append("当前没有人声分轨，正在使用原曲识别读音，伴奏可能会影响准确度；建议先进行人声分离")

    # 1. Resolve per-line time windows + CTC emission
    current_res = snap.result()
    usable_res = (
        current_res
        if current_res is not None and S.staleness(snap, current_res) is None
        else None
    )
    windows: dict[str, tuple[int, int]] = {}
    if usable_res is not None:
        windows = _windows_from_result(usable_res, snap.lyrics, original.duration_ms)

    emission: Optional[Emission] = None
    ctc_backend = backend
    ctc_profile = None

    window_source = "result" if windows else "trial"
    need_coarse = not windows
    need_ctc = True  # Stage 1 (mms-ja dict scoring) + Stage 2 verification always use CTC emissions when available
    if need_ctc:
        try:
            from ..align.backends import get_backend

            # Reading recognition scores Japanese morae even when the project's
            # alignment backend is a multilingual model.
            ctc_backend = ctc_backend or get_backend(snap.config.model_copy(update={"backend": "mms-ja", "model_id": None, "model_revision": None}))
            ctc_info = ctc_backend.info()
            ctc_profile = get_profile(ctc_info.profile)
            cache = EmissionCache(store.cache_dir("emissions"))
            check_cancel()
            sr = ctc_backend.sample_rate
            check_cancel()
            key = emission_cache_key(
                asset.sha256,
                role,
                asset.origin_offset_samples,
                ctc_info,
                snap.config.chunk_s,
                snap.config.context_s,
                f"resample_poly->{sr}",
            )
            emission = cache.get(key)
            check_cancel()
            if emission is None:
                prog(0.08, "计算声学特征（可复用于后续对齐）")
                check_cancel()
                audio_sig = S._load_for_backend(h, asset, sr)
                check_cancel()
                origin = int(round(asset.origin_offset_samples * sr / asset.sample_rate))
                emission = ctc_backend.emissions(
                    audio_sig,
                    origin_samples=origin,
                    cancel=cancel,
                    progress=lambda f, m="": prog(0.08 + 0.22 * f, m or "计算声学特征"),
                )
                check_cancel()
                cache.put(key, emission, ctc_info, complete=True)
                emission.cache_key = key
        except Cancelled:
            raise
        except Exception as exc:
            if preset_info.engine == "mms_dict":
                raise S.ServiceError(f"无法运行内置歌声模型（mms-ja）：{exc}") from exc
            warnings.append(f"未能加载 CTC 声学验证模型（{exc}），将直接显示语音识别结果")
            emission = None

    if need_coarse and emission is not None and ctc_backend is not None and ctc_profile is not None:
        prog(0.30, "定位每句歌词时间")
        try:
            from ..align.runner import AlignInputs, run_alignment

            trial_mode = snap.mode
            if trial_mode == "lrc" and not effective_line_starts(snap.lyrics, snap.calibration):
                trial_mode = "plain"
            try:
                trial_res = run_alignment(
                    AlignInputs(
                        lyrics=snap.lyrics,
                        mode=trial_mode,
                        calibration=snap.calibration,
                        config=snap.config.model_copy(update={"audio_role": role}),
                        backend_info=ctc_backend.info(),
                        tokenize=ctc_backend.tokenize,
                        profile=ctc_profile,
                        emission_for=lambda _r: emission,
                        available_roles=[role],
                        audio_assets={role: asset},
                        audio_duration_ms=original.duration_ms,
                        original_sha256=original.sha256,
                    ),
                    cancel=cancel,
                    progress=lambda f, m="": prog(0.30 + 0.08 * f, "定位每句歌词时间"),
                )
            except Cancelled:
                raise
            except Exception:
                if trial_mode == "lrc":
                    trial_res = run_alignment(
                        AlignInputs(
                            lyrics=snap.lyrics,
                            mode="plain",
                            calibration=snap.calibration,
                            config=snap.config.model_copy(update={"audio_role": role}),
                            backend_info=ctc_backend.info(),
                            tokenize=ctc_backend.tokenize,
                            profile=ctc_profile,
                            emission_for=lambda _r: emission,
                            available_roles=[role],
                            audio_assets={role: asset},
                            audio_duration_ms=original.duration_ms,
                            original_sha256=original.sha256,
                        ),
                        cancel=cancel,
                    )
                else:
                    raise
            windows = _windows_from_result(trial_res, snap.lyrics, original.duration_ms)
            usable_res = usable_res or trial_res
        except Cancelled:
            raise
        except Exception:
            pass

    if not windows and snap.mode == "lrc":
        window_source = "lrc"
        windows = _windows_from_lrc(snap.lyrics, snap.calibration, original.duration_ms)

    if not windows:
        raise S.ServiceError("无法定位每句歌词的时间区间：请先完成一次对齐或确认 LRC 校准")

    target_lines = _select_target_lines(snap.lyrics, line_ids=line_ids, scope=scope, result=usable_res)
    target_lines = [ln for ln in target_lines if ln.id in windows and _has_variable_ja_segment(ln)]
    if not target_lines:
        raise S.ServiceError("所选范围内没有需要听音识别的日语汉字/数字片段")

    audio_16k: Optional[np.ndarray] = None
    if transcribe_fn is not None or preset_info.engine != "mms_dict":
        prog(0.40, "读取 16 kHz 人声音频")
        check_cancel()
        audio_16k = _timeline_mono_16k(h, asset, original.duration_ms)
        check_cancel()

    ctc_vocab: dict[str, int] = {}
    if preset_info.engine == "mms_dict":
        if hasattr(ctc_backend, "_load"):
            check_cancel()
            ctc_vocab = ctc_backend._load()["vocab"]
            check_cancel()
        elif hasattr(ctc_backend, "vocab"):
            ctc_vocab = dict(ctc_backend.vocab)
        else:
            from ..align.backends.fake import VOCAB

            ctc_vocab = dict(VOCAB)

    # 2. Stage 1 (mms-ja dict selection) + Stage 2 (ASR / outlier rescue)
    patch_lines: list[dict[str, Any]] = []
    meta_lines: dict[str, dict[str, Any]] = {}
    n_lines = len(target_lines)

    for idx, ln in enumerate(target_lines):
        check_cancel()
        s_ms, e_ms = windows[ln.id]
        prog(0.42 + 0.48 * (idx / max(1, n_lines)), f"听音识别第 {idx + 1}/{n_lines} 句…")

        # --- Stage 1: mandatory mms-ja dictionary candidate scoring ---
        stage1_winners, base_scores, base_line_mean = _stage1_mms_dict_select(
            ln, emission, ctc_backend, ctc_profile, s_ms, e_ms
        )
        check_cancel()
        accepted: dict[int, tuple[SegmentProposal, str]] = {
            sidx: (prop, conf) for sidx, (prop, conf, _, _) in stage1_winners.items()
        }
        stage1_locked = {sidx for sidx, (_, conf, _, _) in stage1_winners.items() if conf == "high"}
        working_line = _apply_proposals_to_line_copy(ln, accepted) if accepted else ln

        # --- Stage 2: ASR / outlier rescue ---
        heard_kana = ""
        anchor_quality = 1.0 if stage1_winners else 0.0
        stage2_proposals: list[SegmentProposal] = []
        is_rescue_ctc = False

        if transcribe_fn is None and preset_info.engine == "mms_dict":
            if stage1_winners:
                wb = _score_line_details(working_line, emission, ctc_backend, ctc_profile, s_ms, e_ms) if emission is not None else None
                working_scores = wb[0] if wb is not None else base_scores
            else:
                working_scores = base_scores
            needs_rescue = any(
                not seg.hidden
                and seg.lang == "ja"
                and not _is_locked(seg)
                and seg_i not in stage1_locked
                and (not is_kana_text(seg.surface) or not seg.units)
                and working_scores.get(seg_i, 0.0) < -3.0
                for seg_i, seg in enumerate(working_line.segments)
            )
            if needs_rescue and emission is not None:
                is_rescue_ctc = True
                fm = emission.frame_map
                f0 = max(0, int(np.floor(fm.ms_to_frame(s_ms))))
                f1 = min(emission.num_frames, int(np.ceil(fm.ms_to_frame(e_ms))))
                heard_kana = decode_mora_ctc(emission.logp[f0:f1], ctc_vocab, emission.blank_id) if f1 > f0 else ""
                check_cancel()
                if heard_kana:
                    aligned: LineAlignmentResult = extract_segment_readings(working_line, heard_kana)
                    anchor_quality = aligned.anchor_quality
                    stage2_proposals = aligned.proposals
        else:
            assert audio_16k is not None
            a0 = max(0, int(round(s_ms * ASR_SAMPLE_RATE / 1000.0)))
            a1 = min(audio_16k.shape[0], int(round(e_ms * ASR_SAMPLE_RATE / 1000.0)))
            if transcribe_fn is not None:
                heard_kana = asr.normalize_asr_to_hiragana(transcribe_fn(audio_16k[a0:a1]), preset_info.output_script)
            else:
                heard_kana = asr.transcribe_slice(
                    audio_16k[a0:a1], preset=preset, device=device, lyric_text=ln.text, cancel=cancel
                )
            check_cancel()
            aligned = extract_segment_readings(working_line, heard_kana)
            anchor_quality = max(anchor_quality, aligned.anchor_quality)
            stage2_proposals = aligned.proposals

        # Acoustic verification for Stage 2 proposals on working_line
        stage2_base: Optional[tuple[dict[int, float], float]] = None
        if (
            (use_ctc_verify or is_rescue_ctc)
            and emission is not None
            and ctc_backend is not None
            and ctc_profile is not None
        ):
            has_s2_change = any(
                p.seg_index not in stage1_locked
                and p.match_kind != "kept"
                and p.new_reading != to_hiragana(working_line.segments[p.seg_index].reading or "")
                for p in stage2_proposals
            )
            if has_s2_change:
                stage2_base = (
                    (base_scores, base_line_mean)
                    if (not stage1_winners and base_line_mean is not None)
                    else _score_line_details(working_line, emission, ctc_backend, ctc_profile, s_ms, e_ms)
                )

        stage2_metas: dict[int, dict[str, Any]] = {}
        for p in stage2_proposals:
            check_cancel()
            if p.seg_index in stage1_locked or p.match_kind == "kept":
                continue
            work_seg = working_line.segments[p.seg_index]
            orig_seg = ln.segments[p.seg_index]
            work_h = to_hiragana(work_seg.reading or "")
            changed = p.new_reading != work_h or p.katakana != work_seg.katakana
            if not changed:
                continue

            old_sc = stage2_base[0].get(p.seg_index) if stage2_base is not None else None
            base_line = stage2_base[1] if stage2_base is not None else None
            new_sc: Optional[float] = None
            new_line: Optional[float] = None
            if (
                (use_ctc_verify or is_rescue_ctc)
                and emission is not None
                and ctc_backend is not None
                and ctc_profile is not None
            ):
                units = [m.text for m in split_morae(p.new_reading)]
                ov = {p.seg_index: (p.new_reading, units, p.katakana)}
                new_res = _score_line_details(working_line, emission, ctc_backend, ctc_profile, s_ms, e_ms, ov)
                if new_res is not None:
                    new_sc = new_res[0].get(p.seg_index)
                    new_line = new_res[1]

            line_delta = (new_line - base_line) if (new_line is not None and base_line is not None) else None
            delta = (new_sc - old_sc) if (old_sc is not None and new_sc is not None) else None
            if _implausible_open_reading(p):
                conf = "rejected"
            elif is_rescue_ctc:
                if working_scores.get(p.seg_index, 0.0) >= -3.0:
                    # Another word triggered rescue. Keep this one intact.
                    conf = "rejected"
                elif delta is None or line_delta is None or not (delta >= 0.45 and line_delta >= 0.02):
                    conf = "rejected"
                # Rescue decodes and verifies on the same emission. Only
                # a dictionary match can qualify for automatic application.
                elif p.match_kind == "dict" and delta >= 0.65 and line_delta >= 0.05:
                    conf = "high"
                else:
                    conf = "medium"
            else:
                conf = _classify_confidence(p.match_kind, old_sc, new_sc, line_delta=line_delta)

            # If Stage 1 already proposed a medium change, only replace it when Stage 2 clearly wins acoustically
            if p.seg_index in stage1_winners:
                if conf == "rejected":
                    continue
                _s1_prop, _s1_conf, _s1_old, s1_new = stage1_winners[p.seg_index]
                if new_sc is None or new_sc < s1_new + 0.20:
                    continue

            orig_h = to_hiragana(orig_seg.reading or "")
            if p.new_reading == orig_h and p.katakana == orig_seg.katakana:
                continue

            seg_metas_entry = {
                "seg_index": p.seg_index,
                "surface": p.surface,
                "old_reading": orig_seg.reading,
                "new_reading": to_katakana(p.new_reading) if p.katakana else p.new_reading,
                "heard_reading": p.heard_reading,
                "match_kind": p.match_kind,
                "confidence": conf,
                "old_score": round(old_sc, 3) if old_sc is not None else None,
                "new_score": round(new_sc, 3) if new_sc is not None else None,
                "delta_score": round(delta, 3) if delta is not None else None,
                "katakana": p.katakana,
            }
            stage2_metas[p.seg_index] = seg_metas_entry
            if conf != "rejected":
                accepted[p.seg_index] = (
                    SegmentProposal(
                        seg_index=p.seg_index,
                        surface=orig_seg.surface,
                        old_reading=orig_seg.reading,
                        new_reading=p.new_reading,
                        heard_reading=p.heard_reading,
                        katakana=p.katakana,
                        match_kind=p.match_kind,
                        distance=p.distance,
                    ),
                    conf,
                )

        # Merge Stage 1 + Stage 2 metadata sorted by seg_index
        seg_metas: list[dict[str, Any]] = []
        all_meta_indices = sorted(set(stage1_winners.keys()) | set(stage2_metas.keys()))
        for sidx in all_meta_indices:
            if sidx in stage2_metas:
                seg_metas.append(stage2_metas[sidx])
                continue
            prop, conf, old_sc, new_sc = stage1_winners[sidx]
            seg_metas.append({
                "seg_index": prop.seg_index,
                "surface": prop.surface,
                "old_reading": prop.old_reading,
                "new_reading": to_katakana(prop.new_reading) if prop.katakana else prop.new_reading,
                "heard_reading": prop.heard_reading,
                "match_kind": prop.match_kind,
                "confidence": conf,
                "old_score": round(old_sc, 3),
                "new_score": round(new_sc, 3),
                "delta_score": round(new_sc - old_sc, 3),
                "katakana": prop.katakana,
            })

        if accepted:
            line_conf = "high" if all(c == "high" for _, c in accepted.values()) else "medium"
        else:
            line_conf = "unchanged"

        patch_lines.append({
            "id": ln.id,
            "text": ln.text,
            "segments": _build_line_patch_segments(ln, accepted),
        })
        meta_lines[ln.id] = {
            "start_ms": s_ms,
            "end_ms": e_ms,
            "heard_kana": heard_kana,
            "anchor_quality": anchor_quality,
            "confidence": line_conf,
            "segments": seg_metas,
        }

    prog(0.95, "校验补丁")
    snap_id = reading_ai.snapshot_id_for(snap.lyrics, [ln["id"] for ln in patch_lines])
    patch_obj = {
        "format": FMT_READING_PATCH,
        "version": reading_ai.PATCH_VERSION,
        "snapshot": snap_id,
        "lines": patch_lines,
    }
    report = reading_ai.validate_patch(snap.lyrics, patch_obj, audio_preview=True)
    check_cancel()
    report_id = new_id("aud")
    with h.lock:
        h.previews[report_id] = (report, {
            "audio_role": role,
            "tracks": preview_tracks(snap, role),
            "mode": snap.mode,
            "source": window_source,
            "windows": {ln.id: windows[ln.id] for ln in target_lines},
            "trial_inputs": _trial_inputs(snap) if window_source == "trial" else {},
            "line_fingerprints": {ln.id: reading_ai.audio_line_fingerprint(ln) for ln in target_lines},
        })

    prog(1.0, "完成")
    return {
        "report_id": report_id,
        "report": report.to_dict(),
        "audio_meta": {
            "audio_asset_id": asset.id,
            "audio_role": role,
            "preset": preset,
            "device": device,
            "elapsed_s": round(time.monotonic() - t0, 2),
            "warnings": warnings,
            "lines": meta_lines,
        },
    }
