"""Check bounces by level when they can't cancel out against `dry`.

Chorus, detune, humanizers and free-running oscillators play differently on every bounce, so those parts never
match `dry` sample for sample, though they're just as loud in every range. Take away the groups that do match
exactly, then compare what `dry` has left with the rest, bar by bar. Whatever is far louder in `dry` than in
the files is a part nobody bounced, and this says where it plays."""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy.ndimage import uniform_filter

from mixlens.config import Config
from mixlens.dsp.bands import third_octave_edges
from mixlens.stems.zones import EPS, range_matrix

NOTES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
N_FFT = 8192


@dataclass
class LevelCheck:
    varying: list[str]                    # groups that don't match `dry` sample for sample
    off_db: float                         # how far the levels are out, against `dry`
    missing: str = ""                     # what `dry` has that no file does, and where


def _varying(groups: dict[str, np.ndarray], dry: np.ndarray) -> list[str]:
    """Groups whose best-fitting volume in `dry` isn't the one they were bounced at."""
    names = list(groups)
    dot = lambda a, b: float(np.einsum("ij,ij->", a, b, dtype=np.float64))
    g = np.array([[dot(groups[a], groups[b]) for b in names] for a in names])
    fit = np.linalg.lstsq(g + np.eye(len(names)) * 1e-9 * np.trace(g), np.array([dot(groups[a], dry) for a in names]), rcond=None)[0]
    return [n for n, x in zip(names, fit) if abs(x - 1.0) > 0.08]


def _power(x: np.ndarray, sr: int, block: int, edges) -> np.ndarray:
    """(blocks, bands) mean power, left and right added."""
    m = range_matrix(np.fft.rfftfreq(N_FFT, 1.0 / sr), [(lo, hi) for lo, _c, hi in edges])
    win, out = np.hanning(N_FFT).astype(np.float32), 0.0
    n = x.shape[1] // N_FFT
    owner = np.minimum((np.arange(n) * N_FFT + N_FFT // 2) // block, (n * N_FFT - 1) // block)
    for ch in x:
        p = np.abs(np.fft.rfft(ch[: n * N_FFT].reshape(n, N_FFT) * win, axis=1)) ** 2 @ m.T
        out = out + np.stack([p[owner == b].mean(axis=0) if (owner == b).any() else np.zeros(len(edges)) for b in range(owner[-1] + 1)])
    return out


def _name(left: np.ndarray, sr: int, block: int, blocks: np.ndarray, lo: float, hi: float) -> str:
    """The range the part sits in, with its notes when it's low enough for one to stand out."""
    if hi > 500:
        return f"around {lo:.0f}-{hi:.0f} Hz"
    size, peaks = 1 << 17, []
    f = np.fft.rfftfreq(size, 1.0 / sr)
    inside = np.flatnonzero((f >= lo) & (f <= hi))
    for b in blocks:
        x = left[:, b * block: (b + 1) * block].mean(axis=0)
        peaks.append(f[inside[np.argmax(np.abs(np.fft.rfft(x * np.hanning(len(x)), size))[inside])]])
    a, z = np.percentile(peaks, [10, 90])
    na, nz = (NOTES[round(12 * np.log2(h / 440) + 69) % 12] for h in (a, z))
    return f"a low part around {a:.0f} Hz ({na})" if na == nz else f"a low part around {a:.0f}-{z:.0f} Hz ({na} to {nz})"


def _spans(blocks: np.ndarray, bar_s: float | None, first_bar: int) -> str:
    """The blocks as bar ranges, or as times without a tempo. One quiet block doesn't split a range."""
    runs = np.split(blocks, np.flatnonzero(np.diff(blocks) > 2) + 1)
    if bar_s:
        text = [f"{r[0] + first_bar}-{r[-1] + first_bar}" if r[0] != r[-1] else str(r[0] + first_bar) for r in runs]
    else:
        clock = lambda t: f"{int(t) // 60}:{int(t) % 60:02d}"
        text = [f"{clock(r[0] * 2)}-{clock((r[-1] + 1) * 2)}" for r in runs]
    text = text[:4] + (["more"] if len(text) > 4 else [])
    return ("bars " if bar_s else "") + (", ".join(text[:-1]) + " and " + text[-1] if len(text) > 1 else text[0])


def louder_than_mix(groups: dict[str, np.ndarray], dry: np.ndarray, sr: int, cfg: Config) -> dict[str, float]:
    """{name: dB} for files far louder than everything together, in some range for most of the time they play.
    Parts can cancel a little, but never that much for that long."""
    edges, block = third_octave_edges(cfg.get("ltas.low_hz", 31.5), cfg.get("ltas.high_hz", 16000.0)), 2 * sr
    mix = uniform_filter(_power(dry, sr, block, edges), 3, mode="nearest")
    out = {}
    for name, x in groups.items():
        p = uniform_filter(_power(x, sr, block, edges), 3, mode="nearest")
        plays = p.sum(axis=1) > 1e-3 * p.sum(axis=1).max()
        main = p.sum(axis=0) >= cfg.get("stuck.too_loud_min_share", 0.05) * p.sum()      # ranges it really has something in
        if plays.sum() >= 2 and main.any():
            by = float(np.median(10 * np.log10((p[plays][:, main] + EPS) / (mix[plays][:, main] + EPS)), axis=0).max())
            if by > cfg.get("stuck.too_loud_db", 10.0):
                out[name] = by
    return out


def compare(groups: dict[str, np.ndarray], dry: np.ndarray, sr: int, cfg: Config, bar_s: float | None = None, first_bar: int = 1) -> LevelCheck:
    """Compare by level, in blocks of one bar (2 s when the tempo isn't known)."""
    vary = _varying(groups, dry)
    left = dry - sum(v for k, v in groups.items() if k not in vary)
    rest = sum((groups[k] for k in vary), np.zeros_like(dry))
    edges = third_octave_edges(cfg.get("ltas.low_hz", 31.5), cfg.get("ltas.high_hz", 16000.0))
    block = int((bar_s or 2.0) * sr)
    pl, ps, pd = (_power(x, sr, block, edges) for x in (left, rest, dry))
    # detuned notes beat, and sit near a band's edge, so each spot is judged with its neighbours
    near = lambda p: uniform_filter(p, 3, mode="nearest")
    calm = lambda p: uniform_filter(p, (8, 3), mode="nearest")   # over 8 bars, as the level itself wobbles from bar to bar
    off = float(10 * np.log10((np.abs(calm(pl) - calm(ps)).sum() + EPS) / (pd.sum() + EPS)))
    over, least = (10 ** (cfg.get(k, d) / 10) for k, d in (("stuck.missing_over_db", 6.0), ("stuck.missing_min_db", -20.0)))
    gone = (pl > over * np.maximum(ps, near(ps))) & (pl > least * pd.sum(axis=1).mean())
    if gone.any(axis=1).sum() < 2:
        return LevelCheck(vary, off)
    extra = (pl * gone).sum(axis=0)
    bands = np.flatnonzero(extra >= 0.1 * extra.max())
    each = (pl * gone)[:, bands].sum(axis=1)
    blocks = np.flatnonzero(each >= 0.1 * each.max())            # not the bar before, which only holds the note's edge
    what = _name(left, sr, block, blocks, edges[bands[0]][0], edges[bands[-1]][2])
    return LevelCheck(vary, off, f"{what}, {'in' if bar_s else 'at'} {_spans(blocks, bar_s, first_bar)}")
