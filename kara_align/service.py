"""Application service: every user operation, shared by the CLI and the WebUI.

Neither interface implements algorithms itself; they call these functions,
which operate on a :class:`ProjectHandle` (project + its directory).
"""

from __future__ import annotations

import copy
import json
import math
import os
import re
import shutil
import tempfile
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

import numpy as np

from .interfaces import CancelToken, Emission
from .models import (
    AiRoundtrip, AlignConfig, AlignmentResult, AudioAsset, AudioSource, Issue, LineAnchor, LyricsDoc,
    BackgroundAsset, MixSettings, Project, SourceSnapshot, UnitTiming, VideoAsset, new_id, stable_hash,
)
from .project import store
from .project.store import ProjectError
from .storage import drop_replaced


class ServiceError(ValueError):
    """User-facing error (bad input, missing prerequisite)."""


def resolve_background_offset(offset_s: Any = None, trim_background_start: bool = False) -> float:
    if not isinstance(trim_background_start, bool):
        raise ServiceError("trim_background_start 必须是布尔值")
    if offset_s is None:
        return 0.5 if trim_background_start else 0.0
    if isinstance(offset_s, bool) or not isinstance(offset_s, (int, float)) or not math.isfinite(offset_s):
        raise ServiceError("background_offset_s 必须是有限数字")
    return float(offset_s)


BACKGROUND_STRETCH_MIN = 0.5
BACKGROUND_STRETCH_MAX = 2.0


def resolve_background_stretch(value: Any = None) -> float:
    """How much slower the background video plays than the song (1 = as authored).

    A live take with its own tempo needs this: 1.042 stretches a video that runs
    4 % fast back onto the song.  ``0.5``–``2`` keeps it the same song.
    """
    if value is None:
        return 1.0
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ServiceError("background_stretch 必须是有限数字")
    if not BACKGROUND_STRETCH_MIN <= float(value) <= BACKGROUND_STRETCH_MAX:
        raise ServiceError(f"背景视频拉伸必须在 {BACKGROUND_STRETCH_MIN}–{BACKGROUND_STRETCH_MAX} 之间"
                           "（1 为原速，1.04 表示把快 4% 的视频拉回歌曲节奏）")
    return float(value)


class LrcTimesError(ServiceError):
    """The LRC line times cannot be used for alignment (missing, or anchors outside the audio);
    aligning in plain mode is the way out."""


@dataclass(frozen=True)
class _PitchAnalysis:
    times_ms: np.ndarray
    frequencies_hz: np.ndarray
    source_label: str
    warnings: tuple[str, ...] = ()
    source_sha256: str = ""


# ---------------------------------------------------------------------------
# workspace / handles
# ---------------------------------------------------------------------------


class _Previews(dict):
    """Parse previews / AI reports kept for a later apply: only the most recent few (they were
    never removed when not applied, so a long session kept every one of them)."""

    MAX = 32

    def __setitem__(self, key, value) -> None:
        super().pop(key, None)
        super().__setitem__(key, value)
        while len(self) > self.MAX:
            super().pop(next(iter(self)))


# AI round trips keep the model's raw reply for inspection: only the last few, and capped
MAX_RAW_REPLIES = 5
MAX_RAW_REPLY_CHARS = 200_000


@dataclass
class ProjectHandle:
    dir: Path
    project: Project
    lock: threading.RLock = field(default_factory=threading.RLock, repr=False)
    previews: dict[str, Any] = field(default_factory=_Previews, repr=False)
    # pitch tracks per source-audio hash: the analysis is reused by every preview frame and burn
    pitch: dict[str, "_PitchAnalysis"] = field(default_factory=dict, repr=False)
    deleted: bool = False

    def save(self) -> None:
        with self.lock:
            if self.deleted:  # a request still holding the handle must not bring the folder back
                raise ServiceError("这个项目已被删除")
            self._trim()
            try:
                store.save_project(self.project, self.dir)
            except ProjectError:
                # invalid data was refused: it must not stay in memory either, or every later save of
                # this project would be refused too — go back to what is on disk
                self._restore()
                raise

    def _trim(self) -> None:
        rts = self.project.ai_roundtrips
        for i, rt in enumerate(rts):
            if rt.response_raw is None:
                continue
            if i < len(rts) - MAX_RAW_REPLIES:
                rt.response_raw = None
            elif len(rt.response_raw) > MAX_RAW_REPLY_CHARS:
                rt.response_raw = rt.response_raw[:MAX_RAW_REPLY_CHARS]

    def _restore(self) -> None:
        if not (self.dir / store.PROJECT_FILE).exists():
            return  # never saved: nothing to go back to
        try:
            saved = store.load_project(self.dir)
        except ProjectError:
            return
        # in place: code holding ``h.project`` keeps a valid object; the id stays the workspace's
        for name in type(self.project).model_fields:
            if name != "id":
                setattr(self.project, name, getattr(saved, name))

    @property
    def assets_dir(self) -> Path:
        return self.dir / "assets"


class Workspace:
    """Projects living under one root directory (WebUI); CLI uses open_dir()."""

    def __init__(self, root: Optional[Path] = None) -> None:
        self.root = Path(root) if root else store.projects_root()
        self.root.mkdir(parents=True, exist_ok=True)
        self._handles: dict[str, ProjectHandle] = {}
        self._lock = threading.Lock()

    def _dir(self, pid: str) -> Path:
        """The folder of a project id: only ids that stay a plain folder of the workspace."""
        if not store.is_project_id(pid):
            raise ProjectError("非法项目 ID")
        d = self.root / pid
        if not store.inside(self.root, d):
            raise ProjectError("非法项目 ID")
        return d

    def list(self) -> list[dict]:
        out = []
        for d in sorted(self.root.iterdir()):
            if store.is_project_id(d.name) and (d / store.PROJECT_FILE).exists():
                try:
                    h = self.get(d.name)
                except ProjectError:  # an unreadable project is left out, never a failed listing
                    continue
                p = h.project
                out.append({"id": d.name, "name": p.name, "mode": p.mode, "updated": p.updated})
        return sorted(out, key=lambda x: x["updated"], reverse=True)

    def create(self, name: str, mode: str = "plain") -> ProjectHandle:
        p = Project(name=name or "untitled", mode=mode)  # type: ignore[arg-type]
        h = ProjectHandle(self._dir(p.id), p)
        h.save()
        with self._lock:
            self._handles[p.id] = h
        return h

    def get(self, pid: str) -> ProjectHandle:
        d = self._dir(pid)
        with self._lock:
            h = self._handles.get(pid)
            if h is None:
                h = ProjectHandle(d, store.load_project(d))
                # the directory name is the project's identity inside a workspace
                h.project.id = pid
                self._handles[pid] = h
            return h

    def delete(self, pid: str) -> None:
        """Remove a project with everything in it (audio, stems, exports)."""
        h = self.get(pid)  # validates the id
        trash = self.root / f".deleted-{pid}-{new_id()}"
        with h.lock:
            # the folder is first moved out of the way (one step), while the handle is marked deleted and
            # dropped from the cache: a concurrent get() finds the deleted handle or no project, and never
            # loads it again; a failed move leaves the project as it was
            with self._lock:
                try:
                    h.dir.rename(trash)
                except OSError as e:
                    raise ServiceError(f"无法删除项目：{e.strerror or e}") from e
                h.deleted = True
                self._handles.pop(pid, None)
        shutil.rmtree(trash, ignore_errors=True)  # anything left over stays hidden, outside the project list

    def import_file(self, path: Path, filename: str) -> ProjectHandle:
        """Import a project.json or a .kara.zip package as a new project.

        The project always gets a fresh id (= its folder): an id from the file is never used as a
        path.  A failed import leaves nothing behind."""
        pid = new_id("p")
        dest = self._dir(pid)
        try:
            if filename.endswith(".zip"):
                store.import_package(path, dest, project_id=pid)
            else:
                # read_project_file checks the size before reading anything
                store.save_project(store.read_project_file(Path(path), pid), dest)
            h = ProjectHandle(dest, store.load_project(dest))
            h.project.id = pid
        except BaseException:
            shutil.rmtree(dest, ignore_errors=True)
            raise
        with self._lock:
            self._handles[pid] = h
        return h


def open_dir(project_dir: Path) -> ProjectHandle:
    return ProjectHandle(Path(project_dir), store.load_project(project_dir))


def create_dir(project_dir: Path, name: str, mode: str = "plain") -> ProjectHandle:
    project_dir = Path(project_dir)
    if (project_dir / store.PROJECT_FILE).exists():
        raise ServiceError(f"{project_dir} 已经是项目目录")
    h = ProjectHandle(project_dir, Project(name=name, mode=mode))  # type: ignore[arg-type]
    h.save()
    return h


# ---------------------------------------------------------------------------
# view / staleness
# ---------------------------------------------------------------------------


def config_hash(config: AlignConfig) -> str:
    return stable_hash(config.model_dump(mode="json"))


def current_calibration_hash(p: Project) -> Optional[str]:
    from .align.calibration import calibration_hash

    return calibration_hash(p.lyrics, p.calibration) if p.mode == "lrc" else None


def staleness(p: Project, r: AlignmentResult) -> Optional[str]:
    """Reason why ``r`` no longer matches the current inputs (None = current)."""
    s = r.snapshot
    reasons = []
    if s.mode != p.mode:
        reasons.append("对齐模式已切换")
    if s.lyrics_text_revision != p.lyrics.text_revision():
        reasons.append("歌词文本已修改")
    elif s.lyrics_reading_revision != p.lyrics.reading_revision():
        reasons.append("读音或发音单元已修改")
    elif r.stats.get("detail_revision") and s.mode == p.mode \
            and r.stats["detail_revision"] != p.lyrics.detail_revision(p.mode):
        # recorded since round 5; older results are only compared by the revisions above
        reasons.append("声部、发音标记、片段语言、锚点容差或结束标记已修改")
    if p.mode == "lrc" and s.mode == "lrc" and s.calibration_hash != current_calibration_hash(p):
        reasons.append("校准或锚点已修改")
    asset = next((a for a in p.audio if a.id == s.audio_asset_id), None)
    orig = p.asset("original")
    if asset is None or asset.sha256 != s.audio_sha256:
        reasons.append("对齐所用音频已更换")
    elif asset.role != "original" and orig is not None and asset.source.parent_sha256 \
            and asset.source.parent_sha256 != orig.sha256:
        reasons.append("原曲已更换，对齐所用的分轨来自旧原曲")
    return "；".join(reasons) or None


def refresh_staleness(p: Project) -> None:
    for r in p.results:
        reason = staleness(p, r)
        r.stale = reason is not None
        r.stale_reason = reason


def backend_languages(p: Project) -> list[str]:
    from .align.backends import BACKENDS

    return list(BACKENDS.get(p.config.backend, {}).get("languages", ["ja"]))


def _original_has_cover(h: ProjectHandle) -> bool:
    """Whether the original audio file carries its own cover picture.

    Enables the 「用歌曲封面」button when lyrics were pasted (not fetched from a music
    platform) but the song file has an embedded cover."""
    orig = h.project.asset("original")
    if orig is None or orig.path is None:
        return False
    ap = store.asset_abspath(h.dir, orig.path)
    if ap is None or not ap.exists():
        return False
    st = ap.stat()
    return _has_embedded_cover_cached(str(ap), st.st_mtime_ns, st.st_size)


def project_view(h: ProjectHandle) -> dict:
    from .align.calibration import check_issues, effective_line_starts, validate_anchors
    from .reading.prepare import capability_warnings

    p = h.project
    with h.lock:
        refresh_staleness(p)
        original = p.asset("original")
        duration = original.duration_ms if original else None
        eff = effective_line_starts(p.lyrics, p.calibration)
        cal_issues: list[Issue] = []
        if p.mode == "lrc":
            cal_issues = validate_anchors(p.lyrics, p.calibration, duration) + check_issues(p.calibration, doc=p.lyrics)
        mode_notice = None
        if p.mode == "plain" and any(ln.imported_start_ms is not None for ln in p.lyrics.lines):
            mode_notice = "普通模式：歌词中的 LRC 时间不会作为锚点使用"
        if p.mode == "lrc" and not eff:
            mode_notice = "LRC 增强模式需要带行时间的歌词：请补充时间或切换到普通模式"
        from .project.edits import manual_count

        results = [{
            "id": r.id, "created": r.created, "mode": r.mode, "stale": r.stale, "stale_reason": r.stale_reason,
            "coverage": r.coverage.model_dump(mode="json"), "parent_result_id": r.parent_result_id,
            "n_units": len(r.units), "n_failed": sum(1 for u in r.units if u.status != "ok"),
            "n_issues": len(r.issues), "n_manual": manual_count(r),
            "audio_role": r.snapshot.audio_role, "backend": r.backend.name,
        } for r in p.results]
        stems_ok = stems_current(p)
        # the 不参与分离 version: changes when the marks or their line times change, so the player
        # knows to reload the instrumental (whose playback keeps those vocals)
        keep_hash = _keep_render(h)[2]
        # a stem separated from a replaced original is listed but not usable
        # only the stem in use per role: earlier separations stay in project.audio (the
        # 注音与分离 page lists and switches them) but are never played or exported
        audio = {a.role: {"asset_id": a.id, "duration_ms": a.duration_ms, "sample_rate": a.sample_rate,
                          "available": a.path is not None and (a.role == "original" or stems_ok),
                          "outdated": a.role in ("vocals", "instrumental") and not stems_ok,
                          **({"keep_vocal_hash": keep_hash} if a.role == "instrumental" else {})}
                 for a in p.audio if a.role == "original" or a.active}
        try:
            cap = capability_warnings(p.lyrics, backend_languages(p))
        except Exception:
            cap = []
        return {
            "project": p.model_dump(mode="json"),
            "view": {
                "effective_starts": {k: {"ms": v[0], "kind": v[1]} for k, v in eff.items()},
                "calibration_issues": [i.model_dump(mode="json") for i in cal_issues],
                "mode_notice": mode_notice,
                "results": results,
                "capability_warnings": cap,
                "audio": audio,
                "picture": picture(h),
                "cover": song_source(p) is not None or _original_has_cover(h),
                "singer_markers": _marker_count(p),
            },
        }


def _marker_count(p) -> int:
    """How many lines start with singer names (the 演唱者 page can assign and remove them)."""
    from .lyrics.singers import detect_markers

    try:
        return len(detect_markers(p.lyrics))
    except Exception:
        return 0


# ---------------------------------------------------------------------------
# project settings
# ---------------------------------------------------------------------------


def update_settings(h: ProjectHandle, *, name: Optional[str] = None, mode: Optional[str] = None,
                    config: Optional[dict] = None, mix: Optional[dict] = None) -> None:
    """Mode switches keep all inputs and manual edits; results get staleness markers.

    Everything is checked before anything changes: a refused value never reaches the project."""
    if name is not None and not isinstance(name, str):
        raise ServiceError("项目名称必须是文字")
    if mode is not None and mode not in ("plain", "lrc"):
        raise ServiceError("模式只能是 plain 或 lrc")
    _check_finite(config, "对齐设置")
    with h.lock:
        p = h.project
        new_config = None
        if config:
            try:
                if config.get("model_id") is not None or config.get("model_revision") is not None:
                    config = {**config, "backend_auto": False}
                elif config.get("backend_auto") is True:
                    # The API can restore automatic selection with just this flag.
                    config = {**config, "backend": AlignConfig.automatic_backend(p.lyrics.language),
                              "model_id": None, "model_revision": None}
                elif "backend" in config and "backend_auto" not in config:
                    config = {**config, "backend_auto": False}
                new_config = AlignConfig.model_validate(_deep_merge(p.config.model_dump(mode="json"), config))
            except ValueError as e:
                raise ServiceError(f"对齐设置无效：{e}") from e
        new_mix = mix_settings(p.mix, mix) if mix else None
        if name is not None:
            p.name = name
        if mode is not None:
            p.mode = mode  # type: ignore[assignment]
        if new_config is not None:
            p.config = new_config
            if config and config.get("backend_auto"):
                _auto_backend_for(p)
        if new_mix is not None:
            p.mix = new_mix
        h.save()


def _check_finite(obj: Any, what: str) -> None:
    """NaN / infinity (which JSON bodies may carry) are refused: they cannot be saved."""
    if isinstance(obj, float) and not np.isfinite(obj):
        raise ServiceError(f"{what}中有无效的数值（NaN / 无穷大）")
    if isinstance(obj, dict):
        for v in obj.values():
            _check_finite(v, what)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            _check_finite(v, what)


def mix_settings(base: MixSettings, patch: Optional[dict]) -> MixSettings:
    """``base`` with the changes in ``patch``, every value checked (numbers within range, finite)."""
    from .models import MIX_LIMITS

    if patch is not None and not isinstance(patch, dict):
        raise ServiceError("混音设置必须是对象")
    patch = dict(patch or {})
    for k, (lo, hi) in MIX_LIMITS.items():
        if k not in patch:
            continue
        v = patch[k]
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not np.isfinite(v) or not lo <= v <= hi:
            unit = "%" if k.endswith("_pct") else ""
            raise ServiceError(f"混音设置 {k} 必须是 {lo:g}–{hi:g}{unit} 之间的数字")
    if "limiter" in patch and patch["limiter"] not in ("none", "normalize_peak"):
        raise ServiceError("防削波方式只能是 none 或 normalize_peak")
    return MixSettings.model_validate({**base.model_dump(), **patch})


def _deep_merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


# ---------------------------------------------------------------------------
# lyrics input
# ---------------------------------------------------------------------------


def parse_lyrics(h: ProjectHandle, text: str, *, origin: str = "paste", filename: Optional[str] = None,
                 mode: Optional[str] = None) -> dict:
    """Parse text into a preview; nothing in the project changes until apply."""
    from .lyrics.parse import LyricsFormatError, LyricsModeError, detect_format, parse_lyrics_text

    mode = mode or h.project.mode
    preview_id = new_id("pv")
    detected = detect_format(text, filename)
    if detected == "json-prepared":
        return _parse_prepared(h, text, origin, filename, mode)
    if detected in ("json-project", "json-alignment", "json-reading-patch"):
        where = {"json-project": "请使用“导入项目”", "json-alignment": "请使用“导入结果”",
                 "json-reading-patch": "请在“粘贴 AI 结果”处使用"}[detected]
        return {"preview_id": None, "detected": detected, "warnings": [], "doc": None, "extra_tracks": {},
                "error": f"这是 {detected} 文件，不是歌词；{where}", "route": detected}
    try:
        res = parse_lyrics_text(text, mode=mode, origin=origin, filename=filename)  # type: ignore[arg-type]
    except LyricsModeError as e:
        detected = detect_format(text, filename)
        return {"preview_id": None, "detected": detected, "warnings": [], "error": str(e), "doc": None,
                "extra_tracks": {}}
    except LyricsFormatError as e:
        return {"preview_id": None, "detected": "unknown", "warnings": [], "error": str(e), "doc": None,
                "extra_tracks": {}}
    h.previews[preview_id] = res
    return {"preview_id": preview_id, "detected": res.detected, "warnings": res.warnings, "error": None,
            "doc": res.doc.model_dump(mode="json"), "extra_tracks": {}}


def _parse_prepared(h: ProjectHandle, text: str, origin: str, filename: Optional[str], mode: str) -> dict:
    """``prepared.json`` (lyrics + readings) → preview; times kept only in LRC mode."""
    import hashlib
    import json

    from .lyrics.parse import ParseResult

    data = json.loads(text)
    try:
        doc = LyricsDoc.model_validate({k: data[k] for k in ("language", "meta", "lines", "embedded_offset_raw",
                                                            "embedded_shift_ms", "embedded_offset_note")
                                        if k in data})
    except Exception as e:
        return {"preview_id": None, "detected": "json-prepared", "warnings": [], "doc": None, "extra_tracks": {},
                "error": f"prepared.json 校验失败: {e}"}
    warnings = []
    has_times = any(ln.imported_start_ms is not None for ln in doc.lines)
    if mode == "plain" and has_times:
        for ln in doc.lines:
            ln.imported_start_ms = ln.imported_end_ms = None
        warnings.append("普通模式：只导入正文与读音，已忽略其中的行时间")
    if mode == "lrc" and not has_times:
        return {"preview_id": None, "detected": "json-prepared", "warnings": [], "doc": None, "extra_tracks": {},
                "error": "LRC 增强模式需要带行时间的歌词：请补充时间或切换到普通模式"}
    snap = SourceSnapshot(origin=origin, kind="readings", filename=filename, text=text,  # type: ignore[arg-type]
                          sha256=hashlib.sha256(text.encode("utf-8")).hexdigest())
    for ln in doc.lines:
        ln.source.source_id = snap.id
    res = ParseResult(doc=doc, warnings=warnings, detected="json-prepared", snapshot=snap)  # type: ignore[arg-type]
    preview_id = new_id("pv")
    h.previews[preview_id] = res
    return {"preview_id": preview_id, "detected": "json-prepared", "warnings": warnings, "error": None,
            "doc": doc.model_dump(mode="json"), "extra_tracks": {}}


