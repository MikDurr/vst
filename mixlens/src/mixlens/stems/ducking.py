"""Put back the ducking that solo bounces lose.

A group bounced alone isn't turned down by the parts it ducks to, so the groups stop adding up to `dry`.
Ducking is only a volume change over time, and `dry` has the real one: at each moment, find how far each
group must be turned down for the sum to match. A missing group or a different sound can't be explained
that way, so those still show up as a mismatch afterwards.
"""
from __future__ import annotations

import numpy as np

HOP = 64            # samples between volume points
EMPHASIS = 0.95     # evens out lows and highs, so parts sharing the low end can still be told apart
PULL = 1e-3         # pull towards "not turned down" where a group is too quiet to tell
ROUNDS = 40


def recover(groups: dict[str, np.ndarray], dry: np.ndarray, sr: int, window_ms: float = 9.0) -> tuple[dict[str, np.ndarray], dict[str, float]]:
    """(the groups with their ducking back, {group: the most it is turned down, in dB})."""
    names, m = list(groups), dry.shape[1] // HOP
    window = np.hanning(max(3, round(window_ms * sr / 1000 / HOP)) + 2)[1:-1]
    even = lambda x: EMPHASIS * np.diff(x, axis=1, prepend=0.0) + (1 - EMPHASIS) * x

    def match(a: np.ndarray, b: np.ndarray) -> np.ndarray:
        """How alike two signals are around each volume point."""
        return np.convolve((a * b).sum(axis=0)[: m * HOP].reshape(m, HOP).sum(axis=1, dtype=np.float64), window, "same")

    x, d = [even(groups[k]) for k in names], even(dry)
    a = np.zeros((len(names), len(names), m))
    for i in range(len(names)):
        for j in range(i, len(names)):
            a[i, j] = a[j, i] = match(x[i], x[j])
    b, pull = [match(xi, d) for xi in x], PULL * match(d, d).mean() + 1e-20
    gain = np.ones((len(names), m))
    for _ in range(ROUNDS):      # least squares, one group at a time, never louder than it was bounced
        for i in range(len(names)):
            others = np.einsum("jt,jt->t", a[i], gain) - a[i, i] * gain[i]
            gain[i] = np.clip((b[i] - others + pull) / (a[i, i] + pull), 0.0, 1.0)

    out, most, t, points = {}, {}, np.arange(dry.shape[1]), np.arange(m) * HOP + HOP / 2
    for i, k in enumerate(names):
        out[k] = groups[k] * np.interp(t, points, gain[i]).astype(np.float32)
        playing = a[i, i] > 0.05 * a[i, i].mean()
        most[k] = float(-20 * np.log10(np.percentile(gain[i][playing], 5) + 1e-3)) if playing.any() else 0.0
    return out, most
