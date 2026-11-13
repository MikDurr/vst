"""Find a song's sections from audio alone, and sort them into 'big' and 'quieter'.

References come with no section markers, so to compare "your hook" with "their
hook" both have to be cut up the same way. This cuts where the sound changes
(novelty on a self-similarity matrix) and calls a section *lift* when it is
close to the song's biggest moments, and *base* otherwise. Those are the only
two labels: telling a verse from a pre-chorus from audio isn't reliable, and
"their biggest sections" is what the comparison needs anyway.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy.ndimage import median_filter

LIFT, BASE, SILENT = "lift", "base", "silent"
EPS = 1e-12
BAND_EDGES = (20, 80, 160, 320, 640, 1280, 2560, 5120, 10240, 20000)
HF_INDEX = 7  # bands from 5.1 kHz up count as 'brightness'
KERNEL_S = 8
MIN_SEGMENT_S = 6
SILENCE_BELOW_DB = 35.0  # this far under the song's loud moments is 'nothing playing'


@dataclass(frozen=True)
class Segment:
    start: float
    end: float
    tier: str
    score: float

    @property
    def duration(self) -> float:
        return self.end - self.start


def second_band_power(mono: np.ndarray, sr: int, edges=BAND_EDGES, n_fft: int = 2048, hop: int = 1024) -> np.ndarray:
    """Power per whole second per band, shape (seconds, bands)."""
    import librosa

    n_sec = len(mono) // sr
    if n_sec == 0:
        return np.zeros((0, len(edges) - 1))
    power = np.abs(librosa.stft(mono.astype(np.float32), n_fft=n_fft, hop_length=hop, window="hann")) ** 2
    freqs = librosa.fft_frequencies(sr=sr, n_fft=n_fft)
    seconds = np.floor(np.arange(power.shape[1]) * hop / sr).astype(int)
    keep = seconds < n_sec
    out = np.zeros((n_sec, len(edges) - 1))
    for b in range(len(edges) - 1):
        mask = (freqs >= edges[b]) & (freqs < edges[b + 1])
        if mask.any():
            out[:, b] = np.bincount(seconds[keep], weights=power[mask, :].sum(axis=0)[keep], minlength=n_sec)
    return out


def _novelty(features: np.ndarray, half: int = KERNEL_S) -> np.ndarray:
    """Foote novelty: how much the seconds before each moment differ from those after."""
    n = len(features)
    z = (features - features.mean(axis=0)) / (features.std(axis=0) + 1e-6)
    norm = np.linalg.norm(z, axis=1, keepdims=True) + 1e-6
    ssm = (z / norm) @ (z / norm).T
    out = np.zeros(n)
    for i in range(1, n - 1):
        h = min(half, i, n - i)
        out[i] = ssm[i - h:i, i - h:i].mean() + ssm[i:i + h, i:i + h].mean() - 2 * ssm[i - h:i, i:i + h].mean()
    return out


def _boundaries(novelty: np.ndarray, min_gap: int) -> list[int]:
    if len(novelty) < 2 * min_gap:
        return []
    threshold = novelty.mean() + 0.5 * novelty.std()
    peaks = [i for i in range(1, len(novelty) - 1)
             if novelty[i] >= novelty[i - 1] and novelty[i] > novelty[i + 1] and novelty[i] >= threshold]
    chosen: list[int] = []
    for i in sorted(peaks, key=lambda p: -novelty[p]):  # strongest changes win when two are close
        if i >= min_gap and len(novelty) - i >= min_gap and all(abs(i - c) >= min_gap for c in chosen):
            chosen.append(i)
    return sorted(chosen)


def snap_to_bars(boundaries: list[int], bpm: float | None, n_sec: int) -> list[float]:
    if not bpm or bpm <= 0:
        return [float(b) for b in boundaries]
    bar = 240.0 / bpm
    return sorted({round(b / bar) * bar for b in boundaries if 0 < round(b / bar) * bar < n_sec})


def _audible_spans(level: np.ndarray, loud_ref: float) -> tuple[list[tuple[int, int]], np.ndarray]:
    """Runs of seconds with something playing. Silence and long fades are cut out first,
    otherwise one huge change hides every smaller boundary in the song."""
    quiet = level < loud_ref - SILENCE_BELOW_DB
    spans, i, n = [], 0, len(level)
    while i < n:
        j = i
        while j < n and quiet[j] == quiet[i]:
            j += 1
        if not quiet[i]:
            spans.append((i, j))
        i = j
    return spans, quiet


def segment_song(mono: np.ndarray, sr: int, bpm: float | None = None, lift_margin_db: float = 2.0,
                 extra_score: np.ndarray | None = None) -> list[Segment]:
    """Sections covering the whole song, each tagged lift, base or silent. `extra_score`
    (dB-like, per second) is arrangement evidence: on a brick-walled master a chorus can be
    under 1 dB above its verse, so how much is playing has to count as well as level."""
    bands = second_band_power(mono, sr)
    n = len(bands)
    if n == 0:
        return []
    total = bands.sum(axis=1)
    level = 10 * np.log10(total + EPS)
    bright = 10 * np.log10(bands[:, HF_INDEX:].sum(axis=1) + EPS)
    log_bands = median_filter(10 * np.log10(bands + EPS), size=(3, 1))
    loud_ref = np.percentile(level, 95)
    spans, _quiet = _audible_spans(level, loud_ref)

    raw: list[int] = []
    for a, b in spans:
        if a > 0:
            raw.append(a)
        if b < n:
            raw.append(b)
        raw += [a + c for c in _boundaries(_novelty(log_bands[a:b]), MIN_SEGMENT_S)]
    cuts = snap_to_bars(sorted(set(raw)), bpm, n)
    edges = [0.0] + cuts + [float(n)]

    scored: list[tuple[float, float, float, bool]] = []
    for a, b in zip(edges, edges[1:]):
        if b <= a:
            continue
        i, j = int(a), max(int(a) + 1, int(np.ceil(b)))
        seg_level = 10 * np.log10(total[i:j].mean() + EPS)
        seg_bright = 10 * np.log10(bands[i:j, HF_INDEX:].sum(axis=1).mean() + EPS)
        # brightness counts for a little: big sections usually open up as well as get louder
        score = seg_level + 0.25 * (seg_bright - bright.mean())
        if extra_score is not None:
            score += float(extra_score[i:j].mean())
        scored.append((a, b, score, seg_level < loud_ref - SILENCE_BELOW_DB))

    audible = [x for x in scored if not x[3]]
    if not audible:
        return [Segment(a, b, SILENT, score) for a, b, score, _q in scored]
    # The bar comes from the song's top 8% of time, so a song with a single chorus still has
    # one, while one short loud moment can't demote every other chorus.
    audible_s = sum(x[1] - x[0] for x in audible)
    held, top = 0.0, audible[0][2]
    for x in sorted(audible, key=lambda x: -x[2]):
        held += x[1] - x[0]
        top = x[2]
        if held >= 0.08 * audible_s:
            break
    return [Segment(a, b, SILENT if quiet else LIFT if score >= top - lift_margin_db else BASE, float(score))
            for a, b, score, quiet in scored]


def tier_mask(segments: list[Segment], tier: str, n_sec: int) -> np.ndarray:
    mask = np.zeros(n_sec, dtype=bool)
    for s in segments:
        if s.tier == tier:
            mask[int(s.start):int(np.ceil(s.end))] = True
    return mask[:n_sec]


def fold_near(bpm: float, target: float) -> float:
    """The half- or double-time reading of `bpm` closest to `target`. Comparing songs by hits
    per beat only means something at a similar pulse: 8ths at 128 and 8ths at 174 are the same
    pattern, while one fold point for every song would make them read differently."""
    while bpm < target / np.sqrt(2):
        bpm *= 2
    while bpm >= target * np.sqrt(2):
        bpm /= 2
    return float(bpm)


def estimate_tempo(mono: np.ndarray, sr: int) -> float | None:
    import librosa

    tempo, _beats = librosa.beat.beat_track(y=mono.astype(np.float32), sr=sr, hop_length=512)
    value = float(np.atleast_1d(tempo)[0])
    return value if value > 0 else None
