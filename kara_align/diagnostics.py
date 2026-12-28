"""Diagnostics: a log file, a run log, and a report a user can copy into a bug report.

The log (``<home>/logs/milikara.log``, rotated: a few MB at most) gets failed tasks and jobs with
their traceback and the server's own errors.  ``report()`` says what the program runs on (version,
system, Python, torch / CUDA / MPS, onnxruntime, ffmpeg and libass, the relevant settings — never an API key), a
failure's details when asked for one, and the end of the log.

``install_console_capture()`` mirrors stdout / stderr into :data:`console` while ``milikara serve``
runs: the web UI's “Log → 终端日志” panel shows the same text the terminal shows (warnings,
tracebacks, and one line per job start / stage / end).
"""

import logging
import logging.handlers
import os
import platform
import re
import subprocess
import sys
import threading
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Deque, Optional, Tuple

from . import __version__

log = logging.getLogger("kara_align")
LOG_NAME = "milikara.log"
_configured: Optional[Path] = None


def log_path() -> Path:
    from .project.store import home_dir

    return home_dir() / "logs" / LOG_NAME


def setup_logging() -> Optional[Path]:
    """Log to the file (once per process); the console keeps showing only warnings."""
    global _configured
    if _configured is not None:
        return _configured
    path = log_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handler = logging.handlers.RotatingFileHandler(path, maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    except OSError:
        return None
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    for name in ("kara_align", "uvicorn.error"):
        lg = logging.getLogger(name)
        lg.addHandler(handler)
        if lg.level == logging.NOTSET or lg.level > logging.INFO:
            lg.setLevel(logging.INFO)
    log.propagate = False
    log.info("MiliKara %s started (Python %s, %s)", __version__, platform.python_version(), platform.platform())
    _configured = path
    return path


def failure(what: str, error: str, detail: Optional[str]) -> None:
    """A failed task / job, with its traceback, into the log."""
    log.error("%s failed: %s\n%s", what, error, (detail or "").rstrip())


# ---------------------------------------------------------------------------
# Console log: what the terminal running ``milikara serve`` shows
# ---------------------------------------------------------------------------

_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_BREAK = re.compile(r"\r\n|\r|\n")

LOG_LINES = 4000  # the ring keeps the last lines; a browser reads them in pages
MAX_LINE_CHARS = 4000


class ConsoleLog:
    """The last lines the process wrote to stdout / stderr, numbered so a reader can poll.

    ``tail`` returns only lines after ``since``; ``missed`` says some lines between the
    reader's position and the oldest kept line are gone (ring overflow or a server
    restart), so the panel can mark the gap instead of pretending to be complete.
    """

    def __init__(self, limit: int = LOG_LINES) -> None:
        self._lines: Deque[Tuple[int, str]] = deque(maxlen=limit)
        self._partial = {"out": "", "err": ""}
        self._seq = 0
        self._lock = threading.Lock()

    def write(self, stream: str, text: str) -> None:
        if not text:
            return
        with self._lock:
            parts = _BREAK.split(self._partial[stream] + text)
            self._partial[stream] = parts.pop()  # no line break yet
            for part in parts:
                self._seq += 1
                # a runaway one-line dump must not fill the browser's panel (or the ring)
                self._lines.append((self._seq, _ANSI.sub("", part).rstrip()[:MAX_LINE_CHARS]))

    def tail(self, since: Optional[int] = None, limit: int = 400) -> dict:
        """Lines after ``since``; without ``since`` the newest ``limit`` lines.

        A ``since`` beyond the newest number means the server restarted and numbering
        started over: the caller gets the newest lines and ``missed`` set.
        """
        with self._lock:
            restarted = since is not None and since > self._seq
            if restarted:
                since = None
            if since is None:
                lines = list(self._lines)[-limit:]
                missed = restarted or len(self._lines) > limit
            else:
                lines = [(n, t) for n, t in self._lines if n > since][:limit]
                missed = bool(lines) and lines[0][0] > since + 1
            return {
                "lines": [{"n": n, "text": t} for n, t in lines],
                "next": lines[-1][0] if lines else (self._seq if since is None else since),
                "earliest": self._lines[0][0] if self._lines else 0,
                "missed": missed,
            }


console = ConsoleLog()
_captured = False


class _Tee:
    """A stdout / stderr stand-in that copies text into :data:`console`, then writes it on."""

    def __init__(self, stream, which: str) -> None:
        self._stream = stream
        self._which = which

    def write(self, text):
        try:
            console.write(self._which, text)
        except Exception:  # the capture must never break the program
            pass
        return self._stream.write(text)

    def flush(self) -> None:
        self._stream.flush()

    def isatty(self) -> bool:
        return False  # no ANSI colours: the same text is shown in a web panel

    def fileno(self):
        return self._stream.fileno()

    @property
    def encoding(self):
        return getattr(self._stream, "encoding", "utf-8") or "utf-8"

    @property
    def errors(self):
        return getattr(self._stream, "errors", "replace")

    @property
    def buffer(self):
        return getattr(self._stream, "buffer", None)

    @property
    def closed(self) -> bool:
        return getattr(self._stream, "closed", False)


def install_console_capture() -> None:
    """Mirror stdout / stderr into :data:`console` (once); the terminal output stays unchanged.

    Called by ``milikara serve`` before uvicorn's config is built, so its stream handlers
    point at the mirror too: warnings and the tracebacks of failed requests get captured.
    """
    global _captured
    if _captured:
        return
    sys.stdout = _Tee(sys.stdout, "out")
    sys.stderr = _Tee(sys.stderr, "err")
    _captured = True


def console_line(text: str) -> None:
    """One timestamped line (a job's start / progress / end) for the run log and the terminal.

    Written to the ring and the real terminal directly: no duplicate line comes from the
    mirror when it is installed.
    """
    line = f"{datetime.now():%H:%M:%S} {text}"
    console.write("err", line + "\n")
    print(line, file=_unwrap(sys.stderr), flush=True)


def _unwrap(stream):
    """The stream behind our own mirrors (never unwraps anything else)."""
    while isinstance(stream, _Tee):
        stream = stream._stream
    return stream


def _tail(path: Path, lines: int) -> str:
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - 64_000))
            text = f.read().decode("utf-8", "replace")
    except OSError:
        return ""
    return "\n".join(text.splitlines()[-lines:])