def import_result_json(h: ProjectHandle, text: str) -> AlignmentResult:
    """Import an ``alignment.json`` (e.g. shared by someone) as a non-active result.

    Only accepted when its units refer to the current lyrics; staleness is
    recomputed so a result made from different inputs is clearly marked.
    """
    try:
        r = AlignmentResult.model_validate_json(text)
    except Exception as e:
        raise ServiceError(f"对齐结果 JSON 校验失败: {e}") from e
    known = {u.id for ln in h.project.lyrics.lines for u in ln.units()}
    unknown = [u.unit_id for u in r.units if u.unit_id not in known]
    if unknown:
        raise ServiceError(f"结果中有 {len(unknown)} 个单元不属于当前歌词（读音分组或歌词不同），无法导入")
    with h.lock:
        if any(x.id == r.id for x in h.project.results):
            r.id = new_id("r")
        r.stats["imported"] = True
        h.project.results.append(r)
        refresh_staleness(h.project)
        h.save()
    return r


def _auto_backend_for(p: Project) -> list[str]:
    """Follow the lyrics' language: the ja-only default cannot read pinyin / Jyutping.

    Only the untouched default is switched — an explicitly picked backend or model id is the
    user's call, and ``capability_warnings`` still tells them when it does not fit.
    """
    from .reading.prepare import LANG_NAMES

    cfg, lang = p.config, p.lyrics.language
    if (not cfg.backend_auto or cfg.model_id is not None or cfg.model_revision is not None
            or cfg.backend not in ("mms-ja", "mms-mixed")):
        return []
    want = AlignConfig.automatic_backend(lang)
    if cfg.backend == want:
        return []
    cfg.backend = want
    return [f"歌词语言为{LANG_NAMES.get(lang, lang)}，对齐后端已切换为 {want}（中文/粤语按日语拍节转写送入模型）"]


def apply_lyrics(h: ProjectHandle, preview_id: str, *, prepare: bool = True) -> list[str]:
    res = h.previews.pop(preview_id, None)
    if res is None:
        raise ServiceError("预览已失效，请重新解析")
    with h.lock:
        p = h.project
        doc: LyricsDoc = res.doc
        if res.snapshot is not None:
            p.sources.append(res.snapshot)
        extra = getattr(res, "extra_tracks", None) or {}
        old_doc = p.lyrics
        p.lyrics = doc
        messages: list[str] = []
        if prepare:
            messages += prepare_readings_locked(p)
        messages += _auto_backend_for(p)
        messages += _calibration_for_new_lyrics(p, old_doc)
        h.save()
        return messages + [f"可配对的附加歌词轨: {', '.join(extra)}"] if extra else messages


def _timed_signature(doc: LyricsDoc) -> list[tuple]:
    return [(ln.text, ln.imported_start_ms) for ln in doc.lines if ln.imported_start_ms is not None]


def _calibration_for_new_lyrics(p: Project, old: LyricsDoc) -> list[str]:
    """The calibration was made for the old lyrics' times.  Line ids are positional (L0001 …),
    so a line only keeps meaning the same thing when its text *and* imported time are unchanged.

    * identical timed lines (and [offset]): nothing changes;
    * otherwise the calibration is no longer confirmed; the reference mark and check marks stay
      only on lines that are still the same; the shift is kept when the reference line is still
      the same or most timed lines are unchanged (e.g. one typo fixed), else reset to 0
      (a different LRC); the old state stays in the history (undo).
    """
    from .align import calibration as C

    cal = p.calibration
    new = p.lyrics
    if _timed_signature(old) == _timed_signature(new) and old.embedded_shift_ms == new.embedded_shift_ms:
        C.recheck(cal, new)
        return []
    if cal.user_shift_ms == 0 and not cal.confirmed and not cal.checks and cal.reference_line_id is None:
        return []

    def same(line_id: Optional[str]) -> bool:
        if line_id is None:
            return False
        try:
            a, b = old.line(line_id), new.line(line_id)
        except KeyError:
            return False
        return (a.text, a.imported_start_ms) == (b.text, b.imported_start_ms)

    old_sig = _timed_signature(old)
    new_sig = _timed_signature(new)
    kept = sum(1 for x in new_sig if x in set(old_sig))
    similar = bool(new_sig) and kept / len(new_sig) >= 0.8 and old.embedded_shift_ms == new.embedded_shift_ms
    newcal = C._with_history(cal, "lyrics_changed")
    newcal.confirmed = False
    msgs = []
    if not same(cal.reference_line_id):
        newcal.reference_line_id = None
        newcal.marked_ms = None
    if cal.user_shift_ms and not (same(cal.reference_line_id) or similar):
        newcal.user_shift_ms = 0
        msgs.append(f"歌词已更换：原来的整体偏移（{cal.user_shift_ms:+d} ms）属于旧歌词，已重置为 0；请重新校准首音"
                    "（可撤销）")
    elif cal.confirmed:
        msgs.append("歌词已更换：请重新确认首音校准")
    newcal.checks = [c for c in cal.checks if same(c.line_id)]
    p.calibration = C.recheck(newcal, new)
    return msgs


def prepare_readings_locked(p: Project, overwrite_rule: bool = True) -> list[str]:
    from .reading.prepare import prepare_doc

    rep = prepare_doc(p.lyrics, overwrite_rule=overwrite_rule)
    return list(rep.messages)


def prepare_readings(h: ProjectHandle, overwrite_rule: bool = True) -> dict:
    from .reading.prepare import prepare_doc

    with h.lock:
        rep = prepare_doc(h.project.lyrics, overwrite_rule=overwrite_rule)
        rep.messages.extend(_auto_backend_for(h.project))
        h.save()
        return asdict(rep)


def set_lyrics_language(h: ProjectHandle, lang: str) -> list[str]:
    """Sing the document in another language: rule readings are re-derived, manual ones are kept."""
    from .reading.prepare import LANG_NAMES, READING_LANGS, prepare_doc, set_doc_language

    if lang not in (*READING_LANGS, "en", "other"):
        raise ServiceError(f"未知的歌词语言 {lang!r}；可用：{', '.join((*READING_LANGS, 'en', 'other'))}")
    with h.lock:
        p = h.project
        if p.lyrics.language == lang:
            messages = _auto_backend_for(p)
            if messages:
                h.save()
            return messages
        set_doc_language(p.lyrics, lang)
        rep = prepare_doc(p.lyrics, overwrite_rule=True)
        messages = [f"语言已改为{LANG_NAMES.get(lang, lang)}，{len(rep.prepared)} 行规则读音已重新生成"]
        messages.extend(rep.messages)
        messages.extend(_auto_backend_for(p))
        h.save()
        return messages


def fetch_translation(h: ProjectHandle) -> int:
    """Fetch the translation track from the platform the lyrics came from and pair it."""
    from .lyrics.fetch import fetch_song as _fetch

    src = next((x for x in reversed(h.project.sources) if x.origin in ("netease", "qq") and x.platform_song_id), None)
    if src is None:
        raise ServiceError("歌词不是从网易云 / QQ 音乐获取的；请在“音频与歌词”页粘贴翻译进行配对")
    song = _fetch(src.origin, src.platform_song_id)
    text = song.tracks.get("translation")
    if not text or not text.strip():
        raise ServiceError("平台没有提供这首歌的翻译")
    prev = preview_track(h, text, "translation")
    pairs = [{"line_id": x["line_id"], "text": x["text"]} for x in prev["pairs"] if (x.get("text") or "").strip()]
    if not pairs:
        raise ServiceError("翻译和歌词对不上")
    apply_track(h, "translation", pairs)
    return len(pairs)


def preview_track(h: ProjectHandle, text: str, kind: str) -> dict:
    from .lyrics.pairing import pair_track

    prev = pair_track(h.project.lyrics, text, kind=kind)  # type: ignore[arg-type]
    return {
        "kind": kind,
        "pairs": [asdict(x) for x in prev.pairs],
        "unmatched_line_ids": prev.unmatched_line_ids,
        "unmatched": [t.text for t in prev.unmatched_texts],
    }


def apply_track(h: ProjectHandle, kind: str, pairs: list[dict]) -> None:
    from .lyrics.pairing import apply_pairs

    with h.lock:
        h.project.lyrics = apply_pairs(h.project.lyrics, [(x["line_id"], x["text"]) for x in pairs], kind=kind)  # type: ignore[arg-type]
        h.save()


def fetch_link(text: str) -> dict:
    from .lyrics.fetch import fetch_lyrics_from_link
    from .lyrics.fetch.types import CollectionListing

    out = fetch_lyrics_from_link(text)
    if isinstance(out, CollectionListing):
        return {"kind": "collection", "platform": out.platform, "title": out.title,
                "songs": [asdict(s) for s in out.songs]}
    return {"kind": "song", "song": _song_dict(out)}


def fetch_song(platform: str, song_id: str) -> dict:
    from .lyrics.fetch import fetch_song as _fetch

    return {"kind": "song", "song": _song_dict(_fetch(platform, song_id))}


def _song_dict(song) -> dict:
    d = asdict(song)
    return d


def parse_from_song(h: ProjectHandle, platform: str, song_id: str, *, mode: Optional[str] = None,
                    song=None) -> dict:
    """Fetch lyrics of one song and parse its original track into a preview.

    ``mode`` parses for another mode than the project's (nothing in the project changes);
    ``song`` reuses a song already fetched."""
    from .lyrics.fetch import fetch_song as _fetch
    from .lyrics.parse import LyricsModeError, parse_lyrics_text

    song = song or _fetch(platform, song_id)
    original = song.tracks.get("original")
    if not original:
        return {"preview_id": None, "detected": "unknown", "warnings": [], "doc": None, "extra_tracks": {},
                "error": "该歌曲没有可用的原文歌词，请手动输入"}
    snap = song.to_snapshot("original")
    try:
        res = parse_lyrics_text(original, mode=mode or h.project.mode, origin=platform, source_id=snap.id)
    except LyricsModeError as e:
        return {"preview_id": None, "detected": "plain", "warnings": [], "doc": None, "error": str(e),
                "extra_tracks": {k: v for k, v in song.tracks.items() if k != "original"}}
    res.snapshot = snap
    doc = res.doc
    doc.meta.title = doc.meta.title or song.title
    doc.meta.artist = doc.meta.artist or ", ".join(song.artists) or None
    doc.meta.album = doc.meta.album or song.album
    doc.meta.duration_ms = doc.meta.duration_ms or song.duration_ms
    extra = {k: v for k, v in song.tracks.items() if k != "original" and v}
    res.extra_tracks = extra  # type: ignore[attr-defined]
    preview_id = new_id("pv")
    h.previews[preview_id] = res
    warnings = list(res.warnings) + list(song.notes)
    if not song.has_timestamps.get("original"):
        warnings.append("平台只提供了无时间歌词；不会生成伪 LRC")
    return {"preview_id": preview_id, "detected": res.detected, "warnings": warnings, "error": None,
            "doc": doc.model_dump(mode="json"), "extra_tracks": extra,
            "song": {k: v for k, v in _song_dict(song).items() if k != "tracks"}}


# ---------------------------------------------------------------------------
# line editing
# ---------------------------------------------------------------------------


def _voice_name(value: str) -> str:
    name = value.strip()
    if not name or len(name) > 32 or not name.isprintable():
        raise ServiceError("声部名称需为 1 到 32 个可显示字符")
    return name


def set_line_voices(h: ProjectHandle, line_ids: list[str], voice: str) -> None:
    with h.lock:
        name = _voice_name(voice)
        lines = [_line(h, lid) for lid in dict.fromkeys(line_ids)]
        if not lines or not all(line.is_sung for line in lines):
            raise ServiceError("只能为参与演唱的歌词行设置声部")
        for line in lines:
            line.voice = name
        h.save()


def update_line(h: ProjectHandle, line_id: str, **fields: Any) -> None:
    from .lyrics.parse import normalize_text
    from .reading.prepare import prepare_line

    with h.lock:
        ln = _line(h, line_id)
        if fields.get("text") is not None:
            # same canonical kana as imported text (composed, full width); one line only
            fields["text"] = normalize_text(str(fields["text"])).replace("\n", " ").strip()
        text_changed = "text" in fields and fields["text"] is not None and fields["text"] != ln.text
        old_text = ln.text
        if fields.get("voice") is not None:
            fields["voice"] = _voice_name(fields["voice"])
        for k in ("text", "sing", "kind", "translation", "voice", "keep_vocal"):
            if k in fields and fields[k] is not None:
                setattr(ln, k, fields[k])
        if text_changed:
            from .lyrics.singers import remap

            remap(ln, old_text)  # who sings which characters follows the edit
        if "countdown" in fields and fields["countdown"] is not None:
            # karaoke display only: "auto" = the style's rules, "on" / "off" = this line always / never
            v = fields["countdown"]
            if v not in ("auto", "on", "off"):
                raise ServiceError("countdown 只能是 auto / on / off")
            ln.countdown = None if v == "auto" else v == "on"
        if text_changed or (ln.is_sung and not ln.units()):
            # a line switched back to a sung lyric (or edited) is prepared now, in the project:
            # an alignment must never refer to units the project does not have
            prepare_line(ln, h.project.lyrics.language)
        h.save()


def _line(h: ProjectHandle, line_id: str):
    try:
        return h.project.lyrics.line(line_id)
    except KeyError:
        raise ServiceError(f"没有歌词行 {line_id}") from None


def merge_lines(h: ProjectHandle, line_ids: list[str]) -> None:
    from .lyrics.pairing import merge_lines as _merge
    from .reading.prepare import prepare_doc

    with h.lock:
        h.project.lyrics = _merge(h.project.lyrics, line_ids)
        prepare_doc(h.project.lyrics, overwrite_rule=False)
        h.save()


def set_lines_keep_vocal(h: ProjectHandle, line_ids: list[str], keep: bool) -> None:
    """Mark lines 不参与分离 / back.  Only what the accompaniment output keeps: the original
    sound over these lines stays in the instrumental, so the separation does not remove that
    vocal.  Alignment and readings are untouched."""
    with h.lock:
        for line_id in line_ids:
            _line(h, line_id).keep_vocal = bool(keep)
        h.save()


def delete_line(h: ProjectHandle, line_id: str) -> None:
    """Remove one line (e.g. an LRC's closing "(終わり)" that is not sung).  A timed line still marks
    where the sung line before it ends: that line gets its time as its end, unless it has one.  The
    calibration keeps its shift; marks on the line go."""
    with h.lock:
        doc = h.project.lyrics
        ln = _line(h, line_id)
        i = doc.lines.index(ln)
        prev = doc.lines[i - 1] if i > 0 else None
        if (prev is not None and ln.imported_start_ms is not None and prev.is_sung
                and prev.imported_end_ms is None
                and (prev.imported_start_ms is None or prev.imported_start_ms < ln.imported_start_ms)):
            prev.imported_end_ms = ln.imported_start_ms
        del doc.lines[i]
        cal = h.project.calibration
        if cal.reference_line_id == line_id:
            cal.reference_line_id = None
        cal.checks = [c for c in cal.checks if c.line_id != line_id]
        h.save()


def split_line(h: ProjectHandle, line_id: str, at: int) -> None:
    from .lyrics.pairing import split_line as _split
    from .reading.prepare import prepare_doc

    with h.lock:
        h.project.lyrics = _split(h.project.lyrics, line_id, at)
        prepare_doc(h.project.lyrics, overwrite_rule=False)
        h.save()


def set_line_anchor(h: ProjectHandle, line_id: str, abs_ms: Optional[int], hard: bool = True,
                    tolerance_ms: int = 80) -> None:
    with h.lock:
        ln = _line(h, line_id)
        if abs_ms is None:
            ln.anchor = None
        else:
            if abs_ms < 0:
                raise ServiceError("锚点不能为负")
            orig = h.project.asset("original")
            if orig and abs_ms > orig.duration_ms:
                raise ServiceError("锚点超出音频长度")
            ln.anchor = LineAnchor(abs_ms=int(abs_ms), hard=hard, tolerance_ms=int(tolerance_ms))
        h.save()


def set_segment_reading(h: ProjectHandle, line_id: str, segment_id: str, reading: str,
                        units: Optional[list[str]] = None, confirm: bool = True, ruby: Optional[str] = None,
                        apply_same: bool = False, ruby_script: Optional[str] = None,
                        ruby_text: Optional[str] = None, align_mode: Optional[str] = None) -> int:
    from .reading.japanese import has_latin
    from .reading.prepare import set_same_surface_readings, set_segment_reading as _set

    with h.lock:
        ln = _line(h, line_id)
        previous = next((s for s in ln.segments if s.id == segment_id), None)
        if previous is None:
            raise ServiceError(f"没有这个片段：{segment_id}")
        previous_reading, previous_lang = previous.reading or "", previous.lang
        try:
            seg = _set(
                ln, segment_id, reading, units, source="manual", confirm=confirm, ruby=ruby,
                ruby_script=ruby_script, ruby_text=ruby_text, align_mode=align_mode,
            )
            match_langs = ("en", "ja") if has_latin(seg.surface) else None
            n = set_same_surface_readings(h.project.lyrics, surface=seg.surface, lang=previous_lang,
                                          previous_reading=previous_reading, reading=reading, units=units, confirm=confirm, ruby=ruby,
                                          skip_id=segment_id, ruby_script=ruby_script,
                                          ruby_text=ruby_text, align_mode=align_mode,
                                          match_langs=match_langs) if apply_same else 0
        except (KeyError, ValueError) as e:
            raise ServiceError(str(e)) from e
        h.save()
    return n


def _commit_word_groups(h: ProjectHandle, line, segments) -> None:
    from .reading.word_edit import equivalent_units

    p = h.project
    # Preserve only current results with the identical acoustic input. Unrelated
    # stale results cannot become current as a side effect of editing this line.
    current = ([r for r in p.results if not staleness(p, r)]
               if equivalent_units(line.segments, segments) else [])
    line.segments = segments
    if current:
        revision = p.lyrics.reading_revision()
        detail = p.lyrics.detail_revision(p.mode)
        owners = {u.id: s.id for s in segments for u in s.units}
        for r in current:
            r.snapshot.lyrics_reading_revision = revision
            r.stats["detail_revision"] = detail
            for group in [r.units, *(c.units for c in r.candidates if c.line_id == line.id)]:
                for timing in group:
                    if timing.line_id == line.id and timing.unit_id in owners:
                        timing.segment_id = owners[timing.unit_id]
    refresh_staleness(p)
    h.save()


def set_line_words(h: ProjectHandle, line_id: str, expected: list[dict], words: list[dict]) -> None:
    from .reading.word_edit import apply_word_edit

    with h.lock:
        line = _line(h, line_id)
        draft = line.model_copy(deep=True)
        try:
            apply_word_edit(draft, expected, words)
        except ValueError as e:
            raise ServiceError(str(e)) from e
        old = line.segments
        _commit_word_groups(h, line, draft.segments)
        h.previews["words:" + line_id] = (old, [s.model_dump(mode="json") for s in line.segments])


def restore_line_words(h: ProjectHandle, line_id: str, expected: list[dict], restore: list[dict]) -> None:
    with h.lock:
        line = _line(h, line_id)
        key = "words:" + line_id
        undo = h.previews.get(key)
        if not undo or undo[1] != expected or [s.model_dump(mode="json") for s in line.segments] != expected:
            raise ServiceError("歌词已被其他操作修改或撤销记录已过期，请重新打开编辑器")
        old = undo[0]
        if [s.model_dump(mode="json") for s in old] != restore or "".join(s.surface for s in old) != line.text:
            raise ServiceError("只能恢复本行上一次保存的内容")
        _commit_word_groups(h, line, old)
        h.previews.pop(key, None)


def set_segment_hidden(h: ProjectHandle, line_id: str, segment_id: str, hidden: bool) -> None:
    """Show (or hide) a segment without a reading: brackets the AI took for a reading (宿敵(ライバル))."""
    with h.lock:
        ln = _line(h, line_id)
        seg = next((s for s in ln.segments if s.id == segment_id), None)
        if seg is None:
            raise ServiceError(f"没有这个片段：{segment_id}")
        if hidden and seg.units:
            raise ServiceError("有读音的片段是要唱的，不能隐藏")
        seg.hidden = hidden
        h.save()


def confirm_all_readings(h: ProjectHandle) -> int:
    """Confirm every uncertain segment (读音与发音单元的一键确认): the readings stay as they
    are and are locked like a manual confirmation, so rules / AI never overwrite them."""
    with h.lock:
        n = 0
        for ln in h.project.lyrics.lines:
            for seg in ln.segments:
                if seg.uncertain and not seg.confirmed:
                    seg.confirmed = True
                    n += 1
        if n:
            h.save()
        return n


# ---------------------------------------------------------------------------
# AI round trip
# ---------------------------------------------------------------------------


def ai_prompt(h: ProjectHandle, line_ids: Optional[list[str]] = None) -> dict:
    from . import settings as app_settings
    from .reading.ai import build_prompt

    with h.lock:
        bundle = build_prompt(h.project.lyrics, line_ids, lang=h.project.lyrics.language,
                              lang_hint=app_settings.load().ai.lang_hint)
        h.project.ai_roundtrips.append(bundle.roundtrip)
        h.save()
        return {"prompt": bundle.prompt, "snapshot_id": bundle.snapshot_id, "roundtrip_id": bundle.roundtrip.id}


