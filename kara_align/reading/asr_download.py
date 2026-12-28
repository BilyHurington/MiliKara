"""Subprocess helper to download a Hugging Face ASR model cleanly.

Runs in its own Python process with ``HF_HUB_OFFLINE`` / ``TRANSFORMERS_OFFLINE``
unset so that offline launchers (``MiliKara.command`` / ``MiliKara.bat``) can
still fetch an optional ASR preset on demand.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from pathlib import Path

from .hf_sources import (
    SOURCE_LABELS,
    format_download_error,
    is_disk_full_error,
    is_official_endpoint,
    is_retryable_download_error,
    mirror_xet_disabled,
    probe_endpoint,
    probe_endpoint_bounded,
    resolve_endpoints,
)

_SAVED_ENV_KEYS = (
    "HF_HUB_OFFLINE",
    "TRANSFORMERS_OFFLINE",
    "HF_ENDPOINT",
    "HF_HUB_DISABLE_XET",
    "HF_HUB_DISABLE_SYMLINKS_WARNING",
)


def _emit(event: str, **payload) -> None:
    print(json.dumps({"event": event, **payload}, ensure_ascii=False), flush=True)


def _dereference_symlinks(repo_cache: Path) -> None:
    """Replace snapshot symlinks with real files (needed on Windows without symlink privileges)."""
    for p in sorted(repo_cache.rglob("*")):
        if p.is_symlink():
            target = p.resolve(strict=True)
            p.unlink()
            shutil.copy2(target, p)
    shutil.rmtree(repo_cache / "blobs", ignore_errors=True)


def _prewarm_symlink_support(repo_cache: Path) -> None:
    """Populate huggingface_hub's per-directory symlink check on the main thread
    before snapshot_download spawns parallel worker threads (avoids Windows WinError 1314 race)."""
    try:
        from huggingface_hub import file_download

        check = getattr(file_download, "are_symlinks_supported", None)
        if check is not None:
            check(repo_cache)
    except Exception:
        pass


def download_model(
    model_id: str,
    cache_dir: Path,
    revision: str | None = None,
    *,
    dereference: bool = False,
    source: str = "auto",
    custom_endpoint: str = "",
    probe_timeout: float = 4.5,
) -> Path:
    saved_env = {k: os.environ.get(k) for k in _SAVED_ENV_KEYS}
    try:
        os.environ.pop("HF_HUB_OFFLINE", None)
        os.environ.pop("TRANSFORMERS_OFFLINE", None)
        os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")

        cache_dir.mkdir(parents=True, exist_ok=True)
        repo_cache = cache_dir / ("models--" + model_id.replace("/", "--"))
        had_repo_cache = repo_cache.exists()
        _emit("start", model_id=model_id, cache_dir=str(cache_dir), source=source)
        _emit(
            "status",
            message="正在测速选择最佳下载源…" if source == "auto" else f"正在连接{SOURCE_LABELS.get(source, source)}…",
        )

        candidates, failures = resolve_endpoints(
            source,
            model_id,
            custom_endpoint=custom_endpoint,
            timeout=probe_timeout,
        )
        if not candidates:
            raise RuntimeError(format_download_error(model_id, failures))

        with mirror_xet_disabled(not is_official_endpoint(candidates[0][1])):
            from huggingface_hub import snapshot_download

        _prewarm_symlink_support(repo_cache)

        def _run_snapshot(ep: str) -> Path:
            official = is_official_endpoint(ep)
            with mirror_xet_disabled(not official):
                return Path(
                    snapshot_download(
                        repo_id=model_id,
                        revision=revision or None,
                        cache_dir=str(cache_dir),
                        local_files_only=False,
                        endpoint=ep,
                        etag_timeout=5,
                        token=None if official else False,
                    )
                )

        snap: Path | None = None
        try:
            for idx, (src_key, ep) in enumerate(candidates):
                src_label = SOURCE_LABELS.get(src_key, src_key)
                if idx > 0:
                    ok, _dt, reason = probe_endpoint_bounded(
                        ep, model_id, timeout=probe_timeout, probe_fn=probe_endpoint
                    )
                    if not ok:
                        failures.append((src_label, reason))
                        continue
                _emit("source", source=src_key, endpoint=ep, label=src_label, fallback=(idx > 0))
                try:
                    try:
                        snap = _run_snapshot(ep)
                    except OSError as exc:
                        if getattr(exc, "winerror", None) != 1314:
                            raise
                        _prewarm_symlink_support(repo_cache)
                        snap = _run_snapshot(ep)
                    break
                except Exception as exc:
                    if is_disk_full_error(exc):
                        raise RuntimeError("磁盘空间不足，无法继续下载模型，请清理磁盘空间后重试") from exc
                    reason = str(exc) if isinstance(exc, RuntimeError) else f"{type(exc).__name__}: {exc}"
                    failures.append((src_label, reason))
                    if idx + 1 < len(candidates) and is_retryable_download_error(exc):
                        next_key = candidates[idx + 1][0]
                        _emit(
                            "fallback",
                            from_source=src_key,
                            to_source=next_key,
                            reason=reason,
                            message=f"{src_label}连接异常，正在尝试切换至{SOURCE_LABELS.get(next_key, next_key)}…",
                        )
                        continue
                    raise RuntimeError(format_download_error(model_id, failures)) from exc
            if snap is None:
                raise RuntimeError(format_download_error(model_id, failures))
        except Exception:
            if not had_repo_cache and repo_cache.is_dir():
                try:
                    repo_cache.rmdir()
                except OSError:
                    pass
            raise

        if dereference or os.name == "nt":
            if repo_cache.is_dir():
                _dereference_symlinks(repo_cache)
        _emit("done", model_id=model_id, snapshot_dir=str(snap))
        return snap
    finally:
        for k, val in saved_env.items():
            if val is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = val


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Download an ASR model into MiliKara's models/asr cache")
    ap.add_argument("--model-id", required=True)
    ap.add_argument("--cache-dir", required=True)
    ap.add_argument("--revision", default="")
    ap.add_argument("--dereference", action="store_true")
    ap.add_argument("--source", default="auto")
    ap.add_argument("--custom-endpoint", default="")
    ap.add_argument("--probe-timeout", type=float, default=4.5)
    args = ap.parse_args(argv)
    try:
        download_model(
            args.model_id,
            Path(args.cache_dir).expanduser().resolve(),
            args.revision or None,
            dereference=args.dereference,
            source=args.source,
            custom_endpoint=args.custom_endpoint,
            probe_timeout=args.probe_timeout,
        )
        return 0
    except Exception as exc:
        msg = str(exc) if isinstance(exc, RuntimeError) else f"{type(exc).__name__}: {exc}"
        _emit("error", message=msg)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
