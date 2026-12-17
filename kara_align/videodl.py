"""Video / audio download with yt-dlp (https://github.com/yt-dlp/yt-dlp), for the web UI's 工具箱."""

from __future__ import annotations

from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

KINDS = ("video", "audio")
MAX_DURATION_S = 60 * 60  # refuse anything longer: it is saved to disk directly


def default_dir(home: Path) -> Path:
    """The default download folder: ``Source`` next to the projects folder."""
    return Path(home) / "Source"


class VideoDownloadError(Exception):
    """A download failure with a message meant for the user."""


def check_url(url: str) -> str:
    url = (url or "").strip()
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise VideoDownloadError("请输入 http(s) 开头的视频链接")
    return url


def download(url: str, kind: Literal["video", "audio"], dest_dir: Path) -> tuple[Path, str]:
    """Download ``url`` into ``dest_dir`` (created when missing); returns (file, title)."""
    try:
        import yt_dlp
    except ImportError:
        raise VideoDownloadError("没有安装 yt-dlp：请在运行本服务的 Python 环境里执行 pip install yt-dlp") from None
    url = check_url(url)
    if kind not in KINDS:
        raise VideoDownloadError("kind 只能是 video 或 audio")
    try:
        dest_dir.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise VideoDownloadError(f"无法创建保存文件夹：{e}") from None
    before = {f.name: f.stat().st_mtime for f in dest_dir.iterdir()} if dest_dir.is_dir() else {}
    opts: dict = {
        "outtmpl": str(dest_dir / "%(title).80s.%(ext)s"),
        "restrictfilenames": False,
        "noplaylist": True,
        "overwrites": True,  # downloading the same link again replaces the earlier file
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,  # progress bars would spam (or break) the server's terminal
        "socket_timeout": 30,
        "retries": 3,
        "windowsfilenames": True,
    }
    if kind == "audio":
        opts["format"] = "bestaudio/best"
        opts["postprocessors"] = [{
            "key": "FFmpegExtractAudio",
            "preferredcodec": "mp3",
            "preferredquality": "192",
        }]
    else:
        opts["format"] = "bv*+ba/b"
        opts["merge_output_format"] = "mp4"
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
    except yt_dlp.utils.DownloadError as e:
        # partial downloads (.part / .ytdl) are litter in a folder the user chose
        for f in dest_dir.iterdir():
            if f.name not in before and f.suffix in (".part", ".ytdl"):
                f.unlink(missing_ok=True)
        raise VideoDownloadError(_readable(str(e))) from None
    if info is None:
        raise VideoDownloadError("没有获取到视频信息")
    duration = info.get("duration")
    new = [f for f in dest_dir.iterdir()
           if f.is_file() and (f.name not in before or f.stat().st_mtime > before[f.name])]
    if isinstance(duration, (int, float)) and duration > MAX_DURATION_S:
        for f in new:
            f.unlink(missing_ok=True)
        raise VideoDownloadError("视频超过 1 小时，太长了，请换短一些的视频")
    files = sorted(new, key=lambda f: f.stat().st_size, reverse=True)
    if not files:
        raise VideoDownloadError("下载没有产出文件")
    return files[0], str(info.get("title") or files[0].stem)


def _readable(message: str) -> str:
    """yt-dlp's raw message trimmed to the useful part (it prefixes with ERROR: [site] id:)."""
    text = message.replace("ERROR:", "").strip()
    for sep in ("]: ", ": "):
        if sep in text:
            text = text.split(sep, 1)[1] if text.startswith("[") else text
            break
    low = text.lower()
    if "10054" in text or "connection reset" in low or "timed out" in low or "10060" in text:
        return f"连不上视频网站（网络被重置或超时）：如需代理请设置后重试。原始信息：{text}"
    return text
