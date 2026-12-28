"""Origin-preserving resampling.

``scipy.signal.resample_poly`` applies a linear-phase FIR and compensates its
group delay, so output sample ``k`` corresponds to input time ``k/sr_to`` –
sample 0 stays at time 0 (no shift of the timeline).  Output length is
``round(n * sr_to / sr_from)`` (half-up) regardless of scipy's ceil rule.
"""

from __future__ import annotations

from fractions import Fraction

import numpy as np
from scipy.signal import resample_poly


def to_mono(x: np.ndarray) -> np.ndarray:
    """Average channels of ``[channels, n]`` (or pass 1-D through) -> 1-D float32."""
    x = np.asarray(x, dtype=np.float32)
    if x.ndim == 1:
        return x
    if x.shape[0] == 1:
        return x[0]
    return x.mean(axis=0).astype(np.float32)


def to_stereo(x: np.ndarray) -> np.ndarray:
    """Convert channel-first audio to stereo for models that require two channels.

    The 12-channel decoder output uses the speaker order exposed by FFprobe for
    the AV3A WAVs. Other unknown multichannel layouts are averaged to mono first
    so no channel is discarded.
    """
    x = np.asarray(x, dtype=np.float32)
    if x.ndim == 1:
        x = x[None, :]
    if x.ndim != 2 or x.shape[0] < 1:
        raise ValueError("音频必须是 [channels, samples] 格式")
    if x.shape[0] == 1:
        return np.repeat(x, 2, axis=0)
    if x.shape[0] == 2:
        return x.copy()
    if x.shape[0] == 12:
        center = 2 ** -0.5
        weights = np.array([
            [1, 0, center, 0.5, center, 0, center, 0, 0.5, center, 0, 0.5],
            [0, 1, center, 0.5, 0, center, 0, center, 0.5, 0, center, 0.5],
        ], dtype=np.float32)
        weights /= np.sqrt(np.sum(weights * weights, axis=1, keepdims=True))
        stereo = weights @ x
        # Correlated channels can sum far above full scale even though each
        # source channel is safe. Keep the speaker balance while protecting
        # the original-audio export (and the separator input) from clipping.
        peak = float(np.max(np.abs(stereo))) if stereo.size else 0.0
        source_peak = float(np.max(np.abs(x))) if x.size else 0.0
        ceiling = min(0.98, source_peak)
        if peak > ceiling:
            stereo *= ceiling / peak
        return stereo.astype(np.float32)
    mono = x.mean(axis=0, dtype=np.float32)
    return np.repeat(mono[None, :], 2, axis=0)


def resampled_length(n: int, sr_from: int, sr_to: int) -> int:
    return int((Fraction(n) * sr_to / sr_from) + Fraction(1, 2))


def resample(x: np.ndarray, sr_from: int, sr_to: int) -> np.ndarray:
    """Resample along the last axis with exact rational factors."""
    x = np.asarray(x, dtype=np.float32)
    if sr_from == sr_to:
        return x.copy()
    if sr_from <= 0 or sr_to <= 0:
        raise ValueError("采样率必须为正数")
    frac = Fraction(sr_to, sr_from)
    up, down = frac.numerator, frac.denominator
    n = x.shape[-1]
    target = resampled_length(n, sr_from, sr_to)
    if n == 0:
        return np.zeros(x.shape[:-1] + (0,), dtype=np.float32)
    y = resample_poly(x, up, down, axis=-1).astype(np.float32)
    if y.shape[-1] > target:
        y = y[..., :target]
    elif y.shape[-1] < target:
        pad = [(0, 0)] * (y.ndim - 1) + [(0, target - y.shape[-1])]
        y = np.pad(y, pad)
    return y
