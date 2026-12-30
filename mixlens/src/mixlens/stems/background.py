"""Background sounds: white noise, a door slam, an elevator ding. They're there on purpose, so they count
when the bounces are checked against `dry`, but they're never blamed, never cut and never make another part
look crowded."""
from __future__ import annotations

import re

import numpy as np

from mixlens.config import Config
from mixlens.stems.zones import EPS, Spectra, range_matrix, zone_power

BLOCK_S = 0.35      # long enough for noise to have a steady level, short enough to place a one-off sound


def is_background(name: str, cfg: Config) -> bool:
    """`background`, `misc`, `white_noise`... Every word has to match, so `background_vocals` is still vocals."""
    words = re.findall(r"[a-z]+", name.lower())
    return bool(words) and set(words) <= set(cfg.get("stuck.background_words", []))


def unexplained_db(left: np.ndarray, background: np.ndarray, dry: np.ndarray, sr: int, cfg: Config) -> float:
    """How much of `left` (dry minus the instruments) is louder than the background bounce, in dB against `dry`.
    A noise generator plays differently on every bounce, so it never cancels out, but its level in each
    range stays the same. A missing instrument is louder than the background somewhere, so it still shows."""
    n = int(BLOCK_S * sr)
    freqs, win = np.fft.rfftfreq(n, 1.0 / sr), np.hanning(n).astype(np.float32)
    zones = range_matrix(freqs, [(z["low"], z["high"]) for z in cfg.get("stuck.zones")])

    def power(x: np.ndarray) -> np.ndarray:
        mono = x.mean(axis=0)
        mono = np.pad(mono, (0, -len(mono) % n)).reshape(-1, n)
        return np.abs(np.fft.rfft(mono * win, axis=1)) ** 2 @ zones.T

    over = np.maximum(power(left) - power(background), 0.0).sum()
    return float(10 * np.log10((over + EPS) / (power(dry).sum() + EPS)))


def loud_note(background: np.ndarray, sr: int, sp: Spectra, cfg: Config) -> str | None:
    """A heads-up when the background is louder than all the parts together in a range for most of the song.
    It isn't a finding, as it may well be the point. One-off sounds and noise in a quiet intro don't trigger it."""
    bg = zone_power(background, sr, cfg)
    bars = [sp.bar_of_frame == b for b in range(sp.first_bar, sp.last_bar + 1)]
    share = np.array([bg[:, m].sum(axis=1) / (bg[:, m].sum(axis=1) + sp.total_zone[:, m].sum(axis=1) + EPS) for m in bars if m.any()])
    total = bg.sum(axis=1) + sp.total_zone.sum(axis=1)
    heard = 10 * np.log10(total / (total.sum() + EPS) + EPS) >= cfg.get("stuck.quiet_zone_db", -35.0)
    most = (share >= cfg.get("stuck.culprit_share", 0.6)).mean(axis=0) >= cfg.get("stuck.background_most_bars", 0.5)
    names = [z["name"] for z, h, m in zip(sp.zones, heard, most) if h and m]
    if not names:
        return None
    where = f"{' and '.join([', '.join(names[:-1]), names[-1]] if len(names) > 1 else names)} range{'s' if len(names) > 1 else ''}"
    return (f"Your background sounds are louder than all the parts together in the {where} for most of the song. If that's the "
            "sound you want, leave it. If those parts feel buried, turn the background down 2-3 dB before changing anything else.")
