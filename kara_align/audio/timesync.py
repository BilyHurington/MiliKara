"""Where a background video's timeline sits relative to the song's.

A live recording keeps its own tempo, so playing it behind the studio audio
drifts further apart every second: no single offset can hold.  Both signals are
cut into short windows and each window votes for the offset there; a robust
line through those votes gives the speed relation

    video_time = ratio * song_time + offset

``ratio`` is how much video time one second of song shows (0.96 = the video
runs 4 % fast), ``offset`` is where the song's start lies in the video (the
video's own lead-in).  A window only votes when its envelopes really agree
(``MIN_CORR``), and the line is fitted with outliers dropped, so a chorus
repeated twice cannot pull the result.
"""

from __future__ import annotations

import numpy as np

from .io import load_audio
from .resample import to_mono

ANALYSIS_SR = 22050
HOP_MS = 10.0
WIN_MS = 40.0
BAND = (250.0, 4000.0)  # the voice and the instruments both live here; low drums and hiss do not
WINDOW_MS = 6000.0
WINDOW_HOP_MS = 2000.0
SEARCH_MS = 12000.0
MIN_CORR = 0.5
MIN_INLIERS = 8
MAX_STRETCH = 2.0  # 2x faster or slower: beyond this it is not the same song


def band_envelope(x: np.ndarray, sr: int, band: tuple[float, float] = BAND) -> np.ndarray:
    """dB RMS envelope of one band, one value per ``HOP_MS`` on ``x``'s timeline."""
    from scipy.signal import butter, sosfiltfilt

    y = sosfiltfilt(butter(4, list(band), btype="bandpass", fs=sr, output="sos"), to_mono(x))
    hop = max(1, int(round(sr * HOP_MS / 1000.0)))
    win = max(1, int(round(sr * WIN_MS / 1000.0)))
    half = win // 2
    n = int(np.ceil(len(y) / hop)) if len(y) else 0
    if n == 0:
        return np.zeros(0)
    sq = np.concatenate([np.zeros(half), y * y, np.zeros(win)])
    cs = np.concatenate([[0.0], np.cumsum(sq)])
    starts = np.arange(n) * hop
    power = np.maximum((cs[starts + win] - cs[starts]) / win, 1e-14)
    level = 10 * np.log10(power)
    smooth = max(1, int(round(80 / HOP_MS)))
    return np.convolve(level, np.ones(smooth) / smooth, mode="same")


