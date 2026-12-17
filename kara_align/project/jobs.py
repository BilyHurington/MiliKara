"""Minimal in-process job manager with real status, progress and cancel.

Jobs run in worker threads.  A job only publishes its output when it
succeeds; cancelled or failed jobs never produce a completed result.
"""

from __future__ import annotations

import re
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Callable, Literal, Optional

from ..interfaces import CancelToken, Cancelled
from ..models import new_id, utcnow

FINISHED_JOB_TTL_S = 3600.0  # finished jobs are forgotten after this

_NUMBERS = re.compile(r"\d+")  # "已用 0:03" / "12%" tick: the same stage, only its numbers move

JobStatus = Literal["queued", "running", "succeeded", "failed", "cancelled"]

# model inference, separation and encoding: one at a time across the whole app
# (heavy jobs here and the simple-mode task queue both take it)
HEAVY_LOCK = threading.Lock()
_holder = ""  # what holds HEAVY_LOCK now, for the waiting message


def run_heavy(fn: Callable[[], Any], wait_message: Optional[Callable[[str], None]] = None,
              cancel: Optional[CancelToken] = None, holder: str = "") -> Any:
    """Run ``fn`` holding :data:`HEAVY_LOCK`, reporting what it waits for meanwhile."""
    global _holder
    while not HEAVY_LOCK.acquire(timeout=0.5):
        if cancel is not None:
            cancel.check()
        if wait_message is not None:
            wait_message(f"等待{_holder}完成…" if _holder else "等待其他任务完成…")
    _holder = holder
    try:
        if cancel is not None:
            cancel.check()
        return fn()
    finally:
        _holder = ""
        HEAVY_LOCK.release()


@dataclass
class Job:
    id: str
    kind: str
    project_id: Optional[str]
    status: JobStatus = "queued"
    progress: float = 0.0
    message: str = ""
    error: Optional[str] = None
    detail: Optional[str] = None
    output: Any = None
    created: str = field(default_factory=utcnow)
    finished: Optional[str] = None
    cancel_token: CancelToken = field(default_factory=CancelToken, repr=False)
    finished_at: Optional[float] = field(default=None, repr=False)  # monotonic time, for pruning
    meta: Optional[dict[str, Any]] = None

    def to_dict(self) -> dict:
        msg = "正在取消…" if self.status == "running" and self.cancel_token.cancelled else self.message
        out = {
            "id": self.id, "kind": self.kind, "project_id": self.project_id, "status": self.status,
            "progress": round(self.progress, 4), "message": msg, "error": self.error,
            "created": self.created, "finished": self.finished,
            "output": self.output if isinstance(self.output, (dict, str, int, float, type(None))) else None,
        }
        if self.meta is not None:
            out["meta"] = self.meta
        return out


_KIND = {"align": "对齐", "separate": "人声分离", "separation-range-preview": "局部二次分离",
         "separation-range-apply": "应用局部分离结果", "burn": "字幕烧录", "ai": "AI 注音",
         "audio-readings": "听音注音", "asr-download": "下载语音识别模型", "asr-import": "导入本地模型",
         "video": "视频导出", "calibrate": "自动匹配偏移", "mix": "混音导出"}


def _console(job: "Job", text: str) -> None:
    """A job's start / stage / end also as a line in the run log (and the terminal that shows it)."""
    try:
        from ..diagnostics import console_line

        console_line(f"[{_KIND.get(job.kind, job.kind)}] {text}")
    except Exception:  # reporting must never fail the job
        pass