def ai_validate(h: ProjectHandle, text: str) -> dict:
    from .reading.ai import PatchParseError, extract_json, validate_patch

    try:
        obj = extract_json(text)
    except PatchParseError as e:
        raise ServiceError(f"无法解析 AI 结果: {e}") from e
    with h.lock:
        report = validate_patch(h.project.lyrics, obj, h.project.ai_roundtrips)
        rt = _roundtrip_for(h.project, obj)
        if rt is not None:
            rt.response_raw = text[:500_000]
            rt.status = "validated"
            # the prompt's per-line reading hashes stay: a later validation of the same snapshot
            # must still see readings changed since the prompt
            rt.report = {**{k: v for k, v in rt.report.items() if k in ("line_hashes", "line_texts")},
                         "validation": report.to_dict()}
        report_id = new_id("rep")
        h.previews[report_id] = (report, rt.id if rt else None)
        h.save()
        return {"report_id": report_id, "report": report.to_dict()}


def ai_auto(h: ProjectHandle, line_ids: Optional[list[str]] = None, *, cfg=None,
            cancel: Optional[CancelToken] = None,
            progress: Optional[Callable[[float, str], None]] = None) -> dict:
    """AI readings without copy/paste: the same prompt is sent as one message to
    the configured CLI / API and the reply goes through the same validation.

    Nothing is applied here; the caller previews and applies the report like a
    pasted reply.  One retry is made when the reply is unusable, quoting the
    problems found.
    """
    from . import settings as app_settings
    from .reading.ai import PatchParseError, extract_json
    from .reading.llm import LlmError, ask

    cfg = cfg or app_settings.load().ai
    prog = progress or (lambda f, m="": None)
    out = ai_prompt(h, line_ids)
    prompt = out["prompt"]
    label = {"claude": "Claude Code", "codex": "Codex", "openai": "API"}.get(cfg.provider, cfg.provider)
    attempts: list[dict] = []
    result: Optional[dict] = None
    for attempt in range(2):
        prog(0.05 + 0.45 * attempt, f"等待 {label} 回复…")

        def waiting(s: float, a=attempt) -> None:
            prog(min(0.45 + 0.45 * a, 0.05 + 0.45 * a + s / 400), f"等待 {label} 回复 · {int(s)} 秒")

        try:
            reply = ask(cfg, prompt, cancel=cancel, on_wait=waiting)
        except LlmError as e:
            raise ServiceError(str(e)) from e
        attempts.append({"provider": reply.provider, "model": reply.model, "elapsed_s": reply.elapsed_s,
                         "cost_usd": reply.cost_usd})
        problems: list[str] = []
        try:
            extract_json(reply.text)
            result = ai_validate(h, reply.text)
            rep = result["report"]
            problems = list(rep.get("errors") or [])
            bad = [lr for lr in rep.get("lines", []) if lr.get("status") in ("invalid", "unknown_line", "duplicate")]
            problems += [f"{lr['line_id']}: {'; '.join(lr.get('reasons') or [])}" for lr in bad]
            if rep.get("missing_line_ids"):
                problems.append("缺少这些行：" + ", ".join(rep["missing_line_ids"]))
        except (PatchParseError, ServiceError) as e:
            problems = [f"回复不是可解析的 JSON：{e}"]
        if not problems or attempt == 1:
            break
        prompt = (out["prompt"] + "\n\n上一次的回复有以下问题，请修正后重新输出完整的 JSON（所有行，不要省略）：\n"
                  + "\n".join(f"- {p}" for p in problems[:30]))
    if result is None:
        raise ServiceError("AI 两次回复都无法解析为注音 JSON，请改用网页聊天或检查模型")
    prog(1.0, "完成")
    result["meta"] = {"provider": cfg.provider, "attempts": attempts,
                      "cost_usd": round(sum(a["cost_usd"] or 0 for a in attempts), 4)
                      if any(a["cost_usd"] is not None for a in attempts) else None}
    return result


def _roundtrip_for(p: Project, obj: Any) -> Optional[AiRoundtrip]:
    snap = obj.get("snapshot") if isinstance(obj, dict) else None
    for rt in reversed(p.ai_roundtrips):
        if snap and rt.snapshot_id == snap:
            return rt
    return None


def ai_apply(h: ProjectHandle, report_id: str, line_ids: Optional[list[str]] = None) -> dict:
    from .reading.ai import apply_patch

    item = h.previews.get(report_id)
    if item is None:
        raise ServiceError("校验报告已失效，请重新粘贴 AI 结果")
    report, rt_id = item
    if isinstance(rt_id, dict):
        raise ServiceError("请通过听音注音预览应用听音识别结果")
    with h.lock:
        new_doc, summary = apply_patch(h.project.lyrics, report, include_line_ids=line_ids)
        if summary.get("conflicts"):
            raise ServiceError("报告已过期：校验后歌词、读音或语言已修改，请重新校验 AI 结果")
        h.project.lyrics = new_doc
        for rt in h.project.ai_roundtrips:
            if rt.id == rt_id:
                rt.status = "applied"
                from .models import utcnow

                rt.applied_at = utcnow()
        h.save()
        return summary if isinstance(summary, dict) else {"summary": summary}


def run_audio_readings(
    h: ProjectHandle,
    *,
    line_ids: Optional[list[str]] = None,
    scope: str = "all",
    preset: Optional[str] = None,
    device: Optional[str] = None,
    audio_role: Optional[str] = None,
    use_ctc_verify: bool = True,
    cancel: Optional[CancelToken] = None,
    progress: Optional[Callable[[float, str], None]] = None,
    transcribe_fn: Optional[Callable[[np.ndarray], str]] = None,
    backend=None,
) -> dict:
    from . import settings as app_settings
    from .reading.audio_reading import analyze_audio_readings

    s = app_settings.load().simple
    return analyze_audio_readings(
        h,
        line_ids=line_ids,
        scope=scope,
        preset=preset or s.asr_preset,
        device=device or s.asr_device,
        audio_role=audio_role,
        use_ctc_verify=use_ctc_verify,
        cancel=cancel,
        progress=progress,
        transcribe_fn=transcribe_fn,
        backend=backend,
    )


def apply_audio_readings(
    h: ProjectHandle,
    report_id: str,
    line_ids: Optional[list[str]] = None,
    segment_overrides: Optional[dict[str, dict[str, str]]] = None,
) -> dict:
    """Apply an audio-reading report (``reading_source="asr"``), with optional inline user overrides."""
    from .reading.ai import apply_patch, audio_line_fingerprint
    from .reading.audio_reading import current_preview_windows, preview_tracks
    from .reading.japanese import is_kana_text, keeps_katakana, split_morae, to_hiragana
    from .reading.prepare import set_segment_reading as _set_seg

    overrides = segment_overrides or {}
    with h.lock:
        item = h.previews.get(report_id)
        if item is None:
            raise ServiceError("听音注音报告已失效，请重新运行听音识别")
        report, context = item
        if not isinstance(context, dict) or "line_fingerprints" not in context:
            raise ServiceError("听音注音报告缺少歌词快照，请重新运行听音识别")
        if preview_tracks(h.project, context["audio_role"]) != context["tracks"]:
            raise ServiceError("听音注音使用的音轨已切换或时间偏移已修改，请重新运行听音识别")
        windows = current_preview_windows(h.project, context)
        lines = {ln.id: ln for ln in h.project.lyrics.lines}
        wanted = set(line_ids) if line_ids is not None else set(context["line_fingerprints"])
        applicable = {lr.line_id for lr in report.lines if lr.status == "ok"}
        conflicts = sorted(lid for lid in wanted if lid not in applicable or lid not in lines
                           or windows.get(lid) != context["windows"].get(lid)
                           or audio_line_fingerprint(lines[lid]) != context["line_fingerprints"].get(lid))
        valid_ids = wanted - set(conflicts)
        new_doc, summary = apply_patch(
            h.project.lyrics,
            report,
            include_line_ids=list(valid_ids),
            reading_source="asr",
        )
        # Apply any inline reading edits made in the preview dialog
        if overrides:
            lines_by_id = {ln.id: ln for ln in new_doc.lines}
            applied_set = set(summary.get("applied", []))
            unchanged_set = set(summary.get("unchanged", []))
            for lid, seg_map in overrides.items():
                if lid not in valid_ids:
                    continue
                ln = lines_by_id.get(lid)
                if ln is None or not isinstance(seg_map, dict):
                    continue
                for idx_key, raw_reading in seg_map.items():
                    try:
                        sidx = int(idx_key)
                    except (TypeError, ValueError):
                        continue
                    if not (0 <= sidx < len(ln.segments)):
                        continue
                    seg = ln.segments[sidx]
                    if seg.confirmed or seg.reading_source == "manual":
                        continue
                    val = (raw_reading or "").strip()
                    if not val:
                        continue
                    if seg.lang == "ja":
                        if not is_kana_text(val):
                            raise ServiceError(f"片段「{seg.surface}」的读音必须是假名（{val}）")
                        kata = keeps_katakana(seg.surface, val)
                        hira = to_hiragana(val)
                        units = [m.text for m in split_morae(hira)]
                        _set_seg(ln, seg.id, val, units, source="manual", confirm=True)
                        seg.katakana = kata
                    else:
                        _set_seg(ln, seg.id, val, None, source="manual", confirm=True)
                    if lid not in applied_set:
                        applied_set.add(lid)
                        unchanged_set.discard(lid)
            summary = {
                **summary,
                "applied": list(applied_set),
                "unchanged": [x for x in unchanged_set if x not in applied_set],
            }
        h.project.lyrics = new_doc
        summary["conflicts"] = conflicts
        refresh_staleness(h.project)
        h.previews.pop(report_id, None)
        h.save()
        return summary if isinstance(summary, dict) else {"summary": summary}


# ---------------------------------------------------------------------------
# audio
# ---------------------------------------------------------------------------


def add_audio(h: ProjectHandle, src_path: Path, role: str, filename: Optional[str] = None,
              source_kind: str = "upload") -> AudioAsset:
    """Add original audio or an existing stem (stems get a sync check)."""
    from .audio.io import import_asset

    if role not in ("original", "vocals", "instrumental"):
        raise ServiceError("音轨角色只能是 original / vocals / instrumental")
    src = AudioSource(kind=source_kind, filename=filename or Path(src_path).name)  # type: ignore[arg-type]
    asset = import_asset(src_path, role, h.assets_dir, src, project_dir=h.dir)  # type: ignore[arg-type]
    # the sync check decodes whole files: done before taking the project lock, which views and edits
    # of this project wait for
    checked = None
    if role != "original":
        with h.lock:
            orig0 = h.project.asset("original")
        if orig0 is not None:
            checked = (orig0.sha256, _sync_report(h, orig0, asset))
    with h.lock:
        p = h.project
        if role != "original":
            orig = p.asset("original")
            if orig is None:
                asset.source.notes.append("导入时没有原曲，无法检查同步")
            else:
                asset.sync_report = checked[1] if checked and checked[0] == orig.sha256 \
                    else _sync_report(h, orig, asset)  # the original changed meanwhile: check again
                asset.sync_checked = True
                asset.source.parent_sha256 = orig.sha256
        if role == "original":
            # a new original invalidates stems derived from another original
            replaced = [a.path for a in p.audio if a.role == role]
            p.audio = [a for a in p.audio if a.role != role]
            for a in p.audio:
                if a.source.parent_sha256 and a.source.parent_sha256 != asset.sha256:
                    a.source.notes.append("原曲已更换：此音轨对应旧原曲")
        else:
            # imported stems join the history: earlier ones stay on disk, just deactivated
            replaced = []
            for a in p.audio:
                if a.role == role:
                    a.active = False
        p.audio.append(asset)
        h.save()
        drop_replaced(h, replaced)
    return asset


def add_media(h: ProjectHandle, src_path: Path, role: str, filename: Optional[str] = None,
              source_kind: str = "upload") -> AudioAsset:
    """Add audio, or a video whose first audio track is extracted and used.

    A video uploaded as the original is kept (content-addressed) so a
    reduced-vocal version can be muxed later; any other upload clears it.
    """
    import hashlib
    import tempfile

    from .audio.io import file_sha256
    from .audio.video import audio_offset_s, extract_audio, is_video, probe_media

    src_path = Path(src_path)
    name = filename or src_path.name
    if not is_video(src_path):
        asset = add_audio(h, src_path, role, filename=name, source_kind=source_kind)
        if role == "original" and h.project.video is not None:
            with h.lock:
                old = h.project.video.path
                h.project.video = None
                h.save()
                drop_replaced(h, [old])
        return asset

    info = probe_media(src_path)
    with tempfile.TemporaryDirectory() as td:
        flac = extract_audio(src_path, Path(td) / (Path(name).stem or "audio"))
        asset = add_audio(h, flac, role, filename=f"{Path(name).stem}（视频音轨）.flac", source_kind=source_kind)
    asset.source.notes.append(f"从视频 {name} 提取的音轨（{info.get('audio_codec')}）")
    video = None
    if role == "original":
        sha = file_sha256(src_path)
        ext = src_path.suffix.lower() or ".mp4"
        dest = h.assets_dir / f"{sha}{ext}"
        if not dest.exists():
            h.assets_dir.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src_path, dest)
        video = VideoAsset(
            sha256=sha, path=f"assets/{dest.name}", filename=name, container=ext,
            duration_ms=info["duration_ms"], width=info.get("width"), height=info.get("height"),
            fps=info.get("fps"), video_codec=info.get("video_codec"), audio_codec=info.get("audio_codec"),
            audio_offset_s=audio_offset_s(info), audio_sha256=asset.sha256, upright=True,
        )
    with h.lock:
        old = h.project.video.path if role == "original" and h.project.video is not None else None
        if role == "original":
            h.project.video = video
        h.save()
        drop_replaced(h, [old])
    return asset


def export_video(h: ProjectHandle, settings: dict, cancel: Optional[CancelToken] = None) -> dict:
    """Mux the reduced-vocal mix under the original video's picture."""
    import tempfile

    from .audio.video import mux_audio

    video = h.project.video
    orig = h.project.asset("original")
    if video is None:
        raise ServiceError("项目中没有视频：请在“音频与歌词”中上传视频作为原曲")
    if orig is None or orig.sha256 != video.audio_sha256:
        raise ServiceError("当前原曲不是从该视频提取的，无法合成视频")
    vpath = store.asset_abspath(h.dir, video.path)
    if vpath is None or not vpath.exists():
        raise ServiceError("视频文件缺失，请重新上传视频")
    with tempfile.TemporaryDirectory() as td:
        mix = export_mix(h, settings, Path(td) / "mix.wav", cancel=cancel)
        s = h.project.mix
        stem = Path(video.filename or "video").stem
        # the extension is added by mux_audio (a name with dots, "My.Song", stays whole)
        named = export_path(h, f"{stem}-vocal{int(round(s.vocal_keep_pct))}", video.container or ".mp4")
        base = named.with_name(named.name[: -len(video.container or ".mp4")])
        out = mux_audio(vpath, Path(mix["path"]), base, offset_s=video.audio_offset_s, container=video.container,
                        cancel=cancel)
    return {"filename": out.name, "report": {**mix["report"], "video": {"container": out.suffix,
            "audio_offset_s": video.audio_offset_s, "video_codec": video.video_codec, "copied_video": True}}}


def offvocal_video(h: ProjectHandle, *, cancel: Optional[CancelToken] = None,
                   progress: Optional[Callable[[float, str], None]] = None) -> dict:
    """只分离人声模式的产物：原视频画面 + 分离出的伴奏，不烧字幕（与 export_video 不同，这里
    不要求原曲来自该视频——分离可能用的是上传的独立音源）。没有视频时导出伴奏音频（m4a）。"""
    import subprocess
    import tempfile

    from .audio.io import ffmpeg_path
    from .audio.video import mux_audio

    _, inst = require_stems(h, "导出伴奏")
    if progress:
        progress(0.1, "读取伴奏")
    stem = _export_stem(h)
    video = h.project.video
    with tempfile.TemporaryDirectory() as td:
        inst_path = _instrumental_with_keep(h, Path(td), inst, cancel=cancel, final_pcm=True)
        if video is not None:
            vpath = store.asset_abspath(h.dir, video.path)
            if vpath is None or not vpath.exists():
                raise ServiceError("视频文件缺失，请重新上传视频")
            named = export_path(h, f"{stem}-offvocal", video.container or ".mp4")
            base = named.with_name(named.name[: -len(video.container or ".mp4")])
            out = mux_audio(vpath, inst_path, base, offset_s=video.audio_offset_s,
                            container=video.container, cancel=cancel)
            return {"kind": "video", "filename": out.name}
        part = Path(td) / "offvocal.m4a"
        out = export_path(h, f"{stem}-offvocal", ".m4a")
        proc = subprocess.run(
            [ffmpeg_path(), "-y", "-v", "error", "-i", str(inst_path),
             "-vn", "-c:a", "aac", "-b:a", "192k", str(part)],
            capture_output=True, text=True)
        if cancel is not None:
            cancel.check()
        if proc.returncode != 0 or not part.exists():
            raise ServiceError(f"伴奏音频导出失败：{(proc.stderr or '').strip()[:200]}")
        shutil.move(str(part), out)
    if progress:
        progress(1.0, "完成")
    return {"kind": "audio", "filename": out.name}


# ---------------------------------------------------------------------------
# karaoke subtitles
# ---------------------------------------------------------------------------


def _export_stem(h: ProjectHandle) -> str:
    """The song's name as the start of an export's file name (no path separators)."""
    import re

    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", (h.project.name or "").strip()).strip(". ")
    return name[:80] or "song"


def set_karaoke_style(h: ProjectHandle, style: dict) -> None:
    from .models import KaraokeStyle

    try:
        # strict: a colour / number out of range is refused here (stored styles are only clamped on load)
        k = KaraokeStyle.model_validate(style, context={"strict": True})
    except Exception as e:
        raise ServiceError(f"字幕样式无效：{e}") from e
    with h.lock:
        h.project.karaoke = k
        h.save()


# ---------------------------------------------------------------------------
# singers (多人演唱分色)
# ---------------------------------------------------------------------------


def set_line_singers(h: ProjectHandle, items: list[dict]) -> None:
    """Who sings each of these lines: ``{line_id, singers, spans: [{start, end, singers}], text?}``
    (``text``: the line's text the spans were made for; refused when the line has changed since)."""
    from .lyrics.singers import clean_ids, normalize
    from .models import SingerSpan

    with h.lock:
        todo = []
        for it in items:
            if not isinstance(it, dict):
                raise ServiceError("每一项必须是对象")
            ln = _line(h, str(it.get("line_id")))
            if it.get("text") is not None and it["text"] != ln.text:
                raise ServiceError(f"歌词「{ln.text}」已修改，请刷新后重试")
            spans = []
            for sp in it.get("spans") or []:
                try:
                    a, b = int(sp["start"]), int(sp["end"])
                except (KeyError, TypeError, ValueError):
                    raise ServiceError("分段必须有 start / end") from None
                if not 0 <= a < b <= len(ln.text):
                    raise ServiceError(f"分段 {a}–{b} 超出了歌词「{ln.text}」")
                spans.append(SingerSpan(start=a, end=b, singers=clean_ids(sp.get("singers"))))
            todo.append((ln, clean_ids(it.get("singers")), spans))
        for ln, ids, spans in todo:
            ln.singers, ln.singer_spans = ids, spans
            normalize(ln)
        h.save()


def set_singers(h: ProjectHandle, data: dict) -> None:
    """The style's singers (list, colours, how parts sung together look); the rest of the style stays."""
    from .models import KaraokeSingers

    try:
        sg = KaraokeSingers.model_validate(data, context={"strict": True})
    except Exception as e:
        raise ServiceError(f"演唱者设置无效：{e}") from e
    with h.lock:
        h.project.karaoke.singers = sg
        h.save()


def apply_singer_preset(h: ProjectHandle, data: dict) -> dict:
    """Use a saved set of singers (演唱者预设) in this song.  Parts already assigned stay with the same
    person: a singer is matched by name, an unnamed one by number; one that is used in the lyrics
    but not in the preset is kept (added after the preset's)."""
    from .karaoke.themes import new_singer_color
    from .lyrics.singers import renumber, usage
    from .models import KaraokeSingers

    try:
        new = KaraokeSingers.model_validate(data, context={"strict": True})
    except Exception as e:
        raise ServiceError(f"演唱者预设无效：{e}") from e
    with h.lock:
        old = h.project.karaoke.singers.members
        used = usage(h.project.lyrics)
        mapping: dict[int, int] = {}
        taken: set[int] = set()
        names = {m.name.strip().casefold(): j for j, m in enumerate(new.members, 1) if m.name.strip()}
        for i, m in enumerate(old, 1):
            j = names.get(m.name.strip().casefold()) if m.name.strip() else None
            if j is not None and j not in taken:
                mapping[i] = j
                taken.add(j)
        for i, m in enumerate(old, 1):
            if i not in mapping and not m.name.strip() and i <= len(new.members) and i not in taken \
                    and not new.members[i - 1].name.strip():
                mapping[i] = i
                taken.add(i)
        kept = []
        for i, m in enumerate(old, 1):
            if i not in mapping and i in used:
                color = m.color if all(x.color.upper() != m.color.upper() for x in new.members) \
                    else new_singer_color({x.color for x in new.members}, len(new.members))
                new.members.append(m.model_copy(update={"color": color, "key": new.free_key()}))
                mapping[i] = len(new.members)
                kept.append(m.name.strip() or f"演唱者 {i}")
        changed = renumber(h.project.lyrics, mapping)
        h.project.karaoke.singers = new
        h.save()
    return {"lines": changed, "kept": kept}


