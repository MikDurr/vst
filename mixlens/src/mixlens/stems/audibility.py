"""How much of the vocal gets through the music, from 0 to 1, and which part covers it.

This is the Speech Intelligibility Index (ANSI S3.5): in each 1/3-octave band, how far the voice stands above what
covers it, weighted by how much that band matters for making out words. A loud sub barely counts, synths in
1-4 kHz count a lot. Scored on short frames and averaged, so a snare hides a syllable, not the whole line."""
from __future__ import annotations

import numpy as np

from mixlens.stems.zones import range_matrix

CENTRES = np.array([160, 200, 250, 315, 400, 500, 630, 800, 1000, 1250, 1600, 2000, 2500, 3150, 4000, 5000, 6300, 8000.0])
MATTERS = np.array([83, 95, 150, 289, 440, 578, 653, 711, 818, 844, 882, 898, 868, 844, 771, 527, 364, 185], dtype=float)
MATTERS /= MATTERS.sum()
EDGES = [(c * 2 ** (-1 / 6), c * 2 ** (1 / 6)) for c in CENTRES]
N_FFT, HOP = 4096, 2048
GAINS = np.arange(-15.0, 15.5, 0.5)       # dB the vocal is tried at


def band_power(x: np.ndarray, sr: int) -> np.ndarray:
    """(bands, frames) power, left and right averaged, so a wide vocal isn't lost by summing to mono."""
    m = range_matrix(np.fft.rfftfreq(N_FFT, 1.0 / sr), EDGES)
    win, starts, out = np.hanning(N_FFT).astype(np.float32), np.arange(0, max(x.shape[-1] - N_FFT, 0) + 1, HOP), []
    x = x if x.shape[-1] >= N_FFT else np.pad(x, ((0, 0), (0, N_FFT - x.shape[-1])))
    for part in np.array_split(starts, len(starts) // 512 + 1):
        frames = x[:, part[:, None] + np.arange(N_FFT)] * win
        out.append(m @ (np.abs(np.fft.rfft(frames, axis=-1)) ** 2).mean(axis=0).T)
    return np.concatenate(out, axis=1)


def _covering(music: np.ndarray) -> np.ndarray:
    """What the music hides in each band: its own power there, plus some reach from below and a little from above."""
    out = music.astype(np.float64)
    for b in range(1, len(out)):
        out[b] = np.maximum(out[b], out[b - 1] * 10 ** -1.2)
    for b in range(len(out) - 2, -1, -1):
        out[b] = np.maximum(out[b], out[b + 1] * 10 ** -2.5)
    return out


def _above(voice: np.ndarray, music: np.ndarray) -> np.ndarray:
    return 10 * np.log10((voice + 1e-12) / (_covering(music) + 1e-12))


def heard_at(voice: np.ndarray, music: np.ndarray) -> np.ndarray:
    """The score with the vocal turned by each of GAINS: 15 dB under the music in a band is gone, 15 over is clear."""
    over = _above(voice, music)
    return np.array([float((MATTERS @ np.clip((over + g + 15.0) / 30.0, 0.0, 1.0)).mean()) for g in GAINS])


def at(curve: np.ndarray, gain: float) -> float:
    return float(np.interp(gain, GAINS, curve))


def gain_for(curve: np.ndarray, score: float) -> float:
    """How far to turn the vocal, in dB, for it to score this."""
    return float(np.interp(score, curve + np.arange(len(curve)) * 1e-9, GAINS))


def cover(voice: np.ndarray, groups: dict[str, np.ndarray], skip: str = "") -> tuple[str, float, float] | None:
    """(part, low, high): the part that would give back most of the vocal if you muted it, and the range that comes
    back. Never blames `skip`, and ranges the vocal has nothing in don't count."""
    total, own = sum(groups.values()), voice.mean(axis=1)
    through = lambda music: MATTERS * (own > 1e-4 * own.max()) * np.clip((_above(voice, music) + 15.0) / 30.0, 0.0, 1.0).mean(axis=1)
    now = through(total)
    by = {k: through(np.maximum(total - p, 0.0)) - now for k, p in groups.items() if k != skip}
    if not by or max(b.sum() for b in by.values()) <= 0:
        return None
    top = max(by, key=lambda k: by[k].sum())
    lo = hi = int(np.argmax(by[top]))
    while lo > 0 and by[top][lo - 1] >= 0.6 * by[top].max():
        lo -= 1
    while hi < len(CENTRES) - 1 and by[top][hi + 1] >= 0.6 * by[top].max():
        hi += 1
    return top, EDGES[lo][0], EDGES[hi][1]


def room(voice: np.ndarray, groups: dict[str, np.ndarray], gain: float, who: tuple[str, float, float], score: float, most: float) -> float:
    """How many dB to take off that part in that range for the vocal to reach `score`, up to `most`."""
    name, lo, hi = who
    inside = (CENTRES > lo) & (CENTRES < hi)
    for cut in np.arange(1.0, most + 0.5, 0.5):
        less = groups[name] * np.where(inside, 10 ** (-cut / 10), 1.0)[:, None]
        if at(heard_at(voice, sum(p for k, p in groups.items() if k != name) + less), gain) >= score:
            return float(cut)
    return float(most)