class JobManager:
    """Two pools: ``heavy`` (model inference / separation, serialized) and ``light``."""

    def __init__(self, heavy_workers: int = 1, light_workers: int = 2) -> None:
        self._jobs: dict[str, Job] = {}
        self._lock = threading.Lock()
        self._heavy = ThreadPoolExecutor(max_workers=heavy_workers, thread_name_prefix="kara-heavy")
        self._light = ThreadPoolExecutor(max_workers=light_workers, thread_name_prefix="kara-light")

    def submit(self, kind: str, fn: Callable[[Job], Any], *, project_id: Optional[str] = None,
               heavy: bool = True, on_success: Optional[Callable[[Job, Any], Any]] = None,
               meta: Optional[dict[str, Any]] = None) -> Job:
        job = Job(id=new_id("job"), kind=kind, project_id=project_id, meta=meta)
        with self._lock:
            self._prune()
            self._jobs[job.id] = job

        def run() -> None:
            with self._lock:
                if job.status != "queued":
                    return
                if job.cancel_token.cancelled:
                    self._finish_locked(job, "cancelled", message="已取消")
                    return
                job.status = "running"
            _console(job, f"开始 {job.id}")
            try:
                if heavy:
                    def wait(msg: str) -> None:
                        if job.cancel_token.cancelled:
                            return
                        if msg != job.message:
                            job.message = msg
                            _console(job, msg)
                    out = run_heavy(lambda: fn(job), wait, job.cancel_token, holder=f"详细模式的{_KIND.get(kind, kind)}")
                else:
                    out = fn(job)
                job.cancel_token.check()
                if on_success is not None:
                    out = on_success(job, out)
                job.output = out
                self._finish(job, "succeeded", message="完成")
            except Cancelled:
                self._finish(job, "cancelled", message="已取消")
            except Exception as e:  # report the real failure reason
                job.error = f"{type(e).__name__}: {e}"
                job.detail = traceback.format_exc(limit=8)
                from ..diagnostics import failure

                failure(f"操作 {job.kind} {job.id}", job.error, job.detail)
                self._finish(job, "failed", message="失败")

        (self._heavy if heavy else self._light).submit(run)
        return job

    def _finish_locked(self, job: Job, status: JobStatus, message: str) -> bool:
        if job.status in ("succeeded", "failed", "cancelled"):
            return False
        was_running = job.status == "running"
        job.status = status
        job.message = message
        job.finished = utcnow()
        job.finished_at = time.monotonic()
        if status == "succeeded":
            job.progress = 1.0
        return was_running

    def _finish(self, job: Job, status: JobStatus, message: str) -> None:
        with self._lock:
            was_running = self._finish_locked(job, status, message)
        if was_running:
            _console(job, {"succeeded": "完成", "failed": f"失败：{job.error or message}",
                           "cancelled": "已取消"}.get(status, message))

    def _prune(self) -> None:
        """Finished jobs are kept for a while (the page polls them, and may come back to one), then
        dropped: a long session no longer keeps every job and its output."""
        now = time.monotonic()
        for jid in [j.id for j in self._jobs.values()
                    if j.finished_at is not None and now - j.finished_at > FINISHED_JOB_TTL_S]:
            del self._jobs[jid]

    def get(self, job_id: str) -> Optional[Job]:
        return self._jobs.get(job_id)

    def list(self, project_id: Optional[str] = None) -> list[Job]:
        with self._lock:
            jobs = list(self._jobs.values())
        if project_id:
            jobs = [j for j in jobs if j.project_id == project_id]
        return sorted(jobs, key=lambda j: j.created, reverse=True)

    def cancel(self, job_id: str) -> bool:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job or job.status in ("succeeded", "failed", "cancelled"):
                return False
            job.cancel_token.cancel()
            if job.status == "queued":
                self._finish_locked(job, "cancelled", message="已取消")
            else:
                job.message = "正在取消…"
            return True

    def shutdown(self) -> None:
        with self._lock:
            jobs = list(self._jobs.values())
        for j in jobs:
            j.cancel_token.cancel()
        self._heavy.shutdown(wait=False, cancel_futures=True)
        self._light.shutdown(wait=False, cancel_futures=True)


def progress_setter(job: Job) -> Callable[[float, str], None]:
    last_text = job.message
    last_line = 0.0  # monotonic time of the last line written for this job

    def set_progress(frac: float, message: str = "") -> None:
        nonlocal last_text, last_line
        job.cancel_token.check()  # nothing overwrites "正在取消…" once cancel was requested
        job.progress = max(0.0, min(1.0, float(frac)))
        if message:
            job.message = message
            now = time.monotonic()
            # stage changes go in at once; a ticker that only counts seconds is one line / 3 s
            same_stage = _NUMBERS.sub("#", message) == _NUMBERS.sub("#", last_text)
            if message != last_text and (last_line == 0.0 or not same_stage or now - last_line >= 3.0):
                last_text = message
                last_line = now
                _console(job, f"{int(job.progress * 100)}% {message}")
    return set_progress