def remove_singer(h: ProjectHandle, number: int) -> int:
    """Remove singer ``number`` (1-based): its parts go back to the other singers of the line (or the
    style's own colours) and the singers after it move up.  Returns how many lines changed."""
    from .lyrics.singers import shift_numbers

    with h.lock:
        members = h.project.karaoke.singers.members
        if not 1 <= number <= len(members):
            raise ServiceError(f"没有第 {number} 位演唱者")
        del members[number - 1]
        n = shift_numbers(h.project.lyrics, number)
        # combinations: without the singer, later ones renumbered; one left with fewer than two goes
        sg = h.project.karaoke.singers
        combos = []
        for c in sg.combos:
            ids = [i - 1 if i > number else i for i in c.singers if i != number]
            if len(ids) >= 2:
                combos.append(c.model_copy(update={"singers": ids}))
        sg.combos = combos
        h.save()
        return n


def singer_markers(h: ProjectHandle) -> dict:
    """Lines whose text starts with singer names ("A：…", "（XX）…", "【成员】…")."""
    from .lyrics.singers import detect_markers, is_all, marker_names

    with h.lock:
        found = detect_markers(h.project.lyrics)
        texts = {ln.id: ln.text for ln in h.project.lyrics.lines}
        existing = [m.name for m in h.project.karaoke.singers.members]
    return {
        "lines": [{"line_id": m.line_id, "text": texts.get(m.line_id, ""), "prefix": m.prefix, "names": m.names,
                   "everyone": all(is_all(n) for n in m.names)} for m in found],
        "names": marker_names(found),
        "existing": existing,
    }


def apply_singer_markers(h: ProjectHandle, names: Optional[list[str]] = None, strip: bool = True) -> list[str]:
    """Assign the lines that start with singer names to those singers (added to the style when new;
    the words for "everyone" mean every singer named in the lyrics); ``names``: only these (default:
    all found).  ``strip``: take the names out of the lyrics (only where every name was used)."""
    from .karaoke.themes import new_singer_color
    from .lyrics.singers import detect_markers, is_all, marker_names
    from .models import KaraokeSinger

    with h.lock:
        doc = h.project.lyrics
        found = detect_markers(doc)
        if not found:
            raise ServiceError("歌词里没有找到演唱者标记")
        wanted = marker_names(found) if names is None else [n for n in marker_names(found) if n in names]
        members = h.project.karaoke.singers.members
        number: dict[str, int] = {}
        messages: list[str] = []
        for name in wanted:
            hit = next((i for i, m in enumerate(members) if m.name.strip().casefold() == name.casefold()), None)
            if hit is None:
                color = new_singer_color({m.color for m in members}, len(members))
                members.append(KaraokeSinger(name=name, color=color, key=h.project.karaoke.singers.free_key()))
                hit = len(members) - 1
            number[name] = hit + 1
        everyone = sorted(set(number.values()))
        assigned = stripped = 0
        for mk in found:
            ln = doc.line(mk.line_id)
            ids: list[int] = []
            for n in mk.names:
                for i in (everyone if is_all(n) else [number[n]] if n in number else []):
                    if i not in ids:
                        ids.append(i)
            if not ids:
                continue
            ln.singers, ln.singer_spans = ids, []
            assigned += 1
            if strip and all(is_all(n) or n in number for n in mk.names) and ln.text.startswith(mk.prefix):
                _strip_prefix(ln, len(mk.prefix), doc.language)
                stripped += 1
        h.save()
    messages.insert(0, f"已按标记给 {assigned} 行指定演唱者：{'、'.join(number)}")
    if stripped:
        messages.append(f"已去掉 {stripped} 行开头的演唱者标记")
        if h.project.results:
            messages.append("歌词文本有改动，现有对齐结果已标为过期（其余部分的时间仍保留），建议重新对齐这些行")
    return messages


def _strip_prefix(ln, n: int, lang: str) -> None:
    """Take the first ``n`` characters out of a line.  Where they are whole segments, the other
    segments (and their units' times) are kept; otherwise the line is prepared again."""
    from .reading.prepare import prepare_line

    old = ln.text
    pos, cut = 0, 0
    for seg in ln.segments:
        if pos >= n:
            break
        pos += len(seg.surface)
        cut += 1
    ln.text = old[n:]
    if pos == n:
        ln.segments = ln.segments[cut:]
    else:
        ln.segments = []
        prepare_line(ln, lang)
    ln.singer_spans = [sp.model_copy(update={"start": max(0, sp.start - n), "end": sp.end - n})
                       for sp in ln.singer_spans if sp.end > n]


def song_info(h: ProjectHandle) -> dict:
    """The title card's data: every field the song data fills, and the project's own text (None = automatic)."""
    from .karaoke.info import LABELS, song_fields

    return {"fields": song_fields(h.project), "labels": LABELS, "text": h.project.song_info_text}


def set_song_info_text(h: ProjectHandle, text: Optional[str]) -> None:
    """The title card's own text (one line each, the first is the title); None goes back to the song data."""
    if text is not None and not isinstance(text, str):
        raise ServiceError("歌曲信息必须是文字")
    with h.lock:
        h.project.song_info_text = text[:2000] if text is not None else None
        h.save()


def _karaoke_inputs(h: ProjectHandle, style: Optional[dict]):
    from .models import KaraokeStyle

    r = h.project.result()
    if r is None:
        raise ServiceError("还没有对齐结果：请先完成对齐")
    try:
        k = KaraokeStyle.model_validate(style) if style is not None else h.project.karaoke
    except Exception as e:
        raise ServiceError(f"字幕样式无效：{e}") from e
    return r, k


def ensure_upright_video(h: ProjectHandle) -> None:
    """Videos imported before rotation was read keep a sideways size (a phone video stored as
    1920×1080 plays as 1080×1920): probe once more and store the displayed size."""
    v = h.project.video
    if v is None or v.upright:
        return
    p = store.asset_abspath(h.dir, v.path) if v.path else None
    if p is None or not p.exists():
        return
    try:
        from .audio.video import probe_media

        info = probe_media(p)
    except Exception:
        return
    with h.lock:
        v.width, v.height = info.get("width") or v.width, info.get("height") or v.height
        v.upright = True
        h.save()


def set_background(h: ProjectHandle, src_path: Path, filename: Optional[str] = None, *, cover: Optional[str] = None,
                   side: Optional[str] = None) -> BackgroundAsset:
    """Use a picture or a video (looped) behind the subtitles (kara_align.karaoke.background).
    Checked before anything changes; stored content-addressed like the other assets."""
    from .audio.io import file_sha256
    from .karaoke.background import BackgroundError, probe_background, validate_background

    src_path = Path(src_path)
    name = filename or src_path.name
    with open(src_path, "rb") as f:
        head = f.read(64)
    try:
        kind = validate_background(name, head, src_path.stat().st_size)
        info = probe_background(src_path, kind)
    except BackgroundError as e:
        raise ServiceError(str(e)) from e
    sha = file_sha256(src_path)
    ext = Path(name).suffix.lower()
    dest = h.assets_dir / f"{sha}{ext}"
    if not dest.exists():
        h.assets_dir.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(f".{dest.name}.part")
        shutil.copyfile(src_path, tmp)
        tmp.replace(dest)
    bg = BackgroundAsset(sha256=sha, path=f"assets/{dest.name}", filename=name, kind=kind, cover=cover, side=side, **info)
    with h.lock:
        old = h.project.background.path if h.project.background is not None else None
        h.project.background = bg
        h.save()
        drop_replaced(h, [old])
    return bg


def song_source(p: Project) -> Optional[tuple[str, str, Optional[str]]]:
    """(platform, song id, cover url) of the music link the lyrics came from (the latest one)."""
    for snap in reversed(p.sources):
        if snap.origin in ("netease", "qq") and snap.platform_song_id:
            return snap.origin, snap.platform_song_id, (snap.fetched_meta or {}).get("cover_url")
    return None


@lru_cache(maxsize=64)
def _has_embedded_cover_cached(path: str, mtime_ns: int, size: int) -> bool:
    """Whether the audio file at ``path`` carries an embedded picture, cached per file version."""
    from .karaoke.cover import has_embedded_cover

    try:
        return has_embedded_cover(path)
    except Exception:
        return False


def _cover_source_key(h: ProjectHandle) -> Optional[tuple]:
    """A hashable identity of the cover to use: the music link the lyrics came from, or the song
    file itself (its embedded picture)."""
    with h.lock:
        src = song_source(h.project)
        original = h.project.asset("original")
    if src is not None:
        platform, song_id, url = src
        return ("platform", platform, song_id, url)
    if original is not None and original.path is not None:
        ap = store.asset_abspath(h.dir, original.path)
        if ap is not None and ap.exists():
            st = ap.stat()
            if _has_embedded_cover_cached(str(ap), st.st_mtime_ns, st.st_size):
                return ("embedded", str(ap), st.st_mtime_ns, st.st_size)
    return None


@lru_cache(maxsize=16)
def _raw_cover(src_key: tuple) -> bytes:
    """The cover's raw bytes, cached: fetched from the platform or read out of the song file."""
    from .karaoke.cover import embedded_cover, fetch_cover

    raw = None
    if src_key[0] == "platform":
        _, platform, song_id, url = src_key
        if not url:  # lyrics fetched before covers were kept: ask the platform again
            from .lyrics.fetch import fetch_song

            url = fetch_song(platform, song_id).cover_url
        if url:
            raw = fetch_cover(url)
    else:
        raw = embedded_cover(src_key[1])
    if raw is None:
        raise ServiceError("没有可用的封面：歌词不是从网易云音乐 / QQ 音乐链接获取的，歌曲文件里也没有内嵌封面")
    return raw


def _cover_jpeg(h: ProjectHandle, bg) -> tuple[bytes, str, str]:
    """(jpeg bytes, cover kind, display name) of the song's cover rendered per the style's
    ``background``: blurred over the whole frame, or a panel on one side."""
    from .karaoke.cover import CoverError, blurred_cover, split_cover

    key = _cover_source_key(h)
    if key is None:
        raise ServiceError("没有可用的封面：歌词不是从网易云音乐 / QQ 音乐链接获取的，歌曲文件里也没有内嵌封面")
    try:
        raw = _raw_cover(key)
        if bg.mode == "split":
            jpg = split_cover(raw, side=bg.side)
            name, cover = "歌曲封面（分栏背景）.jpg", "split"
        else:
            jpg = blurred_cover(raw, blur=bg.blur, dim=bg.dim)
            name, cover = "歌曲封面（模糊背景）.jpg", "blur"
    except CoverError as e:
        raise ServiceError(str(e)) from e
    except ServiceError:
        raise
    except Exception as e:
        raise ServiceError(f"无法获取封面：{e}") from e
    return jpg, cover, name


def _cover_jpeg_file(h: ProjectHandle, bg, directory: Path) -> Optional[Path]:
    """Write the song's cover (per the style's background) as ``directory/cover.jpg`` and return
    its path, or ``None`` when the mode is "none" or there is no cover."""
    if bg.mode == "none":
        return None
    try:
        jpg, _, _ = _cover_jpeg(h, bg)
    except ServiceError:
        return None
    path = directory / "cover.jpg"
    path.write_bytes(jpg)
    return path


def cover_background(h: ProjectHandle) -> BackgroundAsset:
    """Persist the song's cover as the project background, following the style's ``background``
    (blur over the whole frame, or a panel on one side)."""
    with h.lock:
        bg = h.project.karaoke.background
    jpg, cover, name = _cover_jpeg(h, bg)
    with tempfile.TemporaryDirectory() as td:
        path = Path(td) / "cover.jpg"
        path.write_bytes(jpg)
        return set_background(h, path, filename=name, cover=cover, side=bg.side if cover == "split" else None)


def clear_background(h: ProjectHandle) -> None:
    """Back to the video (or black); the file is deleted."""
    with h.lock:
        old = h.project.background.path if h.project.background is not None else None
        h.project.background = None
        h.save()
        drop_replaced(h, [old])


def _background_file(h: ProjectHandle) -> Optional[tuple[BackgroundAsset, Path]]:
    b = h.project.background
    if b is None:
        return None
    p = store.asset_abspath(h.dir, b.path)
    return (b, p) if p and p.exists() else None


def picture(h: ProjectHandle) -> dict:
    """What a burned video shows by default: {source: background|video|black, width, height, kind?, filename?}."""
    from .karaoke.ass import resolution
    from .karaoke.render import frame_size

    bg = _background_file(h)
    if bg is not None:
        w, hh = resolution(h.project)
        return {"source": "background", "kind": bg[0].kind, "filename": bg[0].filename, "width": w, "height": hh}
    video = _video_file(h)
    if video is not None:
        w, hh = frame_size(video, resolution(h.project))
        return {"source": "video", "width": w, "height": hh, "filename": h.project.video.filename}
    w, hh = resolution(h.project)
    # no video or picture: the style's "background" (blurred / split cover) still fills the frame
    if h.project.karaoke.background.mode != "none" and _cover_source_key(h) is not None:
        return {"source": "background", "kind": "image", "filename": "歌曲封面", "width": w, "height": hh}
    return {"source": "black", "width": w, "height": hh}


def _video_file(h: ProjectHandle) -> Optional[Path]:
    v = h.project.video
    orig = h.project.asset("original")
    if v is None or orig is None or orig.sha256 != v.audio_sha256:
        return None
    p = store.asset_abspath(h.dir, v.path)
    return p if p and p.exists() else None


def karaoke_ass(h: ProjectHandle, style: Optional[dict] = None, *, for_video: bool = True) -> tuple[str, list[str]]:
    """ASS text; on the video's timeline when the project has a video."""
    ensure_upright_video(h)
    from .karaoke.ass import build_ass

    from .karaoke.ass import resolution
    from .karaoke.render import frame_size

    r, k = _karaoke_inputs(h, style)
    # with a background the video's picture is not used: its frame, the audio's timeline
    bg = _background_file(h)
    picture_video = _video_file(h) if bg is None else None
    video = picture_video if for_video else None
    offset = h.project.video.audio_offset_s * 1000 if video else 0.0
    # laid out for the frame as the video shows it (non-square pixels applied)
    size = frame_size(video, resolution(h.project)) if video else None
    split_panel = bg[0].cover == "split" if bg else False
    if bg is None and picture_video is None and k.background.mode == "split":
        try:
            _cover_jpeg(h, k.background)
            split_panel = True
        except ServiceError:
            pass
    text, warnings = build_ass(h.project, r, k, time_offset_ms=offset, size=size,
                               split_panel=split_panel)
    if r.stale:
        warnings.append(f"对齐结果已过期：{r.stale_reason}")
    if offset:
        warnings.append(f"时间已按视频中音轨的起点偏移 {offset:.0f} ms，可直接配合原视频使用")
    return text, warnings


def karaoke_preview(h: ProjectHandle, t_ms: int, style: Optional[dict] = None, background: str = "auto",
                    trim_background_start: bool = False,
                    background_offset_s: Optional[float] = None,
                    background_stretch: Optional[float] = None, *, clip: bool = False) -> bytes:
    if isinstance(t_ms, bool):
        raise ServiceError("t_ms 必须是毫秒数")
    try:
        t_ms = int(t_ms)
    except (TypeError, ValueError, OverflowError):
        raise ServiceError("t_ms 必须是毫秒数") from None
    t_ms = max(0, t_ms)
    if style is not None and not isinstance(style, dict):
        raise ServiceError("字幕样式必须是对象")
    if background not in ("auto", "black"):
        raise ServiceError("background 只能是 auto 或 black")
    requested_bg_offset = resolve_background_offset(background_offset_s, trim_background_start)
    requested_bg_stretch = resolve_background_stretch(background_stretch)
    ensure_upright_video(h)
    from .karaoke.ass import build_ass, resolution
    from .karaoke.render import preview_png

    from .karaoke.render import frame_size

    r, k = _karaoke_inputs(h, style)
    bg = _background_file(h) if background != "black" else None
    video = _video_file(h) if background != "black" and bg is None else None
    # with no video or picture, the style's "background" (blurred / split cover) fills the frame
    with tempfile.TemporaryDirectory() as td:
        auto = (_cover_jpeg_file(h, k.background, Path(td))
                if background != "black" and bg is None and video is None else None)
        # the size the video is shown at (non-square pixels applied), like the burn: same layout, no squash
        size = frame_size(video, resolution(h.project)) if video else resolution(h.project)
        split_panel = bg[0].cover == "split" if bg else bool(auto is not None and k.background.mode == "split")
        text, _ = build_ass(h.project, r, k, size=size, split_panel=split_panel, pitch_overlay=k.pitch.enabled)
        if k.pitch.enabled:
            from .karaoke.pitch import append_pitch_overlay

            orig = h.project.asset("original")
            if orig is None:
                raise ServiceError("请先上传原曲")
            analysis = _karaoke_pitch(h)
            text = append_pitch_overlay(text, analysis.times_ms, analysis.frequencies_hz, size=size,
                                        duration_ms=orig.duration_ms, source_label=analysis.source_label,
                                        style=k.pitch)
        off = h.project.video.audio_offset_s if video else 0.0
        bg_arg = (auto, "image", None) if auto is not None else (
            (bg[1], bg[0].kind, bg[0].duration_ms) if bg else None)
        bg_offset = requested_bg_offset if bg is not None and bg[0].kind == "video" else 0.0
        bg_stretch = requested_bg_stretch if bg is not None and bg[0].kind == "video" else 1.0
        if clip:
            from .karaoke.render import preview_clip

            original = h.project.asset("original")
            if original is None or original.duration_ms < 100:
                raise ServiceError("需要至少 0.1 秒原曲才能生成动态预览")
            start = min(max(0, t_ms - 1500), max(0, original.duration_ms - 5000))
            return preview_clip(text, start, min(5000, original.duration_ms), size,
                                _original_for_ffmpeg(h, original, Path(td)), video=video, audio_offset_s=off,
                                video_duration_ms=h.project.video.duration_ms if video and h.project.video else None,
                                background=bg_arg, background_offset_s=bg_offset, background_stretch=bg_stretch)
        return preview_png(text, int(t_ms), size, video=video, audio_offset_s=off, background=bg_arg,
                           background_offset_s=bg_offset, background_stretch=bg_stretch)


def _original_for_ffmpeg(h: ProjectHandle, original: AudioAsset, td: Path, cancel=None) -> Path:
    from .audio.io import is_av3a, load_audio, write_wav
    from .audio.resample import to_stereo

    source = asset_path(h, original)
    if original.channels > 2 or is_av3a(source, cancel=cancel):
        decoded, sr = load_audio(source, cancel=cancel)
        return write_wav(td / "original-audio.wav", to_stereo(decoded), sr, subtype="FLOAT")
    return source


def karaoke_preview_clip(h: ProjectHandle, t_ms: int, style: Optional[dict] = None,
                         background: str = "auto", background_offset_s: Optional[float] = None,
                         background_stretch: Optional[float] = None) -> bytes:
    """Render a five-second window with the same background, overlay and timebase as the still."""
    return karaoke_preview(h, t_ms, style, background, background_offset_s=background_offset_s,
                           background_stretch=background_stretch, clip=True)


def karaoke_suggest_background_offset(h: ProjectHandle) -> dict:
    """Align the background video's first audible sound with the original audio's."""
    from .audio.analysis import first_audible_ms
    from .audio.io import AudioError, load_audio
    from .audio.timesync import audio_origin_ms
    from .audio.video import probe_media

    bg = _background_file(h)
    if bg is None or bg[0].kind != "video":
        raise ServiceError("请先添加背景视频")
    original = h.project.asset("original")
    if original is None:
        raise ServiceError("请先上传原曲")

    try:
        info = probe_media(bg[1])
        if not info["has_audio"]:
            raise ServiceError("背景视频没有音轨，无法自动检测；请手动输入偏移量")
        background_audio, background_sr = load_audio(bg[1], mono=True)
        song_audio, song_sr = load_audio(asset_path(h, original), mono=True)
    except AudioError as e:
        raise ServiceError(f"读取音频失败：{e}") from e

    background_sound_ms = first_audible_ms(background_audio[0], background_sr)
    if background_sound_ms is None:
        raise ServiceError("背景视频音轨没有检测到明显声音；请手动输入偏移量")
    song_sound_ms = first_audible_ms(song_audio[0], song_sr)
    if song_sound_ms is None:
        raise ServiceError("原曲没有检测到明显声音；请手动输入偏移量")

    background_onset_ms = int(round(audio_origin_ms(info))) + background_sound_ms
    song_origin_ms = int(round(original.origin_offset_samples * 1000 / original.sample_rate))
    song_onset_ms = song_origin_ms + song_sound_ms
    offset_s = (background_onset_ms - song_onset_ms) / 1000.0
    return {
        "offset_s": round(offset_s, 3),
        "background_onset_ms": background_onset_ms,
        "audio_onset_ms": song_onset_ms,
    }