def _pearson_valid(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Correlation of ``a`` against every ``b[k:k+len(a)]`` (entry ``k`` = ``a`` shifted by k)."""
    n = len(a)
    if n == 0 or len(b) < n:
        return np.zeros(0)
    a = a - a.mean()
    na = float(np.dot(a, a))
    if na <= 0:
        return np.zeros(len(b) - n + 1)
    cc = np.correlate(b, a, mode="valid")
    cs = np.concatenate([[0.0], np.cumsum(b)])
    cs2 = np.concatenate([[0.0], np.cumsum(b * b)])
    sums = cs[n:] - cs[:-n]
    sqs = cs2[n:] - cs2[:-n]
    var = np.maximum(sqs - sums * sums / n, 1e-12)
    return cc / np.sqrt(na * var)


def _robust_line(x: np.ndarray, y: np.ndarray, iterations: int = 8) -> tuple[float, float, np.ndarray]:
    """Slope and intercept with outliers dropped (repeated MAD trimming)."""
    keep = np.ones(x.shape, bool)
    slope = intercept = 0.0
    for _ in range(iterations):
        slope, intercept = np.polyfit(x[keep], y[keep], 1)
        resid = y - (slope * x + intercept)
        mad = float(np.median(np.abs(resid[keep] - np.median(resid[keep])))) or 1.0
        nxt = np.abs(resid) <= 3.0 * 1.4826 * mad
        if int(nxt.sum()) < MIN_INLIERS:
            break
        keep = nxt
    return float(slope), float(intercept), keep


def audio_origin_ms(info: dict) -> float:
    """Decoded sample zero relative to the first picture, including audio that leads it."""
    start = info.get("start_s", 0.0)
    return (info.get("audio_start_s", start) - info.get("video_start_s", start)) * 1000


def fit_speed(song: np.ndarray, video: np.ndarray, *, song_origin_ms: float = 0.0,
              video_audio_origin_ms: float = 0.0) -> dict:
    """``ratio`` / ``offset_ms`` of the video against the song, from two dB envelopes.

    ``confident`` is false when too few windows agree: then the numbers are only a
    starting point for the user (the reason says what was missing).
    """
    win, hop = int(WINDOW_MS / HOP_MS), int(WINDOW_HOP_MS / HOP_MS)
    search = int(SEARCH_MS / HOP_MS)
    votes: list[tuple[float, float, float]] = []
    for start in range(0, max(1, len(song) - win), hop):
        lo = max(0, start - search)
        corrs = _pearson_valid(song[start:start + win], video[lo:min(len(video), start + win + search)])
        if corrs.size == 0:
            continue
        k = int(np.argmax(corrs))
        # The lag represents the middle of the window. Fit on the output timelines:
        # video = ratio * song + (PCM intercept + audio origin - ratio * song origin).
        song_ms = (start + win / 2) * HOP_MS + song_origin_ms
        lag = (lo + k - start) * HOP_MS + video_audio_origin_ms - song_origin_ms
        votes.append((song_ms, lag, float(corrs[k])))
    good = [v for v in votes if v[2] >= MIN_CORR]
    if len(good) < MIN_INLIERS:
        raise ValueError(f"能对上的片段太少（{len(good)} 个），无法判断速度")
    x = np.array([v[0] for v in good], dtype=float)
    y = np.array([v[1] for v in good], dtype=float)
    slope, intercept, keep = _robust_line(x, y)
    ratio = 1.0 + slope
    if not 1.0 / MAX_STRETCH <= ratio <= MAX_STRETCH:
        raise ValueError(f"两边的速度相差 {abs(100 / ratio - 100):.0f}%，不像同一首歌")
    resid = y[keep] - (slope * x[keep] + intercept)
    inliers = int(keep.sum())
    fixed = float(np.median(y[keep]))
    spread = float(np.mean(np.abs(y[keep] - fixed) <= 100))
    reason = ""
    if inliers < MIN_INLIERS:
        reason = f"可信片段只有 {inliers} 个"
    elif float(resid.std()) > 400:
        reason = f"对上的时差起伏 {resid.std():.0f} ms，可能是不同版本或剪过的视频"
    return {
        "ratio": round(ratio, 5), "offset_ms": int(round(intercept)),
        "residual_ms": int(round(float(resid.std()))), "max_residual_ms": int(round(float(np.abs(resid).max()))),
        "windows": len(votes), "inliers": inliers, "confident": not reason, "reason": reason,
        # how well one fixed offset would do, for the message the UI shows
        "fixed_offset_ms": int(round(fixed)), "fixed_within_100ms": round(spread, 3),
        "votes": [[int(v[0]), int(v[1]), round(v[2], 3)] for v in good],
    }


def analyse(song_audio: np.ndarray, song_sr: int, video_path, *, song_origin_ms: float = 0.0, cancel=None) -> dict:
    """Compare a video's audio track with the song (both decoded here at ``ANALYSIS_SR``)."""
    from .video import probe_media

    info = probe_media(video_path)
    if not info["has_audio"]:
        raise ValueError("背景视频没有音轨，无法自动检测；请手动输入偏移量和拉伸")
    video, _ = load_audio(video_path, mono=True, target_sr=ANALYSIS_SR, cancel=cancel)
    song = to_mono(song_audio)
    if song_sr != ANALYSIS_SR:
        from .resample import resample

        song = resample(song.astype(np.float32), song_sr, ANALYSIS_SR)
    fit = fit_speed(band_envelope(song, ANALYSIS_SR), band_envelope(video[0], ANALYSIS_SR),
                    song_origin_ms=song_origin_ms, video_audio_origin_ms=audio_origin_ms(info))
    fit["stretch"] = round(1.0 / fit["ratio"], 5)  # the factor that makes the video follow the song
    return fit


def suggest(song_path, video_path, *, cancel=None) -> dict:
    """The same for two files: the song's audio and the background video."""
    song, sr = load_audio(song_path, mono=True, target_sr=ANALYSIS_SR, cancel=cancel)
    return analyse(song[0], sr, video_path, cancel=cancel)
