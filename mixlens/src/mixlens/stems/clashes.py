"""Two parts fighting for the same band at the same time (spec 4.3), merged into findings like
"synths and guitars, 250-630 Hz, bars 61-76". Kick against bass only counts right after each kick."""
from __future__ import annotations

from dataclasses import dataclass
from itertools import combinations

import numpy as np
from scipy import ndimage

from mixlens.config import Config
from mixlens.dsp.segments import detect_onsets
from mixlens.io.loader import to_mono
from mixlens.stems.loader import REVERB, GroupSet
from mixlens.stems.zones import EPS, Spectra


@dataclass
class Clash:
    a: str
    b: str
    low: float
    high: float
    first: int
    last: int
    score: float                  # mean overlap x prominence over the merged cells
    cells: int
    kick_bass: bool
    own_share: dict[str, float]   # each part's own energy inside this range, as a share of all of it

    @property
    def bars(self) -> int:
        return self.last - self.first + 1


def is_kick(name: str) -> bool:
    return "kick" in name


def is_bass(name: str) -> bool:
    return "bass" in name and not is_kick(name)


def _active(power: np.ndarray, active_db: float) -> np.ndarray:
    """Frames where a part plays: within `active_db` of its own loud frames."""
    fp = power.sum(axis=0)
    loud = fp[fp > EPS]
    if not loud.size:
        return np.zeros_like(fp, dtype=bool)
    return 10 * np.log10(fp + EPS) > 10 * np.log10(np.percentile(loud, 95)) - active_db


def _after_kicks(kick: np.ndarray, sr: int, n_frames: int, hop_s: float, window_s: float) -> np.ndarray:
    """Frames inside the `window_s` after each kick onset."""
    t = np.arange(n_frames) * hop_s
    mask = np.zeros(n_frames, dtype=bool)
    for on in detect_onsets(to_mono(kick), sr):
        mask |= (t >= on) & (t <= on + window_s)
    return mask


def pair_clashes(sp: Spectra, gs: GroupSet, cfg: Config, bars: tuple[int, int] | None = None) -> list[Clash]:
    """Every pair of groups, scored per band and bar, with neighbouring clashing cells merged."""
    loudest, prom_db = 10 * np.log10(sp.total_band + EPS).max(axis=0), cfg.get("stuck.prominence_db", 30.0)
    active_db, floor = cfg.get("stuck.active_db", 40.0), cfg.get("stuck.clash_min", 0.45)
    min_bars = cfg.get("stuck.clash_min_bars", 2)
    groups = [n for n in sp.names if n != REVERB]
    act = {n: _active(sp.band[n], active_db) for n in groups}
    bar_ids = np.arange(sp.first_bar, sp.last_bar + 1)
    in_bar = [sp.bar_of_frame == b for b in bar_ids]
    kick_masks: dict[str, np.ndarray] = {}   # one per kick file, as each hits at its own times
    out = []
    for a, b in combinations(groups, 2):
        kb = (is_kick(a) and is_bass(b)) or (is_kick(b) and is_bass(a))
        pa, pb = sp.band[a], sp.band[b]
        # prominence of the pair, not of the band: two parts that are barely there don't clash
        # just because a third one is loud in the same place
        prom = np.clip(1.0 + (10 * np.log10(pa + pb + EPS) - loudest) / prom_db, 0.0, 1.0)
        val = 2 * np.minimum(pa, pb) / (pa + pb + EPS) * prom
        both = act[a] & act[b]
        if kb:
            kick = a if is_kick(a) else b
            if kick not in kick_masks:
                kick_masks[kick] = _after_kicks(gs.groups[kick], gs.sr, val.shape[1], sp.hop_s, cfg.get("stuck.kick_window_ms", 100) / 1000.0)
            both &= kick_masks[kick]
        grid = np.full((len(sp.edges), len(bar_ids)), np.nan)
        for j, m in enumerate(in_bar):
            m = m & both
            if m.sum() >= 2:
                grid[:, j] = val[:, m].mean(axis=1)
        hot = np.nan_to_num(grid, nan=0.0) >= floor
        labels, n = ndimage.label(hot)
        for k in range(1, n + 1):
            bi, bj = np.nonzero(labels == k)
            first, last = int(bar_ids[bj.min()]), int(bar_ids[bj.max()])
            if bars:
                first, last = max(first, bars[0]), min(last, bars[1])
                if first > last:
                    continue
            if last - first + 1 < min_bars:
                continue
            frames = (sp.bar_of_frame >= first) & (sp.bar_of_frame <= last)
            lo_i, hi_i = int(bi.min()), int(bi.max())
            own = {g: float(sp.band[g][lo_i:hi_i + 1][:, frames].sum() / (sp.band[g][:, frames].sum() + EPS)) for g in (a, b)}
            out.append(Clash(a, b, sp.edges[lo_i][0], sp.edges[hi_i][2], first, last, float(grid[bi, bj].mean()),
                             int(len(bi)), kb, own))
    return sorted(out, key=lambda c: -c.score * c.cells)
