"""The parts of a vocal's sound the stage-by-stage measurements miss: how vocoded it is, readable from any
finished vocal, plus how wet yours is and how its reverb behaves around the words, from your own files.
(Wetness isn't read from separated vocals: pulling a vocal out of a mix strips most of its reverb.)

- vc_wet      dB: how loud the vocal still is just after each note or word lets go. Dry falls away, wet hangs on.
              Unlike `vox_tail_level` it doesn't need sudden silences, which a wet vocal never has.
- vc_steady   0-1: how much of it holds its exact pitch, the way a vocoder's synth does and a voice doesn't. -- rough
- ret_duck    dB: the return just after phrases, against during them. Around 0 or below: nothing ducks it.
- ret_predelay  ms from the voice to the reverb it sets off.
- ret_low     dB: how bass-heavy the return is next to the voice. Well below 0 means it's been high-passed.
"""
from __future__ import annotations

import numpy as np
from scipy.signal import butter, resample_poly, sosfilt

from mixlens.types import FeatureRow

EPS = 1e-12
SR = 22050
HOP_S = 0.01


def _prep(x: np.ndarray, sr: int) -> np.ndarray:
    """Mono at 22.05 kHz."""
    x = np.nan_to_num(np.asarray(x, dtype=np.float32))
    x = x.mean(axis=0) if x.ndim == 2 else x
    g = np.gcd(int(sr), SR)
    return resample_poly(x, SR // g, int(sr) // g).astype(np.float32) if sr != SR else x


def _band(x: np.ndarray, lo: float, hi: float) -> np.ndarray:
    return sosfilt(butter(4, [lo, hi], "band", fs=SR, output="sos"), x)


def _level(x: np.ndarray, hop_s: float = HOP_S) -> np.ndarray:
    """Level in dB per hop."""
    hop = int(hop_s * SR)
    n = len(x) // hop
    return 10 * np.log10(np.mean(x[: n * hop].reshape(n, hop) ** 2, axis=1) + EPS)


def wetness(x: np.ndarray) -> float | None:
    """Median level 120-250 ms after the voice starts to let go, against just before, over every fall that
    isn't cut short by the next sound."""
    db = np.convolve(_level(_band(x, 300, 5000)), np.ones(3) / 3, "same")
    loud = np.percentile(db, 95)
    out = []
    i, n = 20, len(db) - 30
    while i < n:
        before = db[i - 8:i].max()
        if before > loud - 14 and db[i - 1] > before - 3 and db[i] <= before - 3:
            after = db[i:i + 26]
            if np.max(np.maximum.accumulate(after[::-1])[::-1] - after) < 3:      # keeps falling: no new sound comes in
                out.append(float(after[12:].mean() - before))
                i += 12
        i += 1
    return float(np.median(out)) if len(out) >= 8 else None


def steadiness(x: np.ndarray, apart: int = 4) -> float | None:
    """Share of the vocal's tones that hold their exact pitch for a moment (within 4 cents over about 90 ms).
    A synth carrier never drifts, a voice always does, even when it's tuned."""
    n_fft, hop = 4096, 512
    n = 1 + (len(x) - n_fft - hop) // hop
    if n < 60:
        return None
    lo, hi = int(120 / SR * n_fft), int(3000 / SR * n_fft)
    frames = np.lib.stride_tricks.sliding_window_view(x, n_fft)[::hop][:n] * np.hanning(n_fft).astype(np.float32)
    s = np.fft.rfft(frames, axis=1)[:, lo - 1:hi + 1].astype(np.complex64)
    mag, k = np.abs(s), np.arange(lo, hi)
    expect = 2 * np.pi * hop * k / n_fft
    turn = np.angle(s[1:, 1:-1] * np.conj(s[:-1, 1:-1])) - expect
    freq = (k + (turn - 2 * np.pi * np.round(turn / (2 * np.pi))) * n_fft / (2 * np.pi * hop)) * SR / n_fft
    m = mag[:-1]
    peak = (m[:, 1:-1] > m[:, :-2]) & (m[:, 1:-1] >= m[:, 2:]) & (m[:, 1:-1] > 0.06 * m.max(axis=1, keepdims=True))
    level = (m ** 2).sum(axis=1)
    peak &= (level > np.percentile(level, 95) * 0.01)[:, None]
    now, later, there = freq[:-apart], freq[apart:], peak[:-apart]
    # the same tone a moment later: the nearest peak, at most one bin away
    r, c = np.nonzero(there)
    moved = np.full(len(r), 100.0)
    for d in (-1, 0, 1):
        cc = np.clip(c + d, 0, peak.shape[1] - 1)
        cents = np.abs(1200 * np.log2(np.maximum(later[r, cc], 1) / np.maximum(now[r, c], 1)))
        moved = np.where(peak[apart:][r, cc], np.minimum(moved, cents), moved)
    w = m[:-apart, 1:-1][there]
    return float((w * (moved < 4)).sum() / (w.sum() + EPS)) if len(w) > 200 else None


def sound_rows(vocal: np.ndarray, sr: int) -> list[FeatureRow]:
    """How vocoded any finished vocal is, yours or a reference's."""
    x = _prep(vocal, sr)
    steady = steadiness(x) if np.sqrt(np.mean(x ** 2)) >= 1e-5 else None
    return [] if steady is None else [FeatureRow("vc_steady", steady)]


def return_rows(dry: np.ndarray, wet: np.ndarray, sr: int) -> list[FeatureRow]:
    """How wet your vocal is, and how its reverb and delay return treats the words, from your dry and wet files."""
    d, w = _prep(dry, sr), _prep(wet, sr)
    n = min(len(d), len(w))
    d, w = d[:n], w[:n]
    rms = lambda x: 10 * np.log10(np.mean(x ** 2) + EPS)
    if rms(d) < -70:
        return []
    wetness_db = wetness(d + w)
    rows = [] if wetness_db is None else [FeatureRow("vc_wet", wetness_db)]
    if rms(w) < rms(d) - 30:       # reverb is on the vocal track itself, or there isn't any
        return rows
    # ducking: only the 100-400 ms after a phrase stops, not the long silences, against while it's sung
    ld, lw = _level(d), _level(w)
    on = ld > np.percentile(ld, 95) - 18
    ends = [i for i in range(30, len(on) - 40) if on[i - 1] and not on[i:i + 40].any() and on[i - 30:i].mean() > 0.6]
    if len(ends) >= 6:
        rows.append(FeatureRow("ret_duck", float(np.median([lw[e + 10:e + 40].mean() - lw[e - 30:e].mean() for e in ends]))))
    # pre-delay: how far the return's attacks trail the voice's
    hop = 0.002
    rise = lambda x: np.maximum(np.diff(np.convolve(_level(_band(x, 1000, 8000), hop), np.ones(5) / 5, "same").clip(-70)), 0)
    a, b = rise(d), rise(w)
    a, b = a - a.mean(), b - b.mean()
    lags = np.arange(0, int(0.25 / hop))
    c = np.array([np.dot(a[: len(a) - k], b[k:]) for k in lags]) / (np.sqrt(np.dot(a, a) * np.dot(b, b)) + EPS)
    if c.max() > 0.1:
        rows.append(FeatureRow("ret_predelay", float(lags[np.argmax(c >= 0.8 * c.max())] * hop * 1000)))
    tilt = lambda x: rms(_band(x, 80, 300)) - rms(_band(x, 1000, 4000))
    rows.append(FeatureRow("ret_low", float(tilt(w) - tilt(d))))
    return rows