def karaoke_suggest_background_sync(h: ProjectHandle) -> dict:
    """How a background video's own tempo sits against the song, and the stretch that fixes it.

    Compares the video's audio track with the original audio (both are mixes); a live
    take usually runs at another tempo, which no offset can follow.  When the two
    timelines cannot be matched, the first audible sound of each still gives an offset
    (stretch 1).  Nothing is saved: the UI fills the fields and the user keeps editing.
    """
    from .audio import timesync
    from .audio.io import AudioError, load_audio

    bg = _background_file(h)
    if bg is None or bg[0].kind != "video":
        raise ServiceError("请先添加背景视频")
    original = h.project.asset("original")
    if original is None:
        raise ServiceError("请先上传原曲")

    try:
        song, sr = load_audio(asset_path(h, original), mono=True, target_sr=timesync.ANALYSIS_SR)
        fit = timesync.analyse(song[0], sr, bg[1],
                               song_origin_ms=original.origin_offset_samples * 1000.0 / original.sample_rate)
        fit["offset_s"] = round(fit["offset_ms"] / 1000.0, 3)
        return fit
    except (AudioError, ValueError) as e:
        try:
            onset = karaoke_suggest_background_offset(h)
        except ServiceError:
            raise ServiceError(f"无法自动检测背景视频：{e}") from e
        return {"stretch": 1.0, "ratio": 1.0, "confident": False, "reason": str(e),
                "residual_ms": None, "inliers": 0, "windows": 0, **onset}


def _trim_gaps_by_vocals(h: ProjectHandle, gaps: list[tuple[float, float]]) -> tuple[list[tuple[float, float]], list[tuple[float, float]]]:
    """Cross-check candidate vocal-free gaps against the vocals stem (a high held note the
    aligner ended early looks like an interlude).  No / stale stems: gaps pass through."""
    from .audio.io import load_audio
    from .audio.splice import trim_audible_gaps

    v = h.project.asset("vocals")
    if not gaps or v is None or not stems_current(h.project):
        return gaps, []
    try:
        samples, sr = load_audio(asset_path(h, v), mono=True)
    except Exception:
        return gaps, []  # a stem that cannot be read must not block the burn
    return trim_audible_gaps(gaps, samples, sr)


# a 不参与分离 line with no end hint (no result / LRC end) keeps the original for this long
KEEP_VOCAL_FALLBACK_MS = 4000
# bump when the keep-vocal rendering (splicing / level matching) changes: the view's version and
# the cached WAV both change, so the player reloads instead of serving an old mix
KEEP_VOCAL_RENDER_VERSION = "lv4"


def _keep_render(h: ProjectHandle) -> tuple[Optional[AudioAsset], list[tuple[float, float]], str]:
    """Snapshot every input besides the stem itself for playback and waveform caches."""
    with h.lock:
        orig = h.project.asset("original")
        ranges = keep_vocal_ranges(h)
        version = stable_hash([KEEP_VOCAL_RENDER_VERSION, orig.sha256, ranges], n=32) if orig and ranges else ""
        return orig, ranges, version


def keep_vocal_ranges(h: ProjectHandle) -> list[tuple[float, float]]:
    """``[start_s, end_s)`` of the lines marked 不参与分离 (``Line.keep_vocal``): the original sound
    — including the vocal the separation model removed there — is kept in the instrumental over
    these stretches.  Line times come from the active alignment result when current, else from the
    LRC / effective line times; overlaps are merged.  Empty when no line is marked."""
    from .align.calibration import effective_line_ends, effective_line_starts
    from .audio.splice import normalize_ranges

    p = h.project
    sung = p.lyrics.sung_lines()
    if not any(ln.keep_vocal for ln in sung):
        return []
    orig = p.asset("original")
    total_s = (orig.duration_ms if orig is not None else 0) / 1000.0
    if total_s <= 0:
        return []
    refresh_staleness(p)
    r = p.result()
    timings = {lt.line_id: lt for lt in r.lines} if r is not None and not r.stale else {}
    starts = effective_line_starts(p.lyrics, p.calibration)
    ends = effective_line_ends(p.lyrics, p.calibration)

    def start_of(ln) -> Optional[int]:
        lt = timings.get(ln.id)
        if lt is not None and lt.start_ms is not None:
            return int(lt.start_ms)
        got = starts.get(ln.id)
        return int(got[0]) if got is not None else None

    def end_of(ln) -> Optional[int]:
        lt = timings.get(ln.id)
        if lt is not None and lt.end_ms is not None:
            return int(lt.end_ms)
        if ln.id in ends:
            return int(ends[ln.id])
        return None

    spans: list[tuple[float, float]] = []
    for i, ln in enumerate(sung):
        if not ln.keep_vocal:
            continue
        start_ms = start_of(ln)
        if start_ms is None:
            continue
        end_ms = end_of(ln)
        if end_ms is None:
            for later in sung[i + 1:]:
                s = start_of(later)
                if s is not None and s > start_ms:
                    end_ms = s
                    break
        if end_ms is None or end_ms <= start_ms:
            end_ms = start_ms + KEEP_VOCAL_FALLBACK_MS
        spans.append((start_ms / 1000.0, end_ms / 1000.0))
    merged = normalize_ranges(spans, total_s)
    if len(merged) < 2:
        return merged
    # the splice crossfades ~0.75 s at each edge: stretches closer than two fades would make the
    # ramps overlap and dip, so keep the original across such short gaps as well
    from .audio.splice import FADE_S

    out = [merged[0]]
    for a, b in merged[1:]:
        if a - out[-1][1] < 2 * FADE_S:
            out[-1] = (out[-1][0], b)
        else:
            out.append((a, b))
    return out


def _instrumental_with_keep(h: ProjectHandle, tmpdir: Path, inst: AudioAsset,
                            cancel: Optional[CancelToken] = None, *, final_pcm: bool = False) -> Path:
    """The instrumental to mix / mux: the separated stem, with the original sound kept over the
    lines marked 不参与分离 (a vocal the separation removed there stays in the accompaniment).
    The stored stem itself is never changed (no line marked: the stem's own path)."""
    path = asset_path(h, inst)
    ranges = keep_vocal_ranges(h)
    orig = h.project.asset("original")
    if not ranges or orig is None:
        return path
    from .audio.splice import splice_instrumental

    out = Path(tmpdir) / "instrumental-keep-vocal.wav"
    splice_instrumental(asset_path(h, orig), path, out, ranges, match_level=True,
                        preserve_full_range=True, final_pcm=final_pcm, cancel=cancel)
    return out


def karaoke_splice_gaps(h: ProjectHandle) -> dict:
    """The auto-detected vocal-free stretches the burn's splice would use: ``gaps``
    (``[{start, end, label}]``, seconds + ``m:ss–m:ss``; the manual editor starts from these)
    and ``rejected`` (same shape): stretches that looked vocal-free from the lyrics but still
    have singing in the vocals stem, so they are left to the separated instrumental."""
    from .audio.splice import fmt_gap, vocal_free_gaps

    r, _ = _karaoke_inputs(h, None)
    orig = h.project.asset("original") or h.project.asset("instrumental")
    if orig is None:
        raise ServiceError("请先上传原曲")
    total_s = orig.duration_ms / 1000.0
    gaps, rejected = _trim_gaps_by_vocals(h, vocal_free_gaps(r.lines, total_s))
    entry = lambda a, b: {"start": round(a, 3), "end": round(b, 3), "label": fmt_gap(a, b)}
    return {"gaps": [entry(a, b) for a, b in gaps], "rejected": [entry(a, b) for a, b in rejected]}


def _analyze_karaoke_pitch(h: ProjectHandle, *, cancel: Optional[CancelToken] = None,
                           progress: Optional[Callable[[float, str], None]] = None) -> _PitchAnalysis:
    from .audio.io import load_audio
    from .audio.pitch import estimate_pitch_track

    original = h.project.asset("original")
    if original is None:
        raise ServiceError("请先上传原曲")
    vocal = h.project.asset("vocals")
    warnings: list[str] = []
    if vocal is not None and vocal.source.parent_sha256 in (None, original.sha256):
        source, source_label = vocal, "人声分轨"
    else:
        source, source_label = original, "原曲（可能误判）"
        warnings.append("没有可用的当前人声分轨，音高分析改用原曲；伴奏或和声可能造成误判")

    if progress is not None:
        progress(0.0, "正在解码并分析音高")
    samples, sample_rate = load_audio(asset_path(h, source), target_sr=22050, mono=True, cancel=cancel)

    def report(fraction: float) -> None:
        if progress is not None:
            progress(0.1 * fraction, f"正在分析音高（{int(fraction * 100)}%）")

    track = estimate_pitch_track(samples[0], sample_rate, cancel=cancel, progress=report)
    origin_ms = source.origin_offset_samples * 1000.0 / source.sample_rate
    times_ms = track.times_ms + origin_ms
    if not np.any(track.frequencies_hz > 0):
        warnings.append("未检测到稳定音高，导出视频中的曲线或音名可能为空")
    if progress is not None:
        progress(0.1, "音高分析完成，开始烧录")
    return _PitchAnalysis(times_ms, track.frequencies_hz, source_label, tuple(warnings),
                          source_sha256=source.sha256)


def _karaoke_pitch(h: ProjectHandle, *, cancel: Optional[CancelToken] = None,
                   progress: Optional[Callable[[float, str], None]] = None) -> _PitchAnalysis:
    """The pitch track of the current vocal source, kept on the handle: the preview redraws for
    every frame it shows and a burn may make several videos — the analysis runs once per source."""
    original = h.project.asset("original")
    vocal = h.project.asset("vocals")
    source = (vocal if vocal is not None and original is not None
              and vocal.source.parent_sha256 in (None, original.sha256) else original)
    if source is None:
        raise ServiceError("请先上传原曲")
    cached = h.pitch.get(source.sha256)
    if cached is None:
        cached = _analyze_karaoke_pitch(h, cancel=cancel, progress=progress)
        h.pitch[source.sha256] = cached
    return cached


def karaoke_burn(h: ProjectHandle, *, background: str = "auto", audio: str = "original", quality: str = "standard",
                 vocal_keep_pct: Optional[float] = None, splice: bool = False,
                 splice_ranges: Optional[Sequence] = None,
                 pitch_overlay: Optional[bool] = None, trim_background_start: bool = False,
                 background_offset_s: Optional[float] = None,
                 background_stretch: Optional[float] = None,
                 _pitch_analysis: Optional[_PitchAnalysis] = None,
                 cancel: Optional[CancelToken] = None, progress: Optional[Callable[[float, str], None]] = None) -> dict:
    """Burn the karaoke subtitles into a video (the background, the source video, or black).

    ``audio="mix"`` keeps the vocals at ``vocal_keep_pct`` (default: the karaoke
    style's own setting) over the full instrumental; the Export page's mix
    settings are neither used nor changed.  ``splice`` (only for ``audio="mix"``)
    keeps the original sound where nobody sings – intro, interludes, outro – so
    instruments the separation took out with the vocals (erhu & co.) survive.
    With ``splice_ranges`` the stretches are chosen by hand (``[(start, end), …]``,
    seconds or ``m:ss``) instead of detected from the lyrics; an empty list means
    the plain instrumental everywhere. ``pitch_overlay`` adds a pitch curve and
    estimated note names to the video only, preferring current vocals and warning
    when it must fall back to the original mix; None follows the style's own
    ``pitch.enabled`` setting, and the overlay's look comes from the style's
    ``pitch`` section.
    ``background_stretch`` retimes a background video whose own tempo differs (a live
    take): the picture then follows the song instead of drifting away from it.
    """
    ensure_upright_video(h)
    import tempfile

    from .karaoke.ass import build_ass, resolution
    from .karaoke.render import burn, even_size, frame_size

    requested_bg_offset = resolve_background_offset(background_offset_s, trim_background_start)
    requested_bg_stretch = resolve_background_stretch(background_stretch)
    r, k = _karaoke_inputs(h, None)
    orig = h.project.asset("original")
    if orig is None:
        raise ServiceError("请先上传原曲")
    # a background (picture / video) comes first, then the song's own video, then black
    bg = _background_file(h) if background != "black" else None
    video = _video_file(h) if background != "black" and bg is None else None
    bg_offset = requested_bg_offset if bg is not None and bg[0].kind == "video" else 0.0
    bg_stretch = requested_bg_stretch if bg is not None and bg[0].kind == "video" else 1.0
    offset_s = h.project.video.audio_offset_s if video else 0.0
    # the frame the subtitles are drawn on: the video as shown (square pixels), both sides even (yuv420p);
    # the ASS is laid out for exactly that frame
    size = even_size(frame_size(video, resolution(h.project)) if video else resolution(h.project))
    stem = Path(h.project.video.filename).stem if video and h.project.video.filename else _export_stem(h)
    pct = float(k.output.vocal_keep_pct if vocal_keep_pct is None else vocal_keep_pct)
    if not 0.0 <= pct <= 100.0:
        raise ServiceError("人声保留比例必须在 0–100% 之间")
    suffix = {"original": "", "mix": f"-vocal{int(round(pct))}", "none": "-noaudio"}[audio]
    # each burn its own file (export_path): an earlier video, a simple-mode task's too, is never overwritten
    out = export_path(h, f"{stem}-karaoke{suffix}", ".mp4")
    with tempfile.TemporaryDirectory() as td:
        # with no video or picture, the style's "background" (blurred / split cover) fills the frame
        burn_bg = (bg[1], bg[0].kind, bg[0].duration_ms) if bg else None
        if burn_bg is None and background != "black" and video is None:
            auto = _cover_jpeg_file(h, k.background, Path(td))
            if auto is not None:
                burn_bg = (auto, "image", None)
        split_panel = bg[0].cover == "split" if bg else bool(burn_bg and k.background.mode == "split")
        show_pitch = k.pitch.enabled if pitch_overlay is None else pitch_overlay
        text, warnings = build_ass(h.project, r, k, time_offset_ms=offset_s * 1000, size=size,
                                   split_panel=split_panel, pitch_overlay=show_pitch)
        if show_pitch:
            from .karaoke.pitch import append_pitch_overlay

            analysis = _pitch_analysis or _karaoke_pitch(h, cancel=cancel, progress=progress)
            warnings.extend(w for w in analysis.warnings if w not in warnings)
            text = append_pitch_overlay(text, analysis.times_ms, analysis.frequencies_hz, size=size,
                                        duration_ms=orig.duration_ms, offset_ms=offset_s * 1000,
                                        source_label=analysis.source_label, style=k.pitch)
        audio_file: Optional[Path] = None
        use_video_audio = False
        if audio == "mix":
            require_stems(h, "降低人声")
            mix = MixSettings(vocal_keep_pct=pct, instrumental_pct=100.0).model_dump()
            audio_file = _burn_mix(h, r, mix, splice, Path(td), warnings, cancel, splice_ranges)
        elif audio == "original":
            if video is not None:
                use_video_audio = True
            else:
                audio_file = _original_for_ffmpeg(h, orig, Path(td), cancel)
        burn(text, out, size, orig.duration_ms, video=video, audio=audio_file, audio_offset_s=offset_s,
             use_video_audio=use_video_audio, quality=quality, cancel=cancel, progress=progress,
             background=burn_bg, background_offset_s=bg_offset, background_stretch=bg_stretch)
    return {"filename": out.name, "warnings": warnings}


def _burn_mix(h: ProjectHandle, r, mix: dict, splice: bool, td: Path, warnings: list[str],
              cancel: Optional[CancelToken], splice_ranges: Optional[Sequence] = None) -> Path:
    """The burn's mix.wav.  With ``splice`` (无人声段保留原曲) the instrumental keeps the
    original sound where nobody sings, so instruments the separation removed together with
    the vocals survive in the intro / interludes / outro; under the vocals the separated
    instrumental is kept.  ``splice_ranges`` picks those stretches by hand instead of
    detecting them from the lyrics (lyrics miss backing vocals that have no lines)."""
    if not splice:
        return Path(export_mix(h, mix, td / "mix.wav", save=False, cancel=cancel)["path"])
    from .audio.mix import export_mix_wav
    from .audio.splice import fmt_gap, normalize_ranges, splice_instrumental, vocal_free_gaps

    v, i = require_stems(h, "降低人声")
    orig = h.project.asset("original")
    total_s = (orig.duration_ms if orig is not None else i.duration_ms) / 1000.0
    if splice_ranges is None:
        gaps, rejected = _trim_gaps_by_vocals(h, vocal_free_gaps(r.lines, total_s))
        if rejected:
            warnings.append("这些段落人声分轨里仍有歌声（高音长音可能让对齐提前结束行），未替换为原曲："
                            + "、".join(fmt_gap(a, b) for a, b in rejected))
        where = ""
    else:
        try:
            gaps = normalize_ranges(splice_ranges, total_s)
        except (ValueError, TypeError, IndexError) as e:
            raise ServiceError(f"拼接时间段无效：{e}") from e
        where = "（手动指定）"
    inst = _instrumental_with_keep(h, td, i, cancel=cancel)
    if gaps:
        spliced = td / "instrumental-splice.wav"
        splice_instrumental(asset_path(h, orig), inst, spliced, gaps, cancel=cancel)
        inst = spliced
        warnings.append(f"无人声段保留原曲{where}：" + "、".join(fmt_gap(a, b) for a, b in gaps))
    elif splice_ranges is None:
        warnings.append("没有找到长于 8 秒的无人声段：伴唱未做原曲拼接")
    else:
        warnings.append("手动指定了拼接但没有有效时间段：全曲使用分离伴唱")
    s = mix_settings(h.project.mix, mix)
    out = td / "mix.wav"
    original_n = orig.num_samples if orig is not None and orig.sample_rate == v.sample_rate else None
    export_mix_wav(asset_path(h, v), inst, out, s.vocal_keep_pct, s.instrumental_pct,
                   s.master, limiter="normalize_peak" if s.limiter == "normalize_peak" else "none",
                   original_num_samples=original_n, cancel=cancel)
    return out


def karaoke_burn_versions(h: ProjectHandle, versions: Sequence[str], *, background: str = "auto",
                          quality: str = "standard", vocal_keep_pct: Optional[float] = None,
                          splice: bool = False, splice_ranges: Optional[Sequence] = None,
                          pitch_overlay: Optional[bool] = None, trim_background_start: bool = False,
                          background_offset_s: Optional[float] = None,
                          background_stretch: Optional[float] = None,
                          cancel: Optional[CancelToken] = None,
                          progress: Optional[Callable[[float, str], None]] = None) -> dict:
    """Several videos with the same subtitles and different sound (原唱, 伴唱, 人声 20 %, 无声; see
    :mod:`audio_versions`), one after another: ``{"videos": [{filename, label, version}], "warnings"}``.
    Versions that need separated stems are left out, with a warning, when there are none.
    If pitch visualization is enabled (``pitch_overlay``, default: the style's own setting), analyze
    its source once and reuse the track for every video."""
    from . import audio_versions as AV

    requested_bg_offset = resolve_background_offset(background_offset_s, trim_background_start)
    requested_bg_stretch = resolve_background_stretch(background_stretch)
    _, k = _karaoke_inputs(h, None)
    show_pitch = k.pitch.enabled if pitch_overlay is None else pitch_overlay
    pct = float(k.output.vocal_keep_pct if vocal_keep_pct is None else vocal_keep_pct)
    try:
        chosen = AV.normalize(list(versions))
    except ValueError as e:
        raise ServiceError(str(e)) from e
    todo, warnings = AV.plan(chosen, pct, stems_current(h.project))
    pitch_analysis = (_karaoke_pitch(h, cancel=cancel, progress=progress)
                      if show_pitch else None)
    videos: list[dict] = []
    for i, v in enumerate(todo):
        tag = f"（{v['label']}，{i + 1}/{len(todo)}）" if len(todo) > 1 else ""

        def sub(frac: float, msg: str = "", i: int = i, tag: str = tag) -> None:
            if progress is not None:
                base = 0.1 if show_pitch else 0.0
                progress(base + (1.0 - base) * (i + frac) / len(todo), f"{msg}{tag}")

        out = karaoke_burn(h, background=background, audio=v["audio"], quality=quality,
                           vocal_keep_pct=v["vocal_keep_pct"], splice=splice, splice_ranges=splice_ranges,
                           pitch_overlay=show_pitch, background_offset_s=requested_bg_offset,
                           background_stretch=requested_bg_stretch,
                           _pitch_analysis=pitch_analysis,
                           cancel=cancel, progress=sub)
        videos.append({"filename": out["filename"], "label": v["label"], "version": v["version"]})
        warnings += [w for w in out["warnings"] if w not in warnings]
    return {"videos": videos, "warnings": warnings}


