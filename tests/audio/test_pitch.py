import numpy as np

from kara_align.audio.pitch import estimate_pitch_track


def _tone(frequency: float, sample_rate: int, duration_s: float = 0.6) -> np.ndarray:
    t = np.arange(round(sample_rate * duration_s), dtype=np.float64) / sample_rate
    return (0.25 * np.sin(2 * np.pi * frequency * t)).astype(np.float32)


def test_tracks_distinguish_e6_and_g6():
    sample_rate = 22050
    notes = (_tone(1318.510, sample_rate), _tone(1567.982, sample_rate))
    track = estimate_pitch_track(np.concatenate(notes), sample_rate)

    estimates = []
    for start_ms in (0, 600):
        middle = (track.times_ms >= start_ms + 150) & (track.times_ms < start_ms + 450)
        voiced = track.frequencies_hz[middle]
        assert len(voiced) > 0 and np.all(voiced > 0)
        estimates.append(float(np.median(voiced)))

    assert abs(estimates[0] - 1318.510) < 20
    assert abs(estimates[1] - 1567.982) < 20
    assert estimates[1] > estimates[0] * 1.18


def test_silence_has_no_pitch():
    track = estimate_pitch_track(np.zeros(22050, dtype=np.float32), 22050)
    assert len(track.frequencies_hz) > 0
    assert not np.any(track.frequencies_hz)
