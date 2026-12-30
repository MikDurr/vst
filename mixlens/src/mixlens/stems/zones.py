"""Who owns each frequency zone, bar range by bar range: shares, n_eff, the verdict, and the
digital mute test (each part removed from the summed audio, so phase between parts counts)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import numpy as np

from mixlens.config import Config
from mixlens.dsp.bands import third_octave_edges
from mixlens.io.loader import to_mono

if TYPE_CHECKING:
    from mixlens.stems.loader import GroupSet

EPS = 1e-20
CULPRIT, BUILDUP, PAIR, MIXED = "culprit", "buildup", "pair", "mixed"
HIGH, MEDIUM, LOW = "high", "medium", "low"


@dataclass(frozen=True)
class Window:
    label: str
    first: int          # bar numbers as in Logic, inclusive
    last: int

    @property
    def bars(self) -> int:
        return self.last - self.first + 1


@dataclass
class Spectra:
    names: list[str]                      # the parts: groups, then the reverb
    edges: list[tuple[float, float, float]]   # 1/3-octave (low, centre, high)
    zones: list[dict]
    bar_of_frame: np.ndarray              # bar number (Logic's) each frame sits in
    band: dict[str, np.ndarray]           # part -> (bands, frames) power
    zone: dict[str, np.ndarray]           # part -> (zones, frames) power
    total_band: np.ndarray                # the summed audio, (bands, frames)
    total_zone: np.ndarray
    muted_zone: dict[str, np.ndarray]     # part -> the summed audio without it, (zones, frames)
    hop_s: float
    first_bar: int
    last_bar: int


@dataclass
class ZoneResult:
    zone: str
    low: float
    high: float
    window: Window
    verdict: str
    shares: list[tuple[str, float]]       # largest first
    n_eff: float
    excess_db: float                      # how far over its range (own median, or references)
    mute_db: list[tuple[str, float]]      # how far the zone drops with each part removed, largest first
    confidence: str
    problem: bool                         # too strong, so worth reporting
    ref_excess_db: float | None = None
    notes: list[str] = field(default_factory=list)


def range_matrix(freqs: np.ndarray, ranges) -> np.ndarray:
    """(ranges, bins) 0/1 matrix summing STFT bins into each frequency range."""
    return np.stack([((freqs >= lo) & (freqs < hi)).astype(np.float32) for lo, hi in ranges])


def zone_power(audio: np.ndarray, sr: int, cfg: Config) -> np.ndarray:
    """One sound's power per zone and frame, on the same frames as `compute_spectra`."""
    import librosa

    n_fft, hop = cfg.get("stft.tonal.n_fft", 4096), cfg.get("stft.tonal.hop", 1024)
    mz = range_matrix(librosa.fft_frequencies(sr=sr, n_fft=n_fft), [(z["low"], z["high"]) for z in cfg.get("stuck.zones")])
    return mz @ (np.abs(librosa.stft(to_mono(audio).astype(np.float32), n_fft=n_fft, hop_length=hop, window="hann")) ** 2)


def compute_spectra(gs: GroupSet, cfg: Config, bpm: float, beats_per_bar: int = 4, first_bar: int = 1) -> Spectra:
    """Power per part, per 1/3-octave band and per zone, per frame; and the summed audio with each part
    removed. Two passes keep only one complex STFT (the sum) in memory at a time."""
    import librosa

    n_fft, hop = cfg.get("stft.tonal.n_fft", 4096), cfg.get("stft.tonal.hop", 1024)
    edges = third_octave_edges(cfg.get("ltas.low_hz", 31.5), cfg.get("ltas.high_hz", 16000.0))
    zones = list(cfg.get("stuck.zones"))
    freqs = librosa.fft_frequencies(sr=gs.sr, n_fft=n_fft)
    mb, mz = range_matrix(freqs, [(lo, hi) for lo, _c, hi in edges]), range_matrix(freqs, [(z["low"], z["high"]) for z in zones])
    stft = lambda a: librosa.stft(to_mono(a).astype(np.float32), n_fft=n_fft, hop_length=hop, window="hann")

    parts = gs.parts
    band, zone, total = {}, {}, None
    for name, audio in parts.items():
        s = stft(audio)
        p = np.abs(s) ** 2
        band[name], zone[name] = mb @ p, mz @ p
        total = s if total is None else total + s
    tp = np.abs(total) ** 2
    muted = {name: mz @ (np.abs(total - stft(audio)) ** 2) for name, audio in parts.items()}

    frames = tp.shape[1]
    bar_s = beats_per_bar * 60.0 / bpm
    bar_of = first_bar + np.floor(np.arange(frames) * hop / gs.sr / bar_s).astype(int)
    last = first_bar + int(np.ceil(gs.seconds / bar_s)) - 1
    return Spectra(list(parts), edges, zones, np.minimum(bar_of, last), band, zone, mb @ tp, mz @ tp, muted,
                   hop / gs.sr, first_bar, last)


def windows(sp: Spectra, sections: dict[str, tuple[int, int]], block: int) -> list[Window]:
    """The bar ranges to judge: the song's sections where it has them, otherwise blocks of `block` bars.
    Clipped to the bars the bounces cover."""
    out = [Window(n, max(a, sp.first_bar), min(b, sp.last_bar)) for n, (a, b) in sorted(sections.items(), key=lambda kv: kv[1][0])
           if b >= sp.first_bar and a <= sp.last_bar]
    if out:
        return out
    return [Window(f"bars {a}-{min(a + block - 1, sp.last_bar)}", a, min(a + block - 1, sp.last_bar))
            for a in range(sp.first_bar, sp.last_bar + 1, block)]