def _sync_report(h: ProjectHandle, orig: AudioAsset, stem: AudioAsset) -> dict:
    from .audio.io import load_audio
    from .audio.sync import check_stem_sync

    sr = 16000
    o, _ = load_audio(asset_path(h, orig), target_sr=sr, mono=True)
    s, _ = load_audio(asset_path(h, stem), target_sr=sr, mono=True)
    other = None
    counterpart = h.project.asset("instrumental" if stem.role == "vocals" else "vocals")
    if counterpart is not None and counterpart.path:
        other, _ = load_audio(asset_path(h, counterpart), target_sr=sr, mono=True)
        other = other[0]
    rep = check_stem_sync(o[0], s[0], sr, stem.role, other_stem=other)
    return _jsonable(rep)


def _jsonable(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {k: _jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_jsonable(v) for v in obj]
    if isinstance(obj, (np.floating,)):
        return float(obj)
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, np.bool_):
        return bool(obj)
    return obj


def asset_path(h: ProjectHandle, asset: AudioAsset) -> Path:
    p = store.asset_abspath(h.dir, asset.path)
    if p is None or not p.exists():
        raise ServiceError(f"音频 {asset.role} 缺失，请重新上传（sha256 {asset.sha256[:12]}…）")
    return p


def get_asset(h: ProjectHandle, asset_id: str) -> AudioAsset:
    for a in h.project.audio:
        if a.id == asset_id:
            return a
    raise ServiceError(f"没有音频 {asset_id}")


def _cache_file(kind: str, asset: AudioAsset, suffix: str) -> Path:
    """A cache file named after the asset's content hash — only a real sha256 (an imported project
    could carry anything there) and only inside the cache folder."""
    if not store.is_sha256(asset.sha256):
        raise ServiceError("音频的内容校验值无效，请重新上传")
    root = store.cache_dir(kind)
    out = root / f"{asset.sha256}{suffix}"
    if not store.inside(root, out):
        raise ServiceError("缓存路径无效")
    return out


def playback_wav(h: ProjectHandle, asset: AudioAsset) -> Path:
    """Decoded PCM WAV made by the same decoder the aligner uses (same origin)."""
    from .audio.io import load_audio, write_wav

    out = _cache_file("playback", asset, ".wav")
    if not out.exists():
        data, sr = load_audio(asset_path(h, asset))
        tmp = out.with_suffix(f".{new_id()}.tmp.wav")
        try:
            write_wav(tmp, data, sr)
            tmp.replace(out)
        finally:
            tmp.unlink(missing_ok=True)
    return out


def export_audio_wav(h: ProjectHandle, asset: AudioAsset, *, for_mix: bool = False) -> Path:
    """Standalone WAVs are peak-limited. A mix needs the unscaled splice before bus gain."""
    if asset.role == "instrumental":
        orig, ranges, version = _keep_render(h)
        if orig and version:
            return _render_kept_wav(h, asset, orig, ranges, version, for_mix=for_mix)
    return playback_wav(h, asset)


def _render_kept_wav(h: ProjectHandle, asset: AudioAsset, orig: AudioAsset,
                     ranges: list[tuple[float, float]], version: str, *, for_mix: bool = False) -> Path:
    from .audio.splice import splice_instrumental

    suffix = "-mix.wav" if for_mix else ".wav"
    out = _cache_file("keep-vocal", asset, f"-{version}{suffix}")
    if not out.exists():
        tmp = out.with_name(f".{out.stem}.{new_id()}.tmp.wav")
        try:
            splice_instrumental(asset_path(h, orig), asset_path(h, asset), tmp, ranges, match_level=True,
                                preserve_full_range=True, final_pcm=not for_mix)
            os.replace(tmp, out)
        finally:
            tmp.unlink(missing_ok=True)
    return out


def peaks(h: ProjectHandle, asset: AudioAsset, per_second: int = 200) -> dict:
    from .audio.analysis import waveform_peaks
    from .audio.io import load_audio

    per_second = max(10, min(int(per_second), 2000))
    orig, ranges, version = _keep_render(h) if asset.role == "instrumental" else (None, [], "")
    suffix = f"-{version}" if version else ""
    cache = _cache_file("peaks", asset, f"-{per_second}{suffix}.npz")
    got = None
    if cache.exists():
        try:
            with np.load(cache) as z:
                got = z["mins"], z["maxs"], int(z["sr"])
        except Exception:  # a damaged cache file (e.g. cut off): made again below
            got = None
    if got is None:
        path = _render_kept_wav(h, asset, orig, ranges, version) if orig and version else asset_path(h, asset)
        data, sr = load_audio(path, mono=True)
        spp = max(1, int(round(sr / per_second)))
        mins, maxs = waveform_peaks(data[0], sr, spp)
        # written aside and moved into place: a reader never sees half a file
        tmp = cache.with_name(f"{cache.stem}.{new_id()}.tmp.npz")
        try:
            np.savez(tmp, mins=mins, maxs=maxs, sr=sr)
            os.replace(tmp, cache)
        except OSError:
            pass  # the cache is only a speed-up
        finally:
            tmp.unlink(missing_ok=True)
    else:
        mins, maxs, sr = got
    return {"sample_rate": sr, "duration_ms": asset.duration_ms, "per_second": per_second,
            "mins": np.round(mins, 4).tolist(), "maxs": np.round(maxs, 4).tolist()}


# a separation that takes longer than this has hung (e.g. the MPS backend): generous for slow CPUs
# separation is stopped only when it has made no progress for this long (however long a slow
# computer takes, as long as it keeps going)
SEPARATION_STALL_S = 600.0


def run_separation(h: ProjectHandle, preset: str, cancel: Optional[CancelToken] = None,
                   progress: Optional[Callable[[float, str], None]] = None, device: str = "auto") -> dict:
    """Separate the original; failure raises (never a silent fallback)."""
    import hashlib

    from .audio.io import import_asset
    from .audio.separation import is_known_preset, separate

    if not is_known_preset(preset):
        raise ServiceError(f"未知的分离预设：{preset}")
    if device not in ("auto", "cpu"):
        raise ServiceError("分离设备只能是 auto 或 cpu")
    orig = h.project.asset("original")
    if orig is None:
        raise ServiceError("请先上传原曲")
    if not store.is_sha256(orig.sha256):
        raise ServiceError("原曲的内容校验值无效，请重新上传原曲")
    src = asset_path(h, orig)
    root = store.cache_dir("separation")
    # the folder name is a hash (never built from user input); it is removed below, so it must be in the cache
    out_dir = root / hashlib.sha256(f"{orig.sha256}:{preset}".encode("utf-8")).hexdigest()[:32]
    if not store.inside(root, out_dir):
        raise ServiceError("分离缓存路径无效")
    if out_dir.exists():
        shutil.rmtree(out_dir)  # never trust a possibly partial earlier run
    out_dir.mkdir(parents=True)
    try:
        result = separate(src, out_dir, preset, cancel=cancel, progress=progress, device=device,
                          stall_s=SEPARATION_STALL_S)
        if cancel is not None:
            cancel.check()
        report = _jsonable(result.report)
        assets = []
        for role, path in (("vocals", result.vocals_path), ("instrumental", result.instrumental_path)):
            source = AudioSource(kind="separation", filename=Path(path).name, model=report.get("model_filename"),
                                 model_version=report.get("audio_separator_version"),
                                 config={"preset": preset, "device": device}, parent_sha256=orig.sha256)
            assets.append(import_asset(path, role, h.assets_dir, source, project_dir=h.dir))  # type: ignore[arg-type]
    finally:
        shutil.rmtree(out_dir, ignore_errors=True)
    with h.lock:
        current_original = h.project.asset("original")
        if current_original is None or current_original.id != orig.id or current_original.sha256 != orig.sha256:
            raise ServiceError("分离期间原曲已更换，请重新分离")
        # earlier stem sets stay on disk (switchable in 注音与分离); the new set becomes active
        for a in h.project.audio:
            if a.role in ("vocals", "instrumental"):
                a.active = False
        sync = report.get("sync") if isinstance(report.get("sync"), dict) else {}
        for a in assets:
            # the separator reports sync per stem: keep each stem's own report
            a.sync_report = sync.get(a.role) if isinstance(sync.get(a.role), dict) else None
            a.sync_checked = a.sync_report is not None
            h.project.audio.append(a)
        h.save()
    return {"report": report, "assets": [a.id for a in assets]}


RANGE_PREVIEW_TTL_S = 24 * 60 * 60
RANGE_CONTEXT_MS = 1200
# ranges in one preview / apply.  Each lyric line becomes its own (short) range, so a selection of
# 24 lines is a normal "二次分离所选" run; manual ranges use the same cap.
MAX_RANGE_SEPARATIONS = 100


def _range_preview_roots(h: ProjectHandle) -> tuple[Path, Path]:
    root = store.cache_dir("separation") / "range-previews"
    project_root = root / h.project.id
    if not store.inside(root, project_root):
        raise ServiceError("局部分离预览路径无效")
    return root, project_root


def _range_preview_dir(h: ProjectHandle, preview_id: str) -> Path:
    if len(preview_id) != 32 or any(c not in "0123456789abcdef" for c in preview_id):
        raise ServiceError("局部分离预览编号无效")
    root, project_root = _range_preview_roots(h)
    path = project_root / preview_id
    if not store.inside(root, path):
        raise ServiceError("局部分离预览路径无效")
    return path


def _prune_range_previews(project_root: Path) -> None:
    if not project_root.exists():
        return
    now = time.time()
    for path in project_root.iterdir():
        if (not path.is_symlink() and path.is_dir() and store.inside(project_root, path)
                and now - path.stat().st_mtime > RANGE_PREVIEW_TTL_S):
            shutil.rmtree(path)


def _read_range_preview(h: ProjectHandle, preview_id: str) -> tuple[Path, dict]:
    preview_dir = _range_preview_dir(h, preview_id)
    manifest_path = preview_dir / "manifest.json"
    if not store.inside(preview_dir, manifest_path) or not manifest_path.is_file():
        raise ServiceError("局部分离试听结果不存在或已过期，请重新处理")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ServiceError("局部分离试听结果无法读取，请重新处理") from exc
    if not isinstance(manifest, dict) or manifest.get("project_id") != h.project.id:
        raise ServiceError("局部分离试听结果与当前项目不匹配")
    created = manifest.get("created_at")
    if not isinstance(created, (int, float)) or time.time() - created > RANGE_PREVIEW_TTL_S:
        shutil.rmtree(preview_dir, ignore_errors=True)
        raise ServiceError("局部分离试听结果已过期，请重新处理")
    entries = manifest.get("entries")
    if not isinstance(entries, list) or not entries or len(entries) > MAX_RANGE_SEPARATIONS:
        raise ServiceError("局部分离试听结果格式无效")
    return preview_dir, manifest


def _range_file(preview_dir: Path, entry_index: int, role: str, entry: dict, *, preview: bool = False) -> Path:
    if role not in ("vocals", "instrumental") or not 0 <= entry_index < MAX_RANGE_SEPARATIONS:
        raise ServiceError("局部分离试听音轨无效")
    filename = entry.get(f"{role}_preview_file") if preview else entry.get(f"{role}_file")
    if filename is None:
        filename = entry.get(f"{role}_file")
    allowed = (f"{role}-preview.flac", f"{role}-preview.wav")
    if not preview:
        allowed += (f"{role}-raw.flac", f"{role}-raw.wav")
    if filename not in allowed:
        raise ServiceError("局部分离试听文件名无效")
    path = preview_dir / str(entry_index) / filename
    if not store.inside(preview_dir, path) or not path.is_file():
        raise ServiceError("局部分离试听文件不存在，请重新处理")
    return path


def separation_range_preview_file(h: ProjectHandle, preview_id: str, entry_index: int, role: str) -> Path:
    preview_dir, manifest = _read_range_preview(h, preview_id)
    entries = manifest["entries"]
    if not isinstance(entry_index, int) or not 0 <= entry_index < len(entries):
        raise ServiceError("局部分离试听区间无效")
    entry = entries[entry_index]
    if not isinstance(entry, dict):
        raise ServiceError("局部分离试听结果格式无效")
    return _range_file(preview_dir, entry_index, role, entry, preview=True)


def _validate_range_items(h: ProjectHandle, items: Sequence[dict], device: str) -> tuple[AudioAsset, list[dict]]:
    from .audio.separation import is_known_preset

    if device not in ("auto", "cpu"):
        raise ServiceError("分离设备只能是 auto 或 cpu")
    if not items or len(items) > MAX_RANGE_SEPARATIONS:
        raise ServiceError(f"局部分离需要 1–{MAX_RANGE_SEPARATIONS} 个区间")
    original = h.project.asset("original")
    if original is None:
        raise ServiceError("请先上传原曲")
    if not store.is_sha256(original.sha256):
        raise ServiceError("原曲的内容校验值无效，请重新上传原曲")
    require_stems(h, "局部二次分离")
    normalized = []
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            raise ServiceError(f"第 {index + 1} 个区间格式无效")
        start_ms, end_ms = item.get("start_ms"), item.get("end_ms")
        if (isinstance(start_ms, bool) or not isinstance(start_ms, int)
                or isinstance(end_ms, bool) or not isinstance(end_ms, int)
                or start_ms < 0 or end_ms <= start_ms):
            raise ServiceError(f"第 {index + 1} 个区间的开始 / 结束时间无效")
        if round(end_ms * original.sample_rate / 1000) > original.num_samples:
            raise ServiceError(f"第 {index + 1} 个区间超出原曲时长")
        source = item.get("source")
        if source not in ("original", "vocals", "instrumental"):
            raise ServiceError(f"第 {index + 1} 个区间的输入音轨无效")
        if h.project.asset(source) is None:
            raise ServiceError(f"第 {index + 1} 个区间选择的{source}音轨不存在")
        preset = item.get("preset")
        if not is_known_preset(preset):
            raise ServiceError(f"第 {index + 1} 个区间的分离预设无效")
        normalized.append({"start_ms": start_ms, "end_ms": end_ms, "source": source, "preset": preset})
    return original, normalized


def validate_separation_ranges(h: ProjectHandle, items: Sequence[dict], device: str = "auto") -> None:
    _validate_range_items(h, items, device)


def _timeline_audio(h: ProjectHandle, asset: AudioAsset, sample_rate: int, num_samples: int,
                    *, stereo: bool = False) -> tuple[np.ndarray, tuple[int, int]]:
    from .audio.io import load_audio
    from .audio.resample import to_stereo

    audio, _ = load_audio(asset_path(h, asset), target_sr=sample_rate)
    if stereo:
        audio = to_stereo(audio)
    offset = int(round(asset.origin_offset_samples * sample_rate / asset.sample_rate))
    available_start = max(0, offset)
    available_end = min(num_samples, offset + audio.shape[1])
    timeline = np.zeros((audio.shape[0], num_samples), dtype=np.float32)
    if available_end > available_start:
        timeline[:, available_start:available_end] = audio[:, available_start - offset:available_end - offset]
    return timeline, (available_start, available_end)


def preview_separation_ranges(
    h: ProjectHandle, items: Sequence[dict], cancel: Optional[CancelToken] = None,
    progress: Optional[Callable[[float, str], None]] = None, device: str = "auto",
) -> dict:
    """Keep raw replacement stems and audition tracks matching the resulting applied stems."""
    from .audio.io import load_audio, write_stem, write_wav
    from .audio.separation import separate
    from .audio.resample import to_stereo

    original, normalized = _validate_range_items(h, items, device)
    vocals, instrumental = require_stems(h, "局部二次分离")
    assets = {"original": original, "vocals": vocals, "instrumental": instrumental}
    sources: dict[str, tuple[np.ndarray, tuple[int, int]]] = {}
    _, project_root = _range_preview_roots(h)
    project_root.mkdir(parents=True, exist_ok=True)
    _prune_range_previews(project_root)
    preview_id = uuid.uuid4().hex
    preview_dir = _range_preview_dir(h, preview_id)
    preview_dir.mkdir(parents=True, exist_ok=False)
    complete = False
    try:
        sr, num_samples = original.sample_rate, original.num_samples
        rows = []
        for index, item in enumerate(normalized):
            if cancel is not None:
                cancel.check()
            source_asset = assets[item["source"]]
            if item["source"] not in sources:
                sources[item["source"]] = _timeline_audio(h, source_asset, sr, num_samples)
            source_audio, (available_start, available_end) = sources[item["source"]]
            start_sample = int(round(item["start_ms"] * sr / 1000))
            end_sample = int(round(item["end_ms"] * sr / 1000))
            if start_sample < available_start or end_sample > available_end:
                raise ServiceError(f"第 {index + 1} 个区间超出了所选音轨的有效时长")
            context = int(round(RANGE_CONTEXT_MS * sr / 1000))
            process_start = max(0, start_sample - context)
            process_end = min(num_samples, end_sample + context)
            row_dir = preview_dir / str(index)
            row_dir.mkdir()
            input_path = row_dir / "segment.wav"
            write_wav(input_path, source_audio[:, process_start:process_end], sr, subtype="FLOAT")

            def row_progress(value: float, message: str, row: int = index) -> None:
                if progress:
                    frac = min(1.0, max(0.0, float(value)))
                    progress((row + frac) / len(normalized),
                             f"区间 {row + 1}/{len(normalized)} · {message}")

            result = separate(input_path, row_dir, item["preset"], cancel=cancel, progress=row_progress,
                              stall_s=SEPARATION_STALL_S, device=device)
            crop_start, crop_end = start_sample - process_start, end_sample - process_start
            raw_files: dict[str, str] = {}
            row_preview_files: dict[str, str] = {}
            for role, result_path in (("vocals", result.vocals_path), ("instrumental", result.instrumental_path)):
                stem, stem_sr = load_audio(result_path, target_sr=sr)
                if stem_sr != sr or crop_end > stem.shape[1]:
                    raise ServiceError(f"第 {index + 1} 个区间的{role}分轨长度不完整")
                cropped = stem[:, crop_start:crop_end]
                raw_dest = write_stem(row_dir / f"{role}-raw", cropped, sr)
                raw_files[role] = raw_dest.name
                audition = to_stereo(cropped)
                if item["source"] != "original" and role != item["source"]:
                    if role not in sources:
                        sources[role] = _timeline_audio(h, assets[role], sr, num_samples)
                    audition = to_stereo(sources[role][0][:, start_sample:end_sample])
                preview_dest = write_stem(row_dir / f"{role}-preview", audition, sr)
                row_preview_files[role] = preview_dest.name
                if Path(result_path).exists():
                    Path(result_path).unlink()
            shutil.rmtree(row_dir / "raw", ignore_errors=True)
            input_path.unlink(missing_ok=True)
            rows.append({
                **item, **{f"{role}_file": name for role, name in raw_files.items()},
                **{f"{role}_preview_file": name for role, name in row_preview_files.items()},
                "report": {
                    "model_filename": result.report.get("model_filename"),
                    "input_channels": result.report.get("config", {}).get("input_channels"),
                    "channel_conversion": result.report.get("config", {}).get("channel_conversion"),
                },
            })
        manifest = {
            "project_id": h.project.id, "created_at": time.time(), "device": device,
            "sample_rate": sr, "num_samples": num_samples,
            "original_sha256": original.sha256, "vocals_sha256": vocals.sha256,
            "instrumental_sha256": instrumental.sha256,
            "original_id": original.id, "vocals_id": vocals.id, "instrumental_id": instrumental.id,
            "entries": rows,
        }
        store.atomic_write_text(preview_dir / "manifest.json", json.dumps(manifest, ensure_ascii=False))
        complete = True
        if progress:
            progress(1.0, "所有区间已完成，可试听后应用")
        return {
            "preview_id": preview_id, "device": device,
            "base_sha256": {
                "original": original.sha256, "vocals": vocals.sha256, "instrumental": instrumental.sha256,
            },
            "entries": rows,
        }
    finally:
        if not complete:
            shutil.rmtree(preview_dir, ignore_errors=True)


def _verify_range_preview_assets(h: ProjectHandle, manifest: dict) -> tuple[AudioAsset, AudioAsset, AudioAsset]:
    original = h.project.asset("original")
    vocals, instrumental = require_stems(h, "应用局部二次分离")
    if (original is None or manifest.get("original_id") != original.id
            or manifest.get("vocals_id") != vocals.id
            or manifest.get("instrumental_id") != instrumental.id
            or manifest.get("original_sha256") != original.sha256
            or manifest.get("vocals_sha256") != vocals.sha256
            or manifest.get("instrumental_sha256") != instrumental.sha256
            or manifest.get("sample_rate") != original.sample_rate
            or manifest.get("num_samples") != original.num_samples):
        raise ServiceError("预览后原曲或分轨已变化，请重新处理这些区间")
    return original, vocals, instrumental


def validate_separation_range_preview(h: ProjectHandle, preview_id: str) -> None:
    _, manifest = _read_range_preview(h, preview_id)
    _verify_range_preview_assets(h, manifest)


