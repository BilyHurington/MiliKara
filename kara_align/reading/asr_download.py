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


def download_model(model_id: str, cache_dir: Path, revision: str | None = None, *, dereference: bool = False) -> Path:
    os.environ.pop("HF_HUB_OFFLINE", None)
    os.environ.pop("TRANSFORMERS_OFFLINE", None)
    from huggingface_hub import snapshot_download

    cache_dir.mkdir(parents=True, exist_ok=True)
    _emit("start", model_id=model_id, cache_dir=str(cache_dir))
    snap = Path(
        snapshot_download(
            repo_id=model_id,
            revision=revision or None,
            cache_dir=str(cache_dir),
            local_files_only=False,
        )
    )
    if dereference or os.name == "nt":
        repo_cache = cache_dir / ("models--" + model_id.replace("/", "--"))
        if repo_cache.is_dir():
            _dereference_symlinks(repo_cache)
    _emit("done", model_id=model_id, snapshot_dir=str(snap))
    return snap


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Download an ASR model into MiliKara's models/asr cache")
    ap.add_argument("--model-id", required=True)
    ap.add_argument("--cache-dir", required=True)
    ap.add_argument("--revision", default="")
    ap.add_argument("--dereference", action="store_true")
    args = ap.parse_args(argv)
    try:
        download_model(
            args.model_id,
            Path(args.cache_dir).expanduser().resolve(),
            args.revision or None,
            dereference=args.dereference,
        )
        return 0
    except Exception as exc:
        _emit("error", message=f"{type(exc).__name__}: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
