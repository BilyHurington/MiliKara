"""Re-encode audio with ffmpeg: the NCM converter's target format / quality options."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from .io import AudioError, ffmpeg_path

# format -> (encoder, media type); lossy formats take a bitrate, lossless ones don't
FORMATS: dict[str, tuple[str, str]] = {
    "mp3": ("libmp3lame", "audio/mpeg"),
    "wav": ("pcm_s16le", "audio/wav"),
    "flac": ("flac", "audio/flac"),
    "m4a": ("aac", "audio/mp4"),
    "wma": ("wmav2", "audio/x-ms-wma"),
}
LOSSY = frozenset({"mp3", "m4a", "wma"})
BITRATES_KBPS = (96, 128, 160, 192, 256, 320)
SAMPLE_RATES = (22050, 32000, 44100, 48000)  # mp3 and wma2 stop at 48 kHz
CHANNELS = (1, 2)

_ENCODE_TIMEOUT_S = 600


@dataclass(frozen=True)
class ConvertOptions:
    format: str
    bitrate_kbps: Optional[int] = None  # lossy only
    sample_rate: Optional[int] = None  # None: keep the source rate
    channels: Optional[int] = None  # None: keep the source layout

    @property
    def media_type(self) -> str:
        return FORMATS[self.format][1]


def _choice(raw: str, valid: tuple[int, ...], what: str, unit: str = "") -> Optional[int]:
    text = str(raw or "").strip().lower().removesuffix("k").removesuffix("hz")
    if text in ("", "original", "auto", "keep"):
        return None
    try:
        value = int(text)
    except ValueError:
        raise AudioError(f"{what}无效：{raw}") from None
    if value not in valid:
        allowed = " / ".join(f"{v}{unit}" for v in valid)
        raise AudioError(f"不支持的{what}：{raw}（可选 {allowed}）")
    return value


def parse_options(format: str, bitrate: str = "", sample_rate: str = "", channels: str = "") -> ConvertOptions:
    """Validate the request's choices (empty / "original" keeps the source value)."""
    fmt = str(format or "").strip().lower()
    if fmt not in FORMATS:
        raise AudioError(f"不支持的输出格式：{format or '（空）'}（可选 {' / '.join(FORMATS)}）")
    rate = _choice(sample_rate, SAMPLE_RATES, "采样率", " Hz")
    ch = _choice(channels, CHANNELS, "声道数")
    kbps = _choice(bitrate, BITRATES_KBPS, "比特率", " kbps") if fmt in LOSSY else None
    if kbps is None and fmt in LOSSY:
        kbps = 320  # no bitrate asked for a lossy format: the best one
    return ConvertOptions(format=fmt, bitrate_kbps=kbps, sample_rate=rate, channels=ch)


def convert_audio(src: Path, dest: Path, options: ConvertOptions) -> Path:
    """Transcode ``src`` into ``dest`` (its suffix is informational: the format is explicit)."""
    encoder = FORMATS[options.format][0]
    cmd = [ffmpeg_path(), "-v", "error", "-nostdin", "-y", "-i", str(src),
           "-map", "0:a:0", "-vn", "-c:a", encoder]
    if options.bitrate_kbps:
        cmd += ["-b:a", f"{options.bitrate_kbps}k"]
    if options.sample_rate:
        cmd += ["-ar", str(options.sample_rate)]
    if options.channels:
        cmd += ["-ac", str(options.channels)]
    if options.format == "m4a":
        cmd += ["-movflags", "+faststart"]
    cmd.append(str(dest))
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=_ENCODE_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        raise AudioError("转换超时（文件过大或 ffmpeg 无响应）") from None
    if proc.returncode != 0 or not dest.exists() or dest.stat().st_size == 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise AudioError(f"ffmpeg 转换失败：{detail[:300] or '没有输出'}")
    return dest