def apply_separation_ranges(
    h: ProjectHandle, preview_id: str, cancel: Optional[CancelToken] = None,
    progress: Optional[Callable[[float, str], None]] = None,
    verify_lines: Optional[Callable[[], None]] = None,
) -> dict:
    """Apply preview rows in list order; later rows replace earlier overlapping samples."""
    from .audio.io import import_asset, load_audio, write_stem
    from .audio.resample import to_stereo

    if cancel is not None:
        cancel.check()
    preview_dir, manifest = _read_range_preview(h, preview_id)
    original, vocals, instrumental = _verify_range_preview_assets(h, manifest)
    sample_rate, num_samples = original.sample_rate, original.num_samples
    if progress:
        progress(0.05, "加载现有分轨")
    base_vocals, _ = _timeline_audio(h, vocals, sample_rate, num_samples, stereo=True)
    base_instrumental, _ = _timeline_audio(h, instrumental, sample_rate, num_samples, stereo=True)
    new_vocals, new_instrumental = base_vocals.copy(), base_instrumental.copy()
    entries = manifest["entries"]
    for index, entry in enumerate(entries):
        if cancel is not None:
            cancel.check()
        if not isinstance(entry, dict):
            raise ServiceError("局部分离试听结果格式无效")
        start_ms, end_ms = entry.get("start_ms"), entry.get("end_ms")
        if (not isinstance(start_ms, int) or not isinstance(end_ms, int)
                or start_ms < 0 or end_ms <= start_ms):
            raise ServiceError("局部分离试听区间无效")
        start_sample = int(round(start_ms * sample_rate / 1000))
        end_sample = int(round(end_ms * sample_rate / 1000))
        if end_sample > num_samples:
            raise ServiceError("局部分离试听区间超出原曲时长")
        replacement_vocals, preview_sr = load_audio(_range_file(preview_dir, index, "vocals", entry),
                                                    target_sr=sample_rate)
        replacement_instrumental, preview_sr = load_audio(
            _range_file(preview_dir, index, "instrumental", entry), target_sr=sample_rate)
        if preview_sr != sample_rate:
            raise ServiceError("试听分轨采样率与原曲不匹配")
        replacement_vocals = to_stereo(replacement_vocals)
        replacement_instrumental = to_stereo(replacement_instrumental)
        expected = end_sample - start_sample
        if replacement_vocals.shape[1] != expected or replacement_instrumental.shape[1] != expected:
            raise ServiceError(f"第 {index + 1} 个区间的试听分轨长度不匹配")
        if entry.get("source") == "original":
            new_vocals[:, start_sample:end_sample] = replacement_vocals
            new_instrumental[:, start_sample:end_sample] = replacement_instrumental
        elif entry.get("source") == "vocals":
            new_vocals[:, start_sample:end_sample] = replacement_vocals
        elif entry.get("source") == "instrumental":
            new_instrumental[:, start_sample:end_sample] = replacement_instrumental
        else:
            raise ServiceError(f"第 {index + 1} 个区间的输入音轨无效")
        if progress:
            progress(0.1 + 0.65 * (index + 1) / len(entries), f"应用区间 {index + 1}/{len(entries)}")

    adjustment_config = {
        "method": "range-reseparation", "device": manifest.get("device"),
        "ranges": [{key: entry[key] for key in ("start_ms", "end_ms", "source", "preset")}
                   for entry in entries],
    }
    output_paths = []
    for role, data in (("vocals", new_vocals), ("instrumental", new_instrumental)):
        output_paths.append(write_stem(preview_dir / f"applied-{role}", data, sample_rate))
    source = AudioSource(kind="separation", model="局部二次分离",
                         config=adjustment_config, parent_sha256=original.sha256)
    if cancel is not None:
        cancel.check()
    if progress:
        progress(0.8, "保存并更新分轨")
    with h.lock:
        _verify_range_preview_assets(h, manifest)
        if verify_lines:
            verify_lines()
        updated = [
            import_asset(output_paths[0], "vocals", h.assets_dir, source, project_dir=h.dir),
            import_asset(output_paths[1], "instrumental", h.assets_dir, source, project_dir=h.dir),
        ]
        for a in h.project.audio:
            if a.role in ("vocals", "instrumental"):
                a.active = False
        for asset in updated:
            asset.sync_checked = False
            asset.sync_report = None
            h.project.audio.append(asset)
        h.save()
    shutil.rmtree(preview_dir, ignore_errors=True)
    return {"assets": [a.id for a in updated], "ranges_applied": len(entries), "preview_id": preview_id}


def line_span_ms(h: ProjectHandle, line_id: str, result_id: Optional[str] = None) -> tuple[int, int]:
    """Use the specified review result exactly. Only legacy callers may fall back to LRC times."""
    p = h.project
    try:
        ln = p.lyrics.line(line_id)
    except KeyError:
        raise ServiceError(f"没有歌词行 {line_id}") from None
    from .align.calibration import effective_line_ends, effective_line_starts

    refresh_staleness(p)
    r = p.result(result_id)
    if r is not None and not r.stale:
        lt = next((x for x in r.lines if x.line_id == line_id), None)
        if lt is not None and lt.start_ms is not None and lt.end_ms is not None and lt.end_ms > lt.start_ms:
            return int(lt.start_ms), int(lt.end_ms)
    if result_id is not None:
        raise ServiceError("所选对齐结果已失效或没有该行时间，请刷新后重试")
    starts = effective_line_starts(p.lyrics, p.calibration)
    ends = effective_line_ends(p.lyrics, p.calibration)
    start = starts.get(line_id, (None,))[0]
    if start is None:
        raise ServiceError("这一行没有对齐时间或 LRC 时间，无法二次分离")
    end = ends.get(line_id)
    if end is None or end <= start:
        sung = p.lyrics.sung_lines()
        idx = next((k for k, x in enumerate(sung) if x.id == line_id), None)
        if idx is not None:
            for later in sung[idx + 1:]:
                s = starts.get(later.id, (None,))[0]
                if s is not None and s > start:
                    end = s
                    break
    if end is None or end <= start:
        end = start + KEEP_VOCAL_FALLBACK_MS
    orig = p.asset("original")
    if orig is not None and orig.duration_ms > 0:
        end = min(int(end), orig.duration_ms)
        start = max(0, min(int(start), end - 1))
    return int(start), int(end)


_RANGE_ROW = re.compile(r"区间 (\d+)/(\d+)")  # the preview's progress says "区间 i/N"; a line run says "第 i/N 行"


def validate_line_reseparate(h: ProjectHandle, line_id: str, source: str, preset: str,
                             device: str = "auto") -> None:
    _check_reseparate_args(h, source, preset, device)
    start, end = line_span_ms(h, line_id)
    if end - start < 20:
        raise ServiceError("该行区间太短，无法二次分离")


def _check_reseparate_args(h: ProjectHandle, source: str, preset: str, device: str) -> None:
    from .audio.separation import is_known_preset

    require_stems(h, "二次分离")
    if source not in ("original", "vocals", "instrumental"):
        raise ServiceError("输入音轨只能是 original / vocals / instrumental")
    if not is_known_preset(preset):
        raise ServiceError(f"未知的分离预设：{preset}")
    if device not in ("auto", "cpu"):
        raise ServiceError("分离设备只能是 auto 或 cpu")


def validate_lines_reseparate(h: ProjectHandle, line_ids: Sequence[str], source: str, preset: str,
                              device: str = "auto", *, result_id: Optional[str] = None,
                              expected_spans: Optional[dict[str, tuple[int, int]]] = None) -> list[tuple[str, int, int]]:
    """Check every selected line, then return its distinct ``(line_id, start_ms, end_ms)``."""
    _check_reseparate_args(h, source, preset, device)
    ids = list(dict.fromkeys(str(x) for x in line_ids if str(x or "").strip()))
    if not ids:
        raise ServiceError("请先选择要二次分离的歌词行")
    spans: list[tuple[str, int, int]] = []
    for n, line_id in enumerate(ids):
        try:
            start, end = line_span_ms(h, line_id, result_id)
        except ServiceError as e:
            raise ServiceError(f"所选的第 {n + 1} 行：{e}") from None
        if end - start < 20:
            raise ServiceError(f"所选的第 {n + 1} 行区间太短，无法二次分离")
        spans.append((line_id, start, end))
    if expected_spans is not None and expected_spans != {lid: (s, e) for lid, s, e in spans}:
        raise ServiceError("所选歌词行的时间已变化，请刷新并确认区间后重试")
    return spans


def reseparate_lines(h: ProjectHandle, line_ids: Sequence[str], source: str, preset: str,
                     device: str = "auto", cancel: Optional[CancelToken] = None,
                     progress: Optional[Callable[[float, str], None]] = None, *,
                     result_id: Optional[str] = None,
                     expected_spans: Optional[dict[str, tuple[int, int]]] = None) -> dict:
    """Re-separate several lyric lines in one run: one preview for all their spans (so the stems
    are written once, not once per line) and one apply.  Each line keeps its own aligned span."""
    spans = validate_lines_reseparate(h, line_ids, source, preset, device, result_id=result_id,
                                     expected_spans=expected_spans)

    def verify_lines() -> None:
        validate_lines_reseparate(h, line_ids, source, preset, device, result_id=result_id,
                                  expected_spans={lid: (s, e) for lid, s, e in spans})

    items = [{"start_ms": start, "end_ms": end, "source": source, "preset": preset}
             for _, start, end in spans]

    def preview_progress(frac: float, message: str = "") -> None:
        if progress:
            # the preview counts "区间 1/2"; here the ranges are lyric lines
            progress(0.8 * min(1.0, max(0.0, float(frac))), _RANGE_ROW.sub(r"第 \1/\2 行", message))

    preview = preview_separation_ranges(h, items, cancel=cancel, progress=preview_progress, device=device)
    if cancel is not None:
        cancel.check()
    if progress:
        progress(0.85, f"应用二次分离（{len(spans)} 行）")
    applied = apply_separation_ranges(
        h, preview["preview_id"], cancel=cancel, verify_lines=verify_lines,
        progress=(lambda f, m="": progress(0.85 + 0.15 * min(1.0, max(0.0, float(f))), m))
        if progress else None)
    return {"line_ids": [line_id for line_id, _, _ in spans],
            "spans": [{"line_id": line_id, "start_ms": start, "end_ms": end}
                      for line_id, start, end in spans],
            "source": source, "preset": preset,
            "assets": applied.get("assets", []),
            "ranges_applied": applied.get("ranges_applied", len(spans))}


def reseparate_line(h: ProjectHandle, line_id: str, source: str, preset: str,
                    device: str = "auto", cancel: Optional[CancelToken] = None,
                    progress: Optional[Callable[[float, str], None]] = None) -> dict:
    """Re-separate just one lyric line's audio and apply it to the stems at once.  The line's
    aligned (or LRC) span is the range; ``source`` picks which stem to feed the model
    (``instrumental`` to clean leftover vocals out of the accompaniment)."""
    out = reseparate_lines(h, [line_id], source, preset, device=device, cancel=cancel, progress=progress)
    span = out["spans"][0]
    return {"start_ms": span["start_ms"], "end_ms": span["end_ms"], "source": source, "preset": preset,
            "assets": out["assets"], "ranges_applied": out["ranges_applied"]}


def stems_current(p: Project) -> bool:
    """Vocals and instrumental exist and belong to the current original (separated from it, or
    imported without a known source).  Stems of a replaced original must not be used."""
    orig, v, i = p.asset("original"), p.asset("vocals"), p.asset("instrumental")
    if v is None or i is None:
        return False
    return all(x.source.parent_sha256 in (None, orig.sha256 if orig else None) for x in (v, i))


def require_stems(h: ProjectHandle, what: str) -> tuple[AudioAsset, AudioAsset]:
    v, i = h.project.asset("vocals"), h.project.asset("instrumental")
    if v is None or i is None:
        raise ServiceError(f"{what}需要人声和伴奏两条分轨；请先进行人声分离")
    if not stems_current(h.project):
        raise ServiceError(f"{what}需要重新进行人声分离：现有分轨来自更换前的原曲")
    return v, i


def _stem(h: ProjectHandle, asset_id: str, what: str) -> AudioAsset:
    a = next((x for x in h.project.audio if x.id == asset_id), None)
    if a is None or a.role not in ("vocals", "instrumental"):
        raise ServiceError(f"{what}：没有这条分轨")
    return a


def set_active_stem(h: ProjectHandle, asset_id: str) -> None:
    """Choose which of the kept stems of a role the player, alignment and exports use."""
    with h.lock:
        a = _stem(h, asset_id, "使用分轨")
        orig = h.project.asset("original")
        if orig is not None and a.source.parent_sha256 and a.source.parent_sha256 != orig.sha256:
            raise ServiceError("这条分轨来自更换前的原曲，不能使用；请重新分离")
        for x in h.project.audio:
            if x.role == a.role:
                x.active = x.id == a.id
        h.save()


def delete_stem(h: ProjectHandle, asset_id: str) -> None:
    """Remove one kept stem (the active one may be deleted too: the role is then empty until
    another stem is chosen or separated)."""
    with h.lock:
        a = _stem(h, asset_id, "删除分轨")
        path = a.path
        h.project.audio = [x for x in h.project.audio if x.id != a.id]
        h.save()
        drop_replaced(h, [path])


def mix_bus_gain(h: ProjectHandle, settings: dict) -> dict:
    from .audio.io import load_audio
    from .audio.mix import mix_stems

    v, i = require_stems(h, "人声保留比例")
    s = mix_settings(h.project.mix, settings)
    vd, sr = load_audio(asset_path(h, v))
    orig, ranges, version = _keep_render(h)
    inst = _render_kept_wav(h, i, orig, ranges, version, for_mix=True) if orig and version else asset_path(h, i)
    idata, _ = load_audio(inst, target_sr=sr)
    length = orig.num_samples if orig and orig.sample_rate == v.sample_rate else None
    _, rep = mix_stems(vd, idata, sr, s.vocal_keep_pct, s.instrumental_pct, s.master,
                       limiter="normalize_peak" if s.limiter == "normalize_peak" else "none", length=length)
    return {"bus_gain": rep.bus_gain, "peak_before": rep.peak_before}


def exports_dir(h: ProjectHandle) -> Path:
    return h.dir / "exports"


def export_path(h: ProjectHandle, base: str, ext: str) -> Path:
    """A new file in the project's exports folder, never an earlier export's name: ``base`` (song and
    kind, e.g. "わたぐも-karaoke-vocal40") + the local time it was made + ``ext``; ``-2``, ``-3`` …
    when another one was made in the same second.  Sorted by name, they are sorted by time."""
    import datetime as dt

    folder = exports_dir(h)
    folder.mkdir(parents=True, exist_ok=True)
    stem = f"{base}-{dt.datetime.now().strftime('%Y%m%d-%H%M%S')}"
    path, n = folder / f"{stem}{ext}", 1
    while path.exists() or path.with_name(f".{path.stem}.part{ext}").exists():
        n += 1
        path = folder / f"{stem}-{n}{ext}"
    return path


def export_mix(h: ProjectHandle, settings: dict, out_path: Optional[Path] = None, *, save: bool = True,
               cancel: Optional[CancelToken] = None) -> dict:
    import tempfile

    from .audio.mix import export_mix_wav

    v, i = require_stems(h, "导出混音")
    s = mix_settings(h.project.mix, settings)
    orig = h.project.asset("original")
    out = Path(out_path) if out_path else export_path(
        h, f"{_export_stem(h)}-mix-v{int(round(s.vocal_keep_pct))}-i{int(round(s.instrumental_pct))}", ".wav")
    out.parent.mkdir(parents=True, exist_ok=True)
    original_n = None
    if orig is not None and orig.sample_rate == v.sample_rate:
        original_n = orig.num_samples
    # written to a part file and moved into place (a download never gets half a file)
    with tempfile.TemporaryDirectory() as td:
        inst = _instrumental_with_keep(h, Path(td), i, cancel=cancel)
        rep = export_mix_wav(asset_path(h, v), inst, out, s.vocal_keep_pct, s.instrumental_pct,
                             s.master, limiter="normalize_peak" if s.limiter == "normalize_peak" else "none",
                             original_num_samples=original_n, cancel=cancel)
    if save:  # the Export page remembers its mix; other callers (burn-in) do not touch it
        with h.lock:
            h.project.mix = s
            h.save()
    rep_d = _jsonable(asdict(rep)) if hasattr(rep, "__dataclass_fields__") else _jsonable(rep)
    return {"filename": out.name, "path": str(out), "report": rep_d}


# ---------------------------------------------------------------------------
# calibration
# ---------------------------------------------------------------------------


def calibration_op(h: ProjectHandle, op: str, **kw: Any) -> None:
    from .align import calibration as C

    with h.lock:
        p = h.project
        if op == "mark":
            _line(h, kw["line_id"])
            p.calibration = C.mark_first_onset(p.calibration, p.lyrics, kw["line_id"], int(kw["marked_ms"]))
        elif op == "shift":
            p.calibration = C.set_user_shift(p.calibration, int(kw["user_shift_ms"]), p.lyrics)
        elif op == "confirm-zero":
            p.calibration = C.confirm_zero(p.calibration, p.lyrics)
        elif op == "check":
            _line(h, kw["line_id"])
            # issues are recomputed for every view, only the calibration is stored
            p.calibration, _issues = C.add_check(p.calibration, p.lyrics, kw["line_id"], int(kw["marked_ms"]))
        elif op == "undo":
            p.calibration = C.undo(p.calibration, p.lyrics)
        else:
            raise ServiceError(f"未知校准操作 {op}")
        h.save()


# ---------------------------------------------------------------------------
# alignment
# ---------------------------------------------------------------------------


def _load_for_backend(h: ProjectHandle, asset: AudioAsset, sr: int) -> np.ndarray:
    from .audio.io import load_audio

    data, _ = load_audio(asset_path(h, asset), target_sr=sr, mono=True)
    return data[0]


def _timing_revision(result: AlignmentResult, lid: str) -> str:
    """Only the selected line's edits invalidate a local rerun, including edits since undone."""
    return stable_hash([u.model_dump(mode="json", include={"unit_id", "start_ms", "end_ms", "manual",
                                                          "manual_history"})
                        for u in result.units if u.line_id == lid])


def _bounded_revision(doc: LyricsDoc, result: AlignmentResult, lid: str) -> str:
    """A force-rerun can replace locks only while its timing and hard constraint are unchanged."""
    anchor = doc.line(lid).anchor
    hard = (anchor.abs_ms, anchor.tolerance_ms) if anchor and anchor.hard else None
    return stable_hash([_timing_revision(result, lid), hard])