def _torch() -> str:
    try:
        import torch
    except Exception:
        return "未安装"
    parts = [torch.__version__]
    try:
        if torch.cuda.is_available():
            from .gpu import describe

            parts.append(describe(torch))
        elif getattr(torch.backends, "mps", None) and torch.backends.mps.is_available():
            parts.append("MPS")
        else:
            parts.append("CPU")
    except Exception as e:
        parts.append(f"（检测显卡出错：{e}）")
    return " · ".join(parts)


def _ffmpeg() -> str:
    try:
        from .audio.io import ffmpeg_path

        exe = ffmpeg_path()
        out = subprocess.run([exe, "-hide_banner", "-version"], capture_output=True, text=True, timeout=20,
                             encoding="utf-8", errors="replace").stdout
        first = out.splitlines()[0] if out else "?"
        filters = subprocess.run([exe, "-hide_banner", "-filters"], capture_output=True, text=True, timeout=20,
                                 encoding="utf-8", errors="replace").stdout
        libass = "有 libass" if " subtitles " in filters else "没有 libass（不能生成字幕视频）"
        return f"{first} · {libass} · {exe}"
    except Exception as e:
        return f"找不到或无法运行（{e}）"


def _encoder() -> str:
    try:
        from .karaoke.render import prefer_hardware, video_encoder

        return f"{video_encoder('standard', hardware=prefer_hardware(True))[1]}（烧录进视频时）"
    except Exception as e:
        return f"?（{e}）"


def _jyutping() -> str:
    """Which Jyutping dictionary Cantonese lyrics will use (see kara_align.reading.cantonese)."""
    try:
        from .reading import cantonese

        src = cantonese.source()
        return src or "未安装（粤语读音会退回拼音）· pip install 'milikara[yue]'"
    except Exception as e:  # a broken install must not break the whole report
        return f"读取失败（{e}）"


def _onnx() -> str:
    """onnxruntime, which the MMS_FA backend needs instead of torch."""
    try:
        import onnxruntime
    except Exception:
        return "未安装（MMS_FA 后端不可用）· pip install 'milikara[fa]'"
    try:
        providers = onnxruntime.get_available_providers()
        gpu = [p for p in providers if p.startswith(("CUDA", "Dml", "CoreML"))]
        return f"{onnxruntime.__version__} · {'、'.join(gpu) if gpu else 'CPU'}"
    except Exception as e:
        return f"{getattr(onnxruntime, '__version__', '?')}（读取执行设备出错：{e}）"


def report(task: Optional[dict] = None, job: Optional[dict] = None) -> str:
    from . import settings as app_settings
    from . import updates

    lines = [
        "MiliKara 诊断信息",
        f"版本：{__version__}（{'离线版' if updates.portable_root() else '源码安装'}）",
        f"系统：{platform.platform()} · {platform.machine()}",
        f"Python：{platform.python_version()} · {sys.executable}",
        f"torch：{_torch()}",
        f"onnxruntime：{_onnx()}",
        f"ffmpeg：{_ffmpeg()}",
        f"视频编码：{_encoder()}",
        f"粤语注音：{_jyutping()}",
    ]
    try:
        s = app_settings.load()
        ai = f"开 · {s.ai.provider}" if s.ai.enabled else "关"
        lines.append(f"设置：AI 注音 {ai} · 人声分离 {'开' if s.simple.separate else '关'}（{s.simple.separation_preset}，"
                     f"{s.simple.separation_device}）· 校准 {s.simple.calibration}")
    except Exception as e:
        lines.append(f"设置：读取失败（{e}）")
    for name, item in (("任务", task), ("操作", job)):
        if item:
            lines += ["", f"失败的{name}：{item.get('kind') or item.get('name') or ''} {item.get('id', '')}".rstrip(),
                      f"错误：{item.get('error') or ''}"]
            if item.get("stages"):
                lines.append("步骤：" + " · ".join(f"{st.get('label') or st.get('key')} {st.get('status')}"
                                                 for st in item["stages"]))
            if item.get("detail"):
                lines += ["详细：", item["detail"].rstrip()]
    tail = _tail(log_path(), 60)
    if tail:
        lines += ["", f"日志（{log_path()} 的最后部分）：", tail]
    text = "\n".join(lines) + "\n"
    home = str(Path.home())
    return text.replace(home, "~") if len(home) > 3 else text  # (the user name stays private when shared)