def _mask(sp: Spectra, w: Window) -> np.ndarray:
    return (sp.bar_of_frame >= w.first) & (sp.bar_of_frame <= w.last)


def verdict(shares: list[tuple[str, float]], cfg: Config) -> tuple[str, float]:
    """Spec 4.1: one culprit, buildup, a pair, or mixed; and n_eff, how many parts really contribute."""
    v = np.array([s for _n, s in shares])
    n_eff = float(1.0 / max(np.sum(v ** 2), EPS))
    top, two = v[0], v[:2].sum()
    if top >= cfg.get("stuck.culprit_share", 0.6):
        return CULPRIT, n_eff
    if n_eff >= cfg.get("stuck.buildup_n_eff", 3.0) and top <= cfg.get("stuck.buildup_max_share", 0.45):
        return BUILDUP, n_eff
    if two >= cfg.get("stuck.pair_top_two", 0.75):
        return PAIR, n_eff
    return MIXED, n_eff


def zone_results(sp: Spectra, ws: list[Window], cfg: Config, ref_excess=None) -> list[ZoneResult]:
    """Every zone in every window, with its verdict and whether it's too strong. `ref_excess(zone_index,
    mask)` gives how far the full mix sits over the references' range, when there are references."""
    rel = np.full((len(sp.zones), len(ws)), np.nan)
    for j, w in enumerate(ws):
        m = _mask(sp, w)
        if m.any():
            zt = sp.total_zone[:, m].mean(axis=1)
            rel[:, j] = 10 * np.log10((zt + EPS) / (zt.sum() + EPS))
    median = np.nanmedian(rel, axis=1) if len(ws) >= 3 else np.full(len(sp.zones), np.nan)
    gate = len(ws) >= 3 or ref_excess is not None   # too few bar ranges to know what's normal for this song
    out = []
    for j, w in enumerate(ws):
        m = _mask(sp, w)
        if not m.any():
            continue
        for i, z in enumerate(sp.zones):
            if not np.isfinite(rel[i, j]) or rel[i, j] < cfg.get("stuck.quiet_zone_db", -40.0):
                continue
            power = {n: float(sp.zone[n][i, m].mean()) for n in sp.names}
            total = sum(power.values()) + EPS
            shares = sorted(((n, p / total) for n, p in power.items()), key=lambda kv: -kv[1])
            v, n_eff = verdict(shares, cfg)
            summed = float(sp.total_zone[i, m].mean()) + EPS
            mute = sorted(((n, 10 * np.log10(summed / (float(sp.muted_zone[n][i, m].mean()) + EPS))) for n in sp.names),
                          key=lambda kv: -kv[1])
            own = float(rel[i, j] - median[i]) if np.isfinite(median[i]) else 0.0
            refx = ref_excess(i, m) if ref_excess is not None else None
            over_own = own >= cfg.get("stuck.too_strong_db", 2.0)
            over_ref = refx is not None and refx > cfg.get("stuck.above_refs_db", 0.0)
            problem = over_own or over_ref or not gate
            excess = max(own, refx if refx is not None else -np.inf)
            conf = _confidence(v, shares, mute, cfg)
            if not gate:
                conf = {HIGH: MEDIUM, MEDIUM: LOW}.get(conf, LOW)
            out.append(ZoneResult(z["name"], z["low"], z["high"], w, v, shares, n_eff, float(excess) if gate else 1.0,
                                  mute, conf, problem, refx))
    return out


def _confidence(v: str, shares, mute, cfg: Config) -> str:
    """The mute test backs the verdict up: muting the culprit (or the pair) clears the zone most."""
    if v == MIXED:
        return LOW
    if v == CULPRIT:
        return HIGH if mute[0][0] == shares[0][0] and mute[0][1] >= cfg.get("stuck.culprit_mute_db", 3.0) else MEDIUM
    if v == PAIR:
        return HIGH if {m for m, _d in mute[:2]} == {s for s, _x in shares[:2]} else MEDIUM
    return MEDIUM


def merge(results: list[ZoneResult]) -> list[ZoneResult]:
    """Neighbouring bar ranges with the same zone, verdict and parts become one result: the bars join
    up, and the numbers come from the range that's furthest over."""
    def who(r: ZoneResult):
        k = {CULPRIT: 1, PAIR: 2, BUILDUP: 2}.get(r.verdict, 1)
        return frozenset(n for n, _s in r.shares[:k])

    out: list[ZoneResult] = []
    for r in sorted((r for r in results if r.problem), key=lambda r: (r.zone, r.window.first)):
        prev = out[-1] if out else None
        if prev and prev.zone == r.zone and prev.verdict == r.verdict and who(prev) == who(r) and r.window.first <= prev.window.last + 1:
            best = r if r.excess_db > prev.excess_db else prev
            label = f"bars {prev.window.first}-{r.window.last}"
            out[-1] = ZoneResult(**{**best.__dict__, "window": Window(label, prev.window.first, r.window.last)})
        else:
            out.append(r)
    return out


def ltas_db(band_power: np.ndarray, edges, ref_low: float = 250.0, ref_high: float = 4000.0) -> np.ndarray:
    """Band levels normalised like the stored `ltas` feature (250 Hz-4 kHz mean density = 0), so a bar
    range of the full mix can sit against the references' tone range."""
    widths = np.array([hi - lo for lo, _c, hi in edges])
    dens = 10 * np.log10(band_power / widths + EPS)
    ref = [k for k, (_lo, c, _hi) in enumerate(edges) if ref_low <= c <= ref_high]
    return 10 * np.log10(band_power + EPS) - dens[ref].mean()