def run_align(h: ProjectHandle, *, line_ids: Optional[list[str]] = None, audio_role: Optional[str] = None,
              line_bounds: Optional[dict[str, tuple[int, int]]] = None,
              force_line_ids: Optional[list[str]] = None, parent_result_id: Optional[str] = None,
              config: Optional[dict] = None, cancel: Optional[CancelToken] = None,
              progress: Optional[Callable[[float, str], None]] = None, backend=None) -> AlignmentResult:
    """Run an alignment on a snapshot of the current inputs.

    The result is appended only when the run completes.  A full run becomes
    the active result; a local rerun (``line_ids``) is stored as a separate
    partial result with ``parent_result_id`` and never overwrites anything.
    """
    from .align.backends import get_backend
    from .align.emission_cache import EmissionCache, emission_cache_key
    from .align.runner import AlignInputs, run_alignment
    from .audio.analysis import rms_envelope_db
    from .reading.profiles import get_profile

    user_progress = progress or (lambda f, m="": None)
    last_progress = {"value": 0.0}

    def progress(frac: float, msg: str = "") -> None:
        # never move the bar backwards (retries may run extra passes)
        last_progress["value"] = max(last_progress["value"], frac)
        user_progress(last_progress["value"], msg)
    with h.lock:
        if any(not ln.units() for ln in h.project.lyrics.sung_lines()):
            # readings are prepared in the project itself (not only in the snapshot): the result
            # must refer to units the project has, or it would be outdated at once
            from .reading.prepare import prepare_doc

            prepare_doc(h.project.lyrics, overwrite_rule=False)
            h.save()
        snap: Project = copy.deepcopy(h.project)
    previous = snap.result(parent_result_id)
    if parent_result_id is not None and (not line_ids or previous is None or staleness(snap, previous)):
        raise ServiceError("局部重跑的原结果不存在或已过期，请刷新后重试")
    force_lines = set(force_line_ids or [])
    bounds = line_bounds or {}
    if force_lines:
        if line_ids is None or set(line_ids) != force_lines or set(bounds) != force_lines:
            raise ServiceError("按时间范围重排时，必须为每个重排行提供行首和行尾")
        known_lines = {ln.id for ln in snap.lyrics.sung_lines()}
        unknown = force_lines - known_lines
        if unknown:
            raise ServiceError(f"不能重排不存在或不参与演唱的行：{sorted(unknown)}")
    elif bounds:
        raise ServiceError("未指定重排行，不能传入行首/行尾范围")
    cfg = snap.config
    if config:
        cfg = AlignConfig.model_validate(_deep_merge(cfg.model_dump(mode="json"), config))
    if audio_role:
        cfg = cfg.model_copy(update={"audio_role": audio_role})
    elif line_ids and previous is not None and previous.snapshot.audio_role in ("original", "vocals"):
        # Compare against the recording used by the displayed result, even after switching stems.
        cfg = cfg.model_copy(update={"audio_role": previous.snapshot.audio_role})
        if previous.snapshot.audio_role == "vocals":
            parent_stem = next((a for a in snap.audio if a.id == previous.snapshot.audio_asset_id), None)
            if parent_stem is None or staleness(snap, previous):
                raise ServiceError("局部重跑所用的人声分轨已失效，请重新对齐")
            for asset in snap.audio:
                if asset.role == "vocals":
                    asset.active = asset.id == parent_stem.id
    if not snap.lyrics.sung_lines():
        raise ServiceError("没有参与对齐的歌词行")
    skip_line_ids: list[str] = []
    if snap.mode == "lrc":
        from .align.calibration import effective_line_starts, validate_anchors

        if not effective_line_starts(snap.lyrics, snap.calibration):
            raise LrcTimesError("LRC 增强模式需要有效的行时间；请补充时间或切换到普通模式")
        orig = snap.asset("original")
        found = validate_anchors(snap.lyrics, snap.calibration, orig.duration_ms if orig else None)
        # lines after the end of the audio (a shortened video, e.g. a TV-size cut with full lyrics):
        # left out of the alignment with a note, instead of giving up the LRC times of the whole song
        skip_line_ids = [i.line_id for i in found if i.code == "anchor_out_of_range" and i.line_id]
        errors = [i for i in found if i.severity == "error" and i.code != "anchor_out_of_range"]
        if errors:
            raise LrcTimesError("锚点需要修正: " + "; ".join(i.message for i in errors[:5]))
        if skip_line_ids and len(skip_line_ids) >= len(snap.lyrics.sung_lines()):
            raise LrcTimesError("所有歌词行的时间都在音频结束之后：歌词和音频可能不是同一首歌或同一版本")
    original = snap.asset("original")
    if original is None:
        raise ServiceError("请先上传原曲")
    for lid in force_lines:
        start_ms, end_ms = bounds[lid]
        if start_ms < 0 or end_ms <= start_ms or end_ms > original.duration_ms:
            raise ServiceError(f"行 {lid} 的行首/行尾范围无效")
        anchor = snap.lyrics.line(lid).anchor
        if anchor is not None and anchor.hard and (
            start_ms > anchor.abs_ms + anchor.tolerance_ms or end_ms <= anchor.abs_ms - anchor.tolerance_ms
        ):
            raise ServiceError(f"行 {lid} 的重排范围与硬锚点冲突，请调整范围或修改、解除硬锚点")
    # stems of a replaced original are never used (not as input, not for singing / rest detection)
    roles = ["original"] + (["vocals"] if stems_current(snap) else [])
    if cfg.audio_role not in roles:
        if snap.asset("vocals") is not None:
            raise ServiceError("选择了人声作为对齐输入，但现有人声分轨来自更换前的原曲；请重新进行人声分离")
        raise ServiceError("选择了人声作为对齐输入，但项目中没有人声分轨（请先分离或导入）")

    progress(0.02, "加载模型")
    backend = backend or get_backend(cfg)
    info = backend.info()
    profile = get_profile(info.profile)
    cache = EmissionCache(store.cache_dir("emissions"))
    sr = backend.sample_rate
    emissions: dict[str, Emission] = {}
    assets = {r: snap.asset(r) for r in roles}

    def emission_for(role: str) -> Emission:
        if role in emissions:
            return emissions[role]
        asset = assets[role]
        key = emission_cache_key(asset.sha256, role, asset.origin_offset_samples, info, cfg.chunk_s,
                                 cfg.context_s, f"resample_poly->{sr}")
        em = cache.get(key)
        if em is None:
            progress(0.05, f"声学推理（{role}）")
            if cancel is not None:
                cancel.check()
            audio = _load_for_backend(h, asset, sr)
            origin = int(round(asset.origin_offset_samples * sr / asset.sample_rate))

            first_pass = not emissions

            def sub_progress(frac: float, msg: str = "") -> None:
                if first_pass:
                    progress(0.05 + 0.6 * frac, msg or f"声学推理（{role}）")
                else:
                    # a retry needs another track: keep the bar where it is, update the text
                    progress(last_progress["value"], f"重试：声学推理（{role}）{int(frac * 100)}%")

            em = backend.emissions(audio, origin_samples=origin, cancel=cancel, progress=sub_progress)
            if cancel is not None:
                cancel.check()
            cache.put(key, em, info, complete=True)
            em.cache_key = key
        emissions[role] = em
        return em

    envelopes: dict[str, tuple[np.ndarray, float]] = {}

    def energy_for(role: str) -> tuple[np.ndarray, float]:
        if role not in envelopes:
            from .audio.io import load_audio

            asset = assets[role]
            data, asr = load_audio(asset_path(h, asset), mono=True)
            hop = 10.0
            env = rms_envelope_db(data[0], asr, hop_ms=hop)
            # index i must mean i*hop ms on the *original* timeline: a track whose sample 0 lies
            # later (origin offset) is padded with silence in front, an earlier one cut
            shift = int(round(asset.origin_offset_samples * 1000.0 / asset.sample_rate / hop))
            if shift > 0:
                env = np.concatenate([np.full(shift, float(env.min()) if env.size else -120.0, dtype=env.dtype), env])
            elif shift < 0:
                env = env[-shift:]
            envelopes[role] = (env, hop)
        return envelopes[role]

    # acoustic scores for the chosen input first, so progress stays monotonic
    emission_for(cfg.audio_role)
    inp = AlignInputs(
        # info again after the first inference: it knows the device used (and any GPU → CPU fallback)
        lyrics=snap.lyrics, mode=snap.mode, calibration=snap.calibration, config=cfg, backend_info=backend.info(),
        tokenize=backend.tokenize, profile=profile, emission_for=emission_for, available_roles=roles,
        audio_assets={r: a for r, a in assets.items() if a is not None}, audio_duration_ms=original.duration_ms,
        energy_for=energy_for, previous=previous, line_ids=line_ids,
        line_bounds=bounds, force_line_ids=force_lines,
        skip_line_ids=[x for x in skip_line_ids if line_ids is None or x in line_ids],
        original_sha256=original.sha256,
    )

    def run_progress(frac: float, msg: str = "") -> None:
        progress(0.65 + 0.35 * frac, msg or "解码")

    result = run_alignment(inp, cancel=cancel, progress=run_progress)
    if force_lines:
        result.stats["force_realign_line_ids"] = sorted(force_lines)
        result.stats["bounded_revisions"] = {lid: _bounded_revision(snap.lyrics, result, lid) for lid in force_lines}
    if cancel is not None:
        cancel.check()
    if line_ids:
        result.parent_result_id = previous.id if previous else None
        if previous:
            result.stats["parent_timing_revisions"] = {lid: _timing_revision(previous, lid) for lid in line_ids}
    with h.lock:
        h.project.results.append(result)
        if not line_ids:
            h.project.active_result_id = result.id
        refresh_staleness(h.project)
        h.save()
    return result


def get_result(h: ProjectHandle, result_id: str) -> AlignmentResult:
    r = h.project.result(result_id)
    if r is None:
        raise ServiceError(f"没有对齐结果 {result_id}")
    refresh_staleness(h.project)
    return r


def activate_result(h: ProjectHandle, result_id: str) -> None:
    with h.lock:
        get_result(h, result_id)
        h.project.active_result_id = result_id
        h.save()


def align_line_sequence(h: ProjectHandle, result_id: str, line_id: str, start_ms: int) -> list[UnitTiming]:
    """Save a non-overlapping sequential timing correction for one line."""
    from .project.edits import EditError, align_line_sequence as align

    with h.lock:
        target = get_result(h, result_id)
        if target.stale:
            raise ServiceError("当前结果已过期，请重新对齐")
        source_issues = [i for i in target.issues if i.line_id == line_id]
        original = h.project.asset("original")
        try:
            units = align(target, line_id, start_ms, duration_ms=original.duration_ms if original else None)
        except EditError as e:
            raise ServiceError(str(e)) from e
        _recheck_adopted(h.project, target, [line_id], source_issues)
        h.save()
        return units


def restore_line(h: ProjectHandle, result_id: str, line_id: str,
                 manuals: dict[str, Optional[dict]]) -> list[UnitTiming]:
    """Restore a complete sequence on a copy so invalid undo payloads cannot partially apply."""
    from .project.edits import restore_manual

    with h.lock:
        target = get_result(h, result_id)
        if target.stale:
            raise ServiceError("当前结果已过期，请重新对齐")
        ids = {u.unit_id for u in target.units if u.line_id == line_id}
        if not ids or ids != set(manuals):
            raise ServiceError("整行撤销缺少单元或单元已变化，请刷新后重试")
        draft = target.model_copy(deep=True)
        original = h.project.asset("original")
        try:
            units = [restore_manual(draft, u.unit_id, manuals[u.unit_id],
                                    duration_ms=original.duration_ms if original else None)
                     for u in draft.units if u.line_id == line_id]
        except ValueError as e:
            raise ServiceError(f"无法恢复整行时间：{e}") from e
        _recheck_adopted(h.project, draft, [line_id], [i for i in target.issues if i.line_id == line_id])
        target.units, target.lines, target.issues = draft.units, draft.lines, draft.issues
        h.save()
        return units


def adopt_lines(h: ProjectHandle, result_id: str, line_ids: list[str], *, from_result_id: Optional[str] = None,
                candidate_id: Optional[str] = None, override_locked: bool = False) -> AlignmentResult:
    """Copy unit times of ``line_ids`` from a rerun / candidate into ``result_id``."""
    with h.lock:
        target = get_result(h, result_id)
        if target.stale:
            raise ServiceError("当前结果已过期，请重新对齐")
        if candidate_id and from_result_id:
            raise ServiceError("只能指定一个采用来源")
        src_lines = {}
        src_issues: list[Issue] = []
        if candidate_id:
            if override_locked:
                raise ServiceError("候选结果不能覆盖人工锁定单元")
            cand = next((c for c in target.candidates if c.id == candidate_id), None)
            if cand is None:
                raise ServiceError("没有该候选")
            source_units = cand.units
            line_ids = line_ids or [cand.line_id]
            if line_ids != [cand.line_id]:
                raise ServiceError("候选不属于所选行")
            label = f"candidate:{cand.label}"
            from .align.runner import PLAIN_CHECK_LABEL

            # the placement found without the lyrics' times: the line's LRC anchor and window no longer judge it
            no_anchor = cand.label == PLAIN_CHECK_LABEL
        elif from_result_id:
            src = get_result(h, from_result_id)
            if override_locked and not set(line_ids).issubset(set(src.stats.get("force_realign_line_ids", []))):
                raise ServiceError("该重跑结果未按行首/行尾重排，不能覆盖人工锁定单元")
            if src.stale or src.parent_result_id != target.id or src.id == target.id:
                raise ServiceError("重跑结果已过期或不属于当前结果，请重新运行")
            revisions = src.stats.get("parent_timing_revisions", {})
            src_lines = {lt.line_id: lt for lt in src.lines}
            for lid in line_ids:
                lt = src_lines.get(lid)
                if lt is None or lt.status != "ok" or lt.start_ms is None or lt.end_ms is None:
                    raise ServiceError(f"行 {lid} 重跑失败或时间不完整，无法采用")
                if (override_locked or lid in revisions) and revisions.get(lid) != _timing_revision(target, lid):
                    raise ServiceError(f"行 {lid} 的时间已修改或候选来自旧版本，请重新运行")
                if lid in src.stats.get("force_realign_line_ids", []):
                    expected = src.stats.get("bounded_revisions", {}).get(lid)
                    if expected != _bounded_revision(h.project.lyrics, src, lid):
                        raise ServiceError(f"行 {lid} 的重排时间或硬锚点已变化，请重新运行")
            src_issues = [i for i in src.issues if i.line_id in line_ids]
            source_units = src.units
            label = f"result:{from_result_id}"
            no_anchor = False
        else:
            raise ServiceError("需要 from_result_id 或 candidate_id")
        # Validate the entire request before replacing even one timing.
        if not line_ids or len(set(line_ids)) != len(line_ids):
            raise ServiceError("请选择要采用的行，不能重复选择")
        original = h.project.asset("original")
        target_lines = {lt.line_id for lt in target.lines}
        by_id: dict[str, UnitTiming] = {}
        for lid in line_ids:
            old = [u for u in target.units if u.line_id == lid]
            new = [u for u in source_units if u.line_id == lid]
            if lid not in target_lines or not old or len(old) != len(new):
                raise ServiceError(f"行 {lid} 单元不完整，无法采用")
            prev_end = 0
            for u, incoming in zip(old, new):
                if u.unit_id != incoming.unit_id or u.segment_id != incoming.segment_id or u.unit_id in by_id:
                    raise ServiceError("单元不一致（读音分组已变化），无法直接采用；请完整重跑")
                if (incoming.status != "ok" or incoming.start_ms is None or incoming.end_ms is None
                        or not prev_end <= incoming.start_ms < incoming.end_ms
                        or (original and incoming.end_ms > original.duration_ms)):
                    raise ServiceError(f"行 {lid} 候选失败、时间不完整或无效，无法采用")
                prev_end = incoming.end_ms
                by_id[u.unit_id] = incoming
            if not override_locked and any(u.locked for u in old):
                merged = [u if u.locked else v for u, v in zip(old, new)]
                end = 0
                for u in merged:
                    if u.start_ms is None or u.end_ms is None or not end <= u.start_ms < u.end_ms:
                        raise ServiceError(f"行 {lid} 与人工锁定时间冲突，无法采用")
                    end = u.end_ms
            if lid in src_lines and (src_lines[lid].start_ms, src_lines[lid].end_ms) != (new[0].start_ms, prev_end):
                raise ServiceError(f"行 {lid} 重跑时间与单元不一致，无法采用")
        adopted = 0
        for i, u in enumerate(target.units):
            if u.unit_id in by_id and (override_locked or not u.locked):
                newu = by_id[u.unit_id].model_copy(deep=True)
                # Adopting new times retires the target's unlocked override. Keep
                # the target history, never the rerun's manual state or flags.
                newu.manual_history = list(u.manual_history)
                if u.manual is not None and u.manual not in newu.manual_history:
                    newu.manual_history.append(u.manual.model_copy())
                if override_locked:
                    from .models import ManualEdit

                    newu.manual_history.append(ManualEdit(start_ms=u.start_ms, end_ms=u.end_ms, locked=u.locked,
                                                        note="按边界重排替换前"))
                newu.manual = None
                newu.flags = [f for f in newu.flags if f not in ("manual", "adopted")
                              and not f.startswith("manual-resolved:")] + ["adopted"]
                target.units[i] = newu
                adopted += 1
        for i, lt in enumerate(target.lines):
            if lt.line_id in line_ids:
                if lt.line_id in src_lines:
                    target.lines[i] = src_lines[lt.line_id].model_copy(deep=True)
                units = [u for u in target.units if u.line_id == lt.line_id]
                st = [u.start_ms for u in units if u.start_ms is not None]
                en = [u.end_ms for u in units if u.end_ms is not None]
                target.lines[i].start_ms = min(st) if st else None
                target.lines[i].end_ms = max(en) if en else None
                target.lines[i].candidate = label
                if no_anchor:
                    target.lines[i].anchor_residual_ms = target.lines[i].window_ms = None
                elif target.lines[i].anchor_ms is not None and target.lines[i].start_ms is not None:
                    target.lines[i].anchor_residual_ms = target.lines[i].start_ms - target.lines[i].anchor_ms
        _recheck_adopted(h.project, target, list(line_ids), src_issues)
        target.stats["adoptions"] = target.stats.get("adoptions", 0) + adopted
        h.save()
        return target


def _recheck_adopted(p: Project, target: AlignmentResult, line_ids: list[str], src_issues: list[Issue]) -> None:
    """Issues of adopted lines describe the adopted times: the checks are run again for them
    (and for the line after each, whose overlap / order with them may have changed); evidence
    the checks cannot recompute here (stability, singing in a rest, …) comes from the source."""
    from .align import checks as chk

    ids = set(line_ids)
    voices = {ln.id: ln.voice for ln in p.lyrics.lines}
    # check_lines compares consecutive timed lines within each independent voice.
    after: set[str] = set()
    pending: set[str] = set()
    for lt in target.lines:
        voice = voices.get(lt.line_id, "main")
        if voice in pending and lt.start_ms is not None:
            after.add(lt.line_id)
            pending.remove(voice)
        if lt.line_id in ids:
            pending.add(voice)
    keep = []
    for i in target.issues:
        if i.code == "low_confidence":
            continue
        if i.line_id in ids and (i.code in chk.CHECK_CODES or i.code in ("unstable_boundary", "decode_failed",
                                                                         "boundary_conflict", "tail_unresolved",
                                                                         "mode_disagree")):
            continue
        if i.line_id in after and i.code in ("order_conflict", "line_overlap"):
            continue
        keep.append(i)
    keep += [i for i in src_issues if i.code in ("unstable_boundary", "unit_in_rest", "boundary_conflict",
                                                 "tail_unresolved")]
    # singing a line is now placed over is no longer uncovered; the cross check is judged on the new times
    keep = [i for i in keep if not (i.code == "uncovered_singing" and chk.uncovered_now_covered(i, target.lines))]
    from .align.runner import PLAIN_CHECK_LABEL

    plain = {c.line_id: c for c in target.candidates if c.label == PLAIN_CHECK_LABEL and c.line_id in ids}
    for lid, c in plain.items():
        lt = next((x for x in target.lines if x.line_id == lid), None)
        st = [u.start_ms for u in c.units if u.start_ms is not None]
        if lt is not None and lt.start_ms is not None and st:
            again = chk.mode_disagree(lid, lt.start_ms, min(st), target.config.checks.cross_check_ms)
            if again is not None:
                keep.append(again)
    cfg = target.config.checks
    units = [u for u in target.units if u.line_id in ids]
    for u in units:
        u.flags = [f for f in u.flags if f not in ("short_unit", "long_unit", "illegal_interval", "line_gap",
                                                  "unit_overlap")]
    line_flags = ("incomplete", "anchor_deviation", "window_edge", "order_conflict", "line_overlap")
    lines_by_id = {lt.line_id: lt for lt in target.lines}
    for lid in ids:
        if lid in lines_by_id:
            lines_by_id[lid].flags = [f for f in lines_by_id[lid].flags if f not in line_flags]
    cov_issues, _ = chk.check_coverage(units, [lines_by_id[x] for x in line_ids if x in lines_by_id], cfg)
    new = (chk.check_units(units, cfg) + chk.check_line_gaps(units, cfg) + cov_issues
           + chk.check_unit_order(units, voices))
    # Confidence uses the song-wide score distribution and excludes manual units.
    # Even an edit to another line can change the sample count or threshold.
    for u in target.units:
        if "low_confidence" in u.flags:
            u.flags.remove("low_confidence")
    new += chk.check_confidence(target.units)
    # line checks look at neighbours too: run them on copies, take over what concerns these lines
    copies = [lt.model_copy(deep=True) for lt in target.lines]
    for c in copies:
        c.flags = [f for f in c.flags if f not in line_flags]
    orig = p.asset("original")
    line_issues = chk.check_lines(copies, cfg, voices, orig.duration_ms if orig else None)
    by_copy = {c.line_id: c for c in copies}
    for lid in ids | after:
        lt, c = lines_by_id.get(lid), by_copy.get(lid)
        if lt is None or c is None:
            continue
        take = line_flags[1:] if lid in ids else ("order_conflict", "line_overlap")
        lt.flags = [f for f in lt.flags if f not in take] + [f for f in c.flags if f in take]
    new += [i for i in line_issues if i.line_id in ids or (i.line_id in after and i.code in ("order_conflict",
                                                                                             "line_overlap"))]
    target.issues = keep + [i for i in new if i.code != "low_coverage"]


# ---------------------------------------------------------------------------
# export
# ---------------------------------------------------------------------------


def export(h: ProjectHandle, fmt: str, result_id: Optional[str] = None):
    from .project.exports import export as _export

    refresh_staleness(h.project)
    if fmt == "karaoke-ass":
        from .project.exports import ExportOutput

        text, warnings = karaoke_ass(h)
        return ExportOutput("karaoke.ass", "text/plain", text, warnings)
    result = get_result(h, result_id) if result_id else h.project.result()
    advance = h.project.karaoke.timing.advance_ms
    if fmt in ("lrc-line", "lrc-unit") and advance and result is not None:
        # the same "show lyrics early" setting as the karaoke subtitles; data exports keep real times
        result = result.model_copy(deep=True)
        for u in result.units:
            if u.start_ms is not None:
                u.start_ms = max(0, u.start_ms - advance)
            if u.end_ms is not None:
                u.end_ms = max(0, u.end_ms - advance)
    try:
        out = _export(h.project, fmt, result)
    except ValueError as e:
        raise ServiceError(str(e)) from e
    if fmt in ("lrc-line", "lrc-unit") and advance:
        out.warnings.append(f"已按“歌词提前显示”把所有时间提前 {advance} ms（alignment.json / CSV 保持原始时间）")
    return out
