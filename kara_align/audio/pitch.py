"""Lightweight monophonic fundamental-frequency tracking for pitch visualization."""

from __future__ import annotations

from dataclasses import dataclass
from math import ceil, log2

import numpy as np


@dataclass(frozen=True)
class PitchTrack:
    times_ms: np.ndarray
    frequencies_hz: np.ndarray
    hop_ms: float


def estimate_pitch_track(samples: np.ndarray, sample_rate: int, *, hop_ms: float = 20.0,
                         min_hz: float = 65.0, max_hz: float = 1800.0,
                         cancel=None, progress=None) -> PitchTrack:
    """Estimate a monophonic F0 contour with YIN's difference function.

    Unvoiced or low-confidence frames have a frequency of zero. This is a
    visualization aid, not a polyphonic transcription or alignment method.
    """
    if sample_rate <= 0 or hop_ms <= 0 or min_hz <= 0 or max_hz <= min_hz:
        raise ValueError("采样率、帧步长和音高范围无效")
    x = np.asarray(samples, dtype=np.float64)
    if x.ndim == 2:
        x = x.mean(axis=0)
    if x.ndim != 1:
        raise ValueError("音高分析需要单声道或 [声道, 样本] 音频")
    if not len(x):
        empty = np.zeros(0, dtype=np.float32)
        return PitchTrack(empty, empty.copy(), hop_ms)

    hop = max(1, int(round(sample_rate * hop_ms / 1000.0)))
    frame_size = max(512, 1 << ceil(log2(sample_rate * 0.04)))
    min_tau = max(2, int(sample_rate / max_hz))
    max_tau = min(frame_size - 2, int(sample_rate / min_hz))
    if min_tau >= max_tau:
        raise ValueError("采样率不足以覆盖指定的音高范围")

    n_frames = int(ceil(len(x) / hop))
    pad = frame_size // 2
    padded = np.pad(x, (pad, pad + hop))
    window = np.hanning(frame_size)
    taus = np.arange(1, max_tau + 1)
    frequencies = np.zeros(n_frames, dtype=np.float32)

    from ..interfaces import Cancelled

    for i in range(n_frames):
        if i % 128 == 0:
            if cancel is not None and cancel.cancelled:
                raise Cancelled()
            if progress is not None:
                progress(i / n_frames)

        frame = padded[i * hop:i * hop + frame_size]
        rms = float(np.sqrt(np.mean(frame * frame)))
        if rms < 3e-4:
            continue

        windowed = frame * window
        n_fft = frame_size * 2
        spectrum = np.fft.rfft(windowed, n=n_fft)
        autocorrelation = np.fft.irfft(spectrum * np.conj(spectrum), n=n_fft)[:frame_size]
        squares = np.concatenate(([0.0], np.cumsum(windowed * windowed)))
        difference = (squares[frame_size - taus] + squares[frame_size] - squares[taus]
                      - 2.0 * autocorrelation[taus])
        difference = np.maximum(difference, 0.0)
        cumulative = np.cumsum(difference)
        cmnd = np.ones(max_tau + 1, dtype=np.float64)
        cmnd[1:] = difference * taus / np.maximum(cumulative, 1e-12)

        lag = None
        for candidate in range(min_tau, max_tau):
            if (cmnd[candidate] < 0.15 and cmnd[candidate] <= cmnd[candidate - 1]
                    and cmnd[candidate] <= cmnd[candidate + 1]):
                lag = candidate
                break
        if lag is None:
            lag = min_tau + int(np.argmin(cmnd[min_tau:max_tau + 1]))
        if cmnd[lag] > 0.30:
            continue

        denominator = cmnd[lag - 1] - 2.0 * cmnd[lag] + cmnd[lag + 1]
        adjustment = (0.5 * (cmnd[lag - 1] - cmnd[lag + 1]) / denominator
                      if abs(denominator) > 1e-12 else 0.0)
        period = lag + float(np.clip(adjustment, -0.5, 0.5))
        frequency = sample_rate / period
        if min_hz <= frequency <= max_hz:
            frequencies[i] = frequency

    if progress is not None:
        progress(1.0)
    times_ms = (np.arange(n_frames, dtype=np.float32) * (hop * 1000.0 / sample_rate))
    return PitchTrack(times_ms, frequencies, hop * 1000.0 / sample_rate)
