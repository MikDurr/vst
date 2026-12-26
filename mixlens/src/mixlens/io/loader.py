"""WAV loading, resampling, and length/alignment checks."""
from __future__ import annotations

import hashlib
from pathlib import Path

import numpy as np
import soundfile as sf
from scipy.signal import resample_poly


def load_wav(path: str | Path, target_sr: int | None = None) -> tuple[np.ndarray, int]:
    """Load an audio file as float32, shape (channels, samples), always 2D.

    Mono files are returned as (1, n). If `target_sr` is given and differs
    from the file's rate, the signal is resampled with `resample_poly`.
    """
    data, sr = sf.read(str(path), dtype="float32", always_2d=True)
    audio = data.T  # (channels, samples)
    if target_sr is not None and sr != target_sr:
        audio = resample_audio(audio, sr, target_sr)
        sr = target_sr
    return audio, sr


def resample_audio(audio: np.ndarray, sr_in: int, sr_out: int) -> np.ndarray:
    if sr_in == sr_out:
        return audio
    g = np.gcd(sr_in, sr_out)
    up, down = sr_out // g, sr_in // g
    return np.stack(
        [resample_poly(ch, up, down).astype(np.float32) for ch in audio], axis=0
    )


def to_mono(audio: np.ndarray) -> np.ndarray:
    """Average channels down to mono, shape (samples,)."""
    return audio.mean(axis=0)


STARTS_MATCH_S = 0.05   # a stem whose sound lines up with the mix within this is bounced from the same start
TAIL_S = 15.0           # how far a stem's reverb tail may run past where the mix bounce stopped
QUIET_DB = -50.0        # a stem running past the mix may be trimmed if what's past the end is quieter than this
_HOP_S = 0.01


def check_alignment(stems: dict[str, np.ndarray], tolerance_samples: int = 0, sr: int | None = None,
                    base: str = "mix") -> dict[str, np.ndarray]:
    """Bring every stem to the mix's length, or explain why it can't be.

    All stems should be bounced over the same range, from the start of the song (spec 1.1). A DAW
    often doesn't: a bounce can stop when its last clip ends, or run on into a reverb tail. Those
    only differ at the end, so with `sr` given a stem whose sound lines up with the mix is padded
    with silence or trimmed (if what's cut is near-silent). A stem bounced from a different start
    point can't be fixed by trimming, so the error says which one and how far into the song it starts.
    """
    lengths = {name: audio.shape[-1] for name, audio in stems.items()}
    lo, hi = min(lengths.values()), max(lengths.values())
    if hi - lo <= tolerance_samples:
        return stems
    if sr is None or base not in stems:
        raise ValueError(f"Stem lengths misaligned beyond tolerance: {lengths}")

    mix = stems[base]
    n = mix.shape[-1]
    out, problems = dict(stems), []
    for name, audio in stems.items():
        if name == base or abs(audio.shape[-1] - n) <= tolerance_samples:
            continue
        here = f"`{name}` is {audio.shape[-1] / sr:.1f} s"
        start = stem_start_in_mix(audio, mix, sr)
        if start is None:
            problems.append(f"{here}, against {n / sr:.1f} s for `{base}`, and it couldn't be matched against `{base}` to line it up.")
            continue
        if abs(start) > STARTS_MATCH_S:
            where = (f"its sound belongs {start:.1f} s into the song, so its bounce started there instead of at the top"
                     if start > 0 else f"it starts {-start:.1f} s before the song does")
            problems.append(f"{here}: {where}.")
            continue
        if audio.shape[-1] < n:
            out[name] = np.pad(audio, ((0, 0), (0, n - audio.shape[-1])))
        elif _db(audio[:, n:]) < QUIET_DB:
            out[name] = audio[:, :n]
        else:
            problems.append(f"{here}: it lines up with `{base}` but keeps playing {(audio.shape[-1] - n) / sr:.1f} s past its end.")
    if problems:
        raise ValueError(
            f"The stems don't line up with {'the mix' if base == 'mix' else f'`{base}`'} ({n / sr:.1f} s).\n- " + "\n- ".join(problems) + "\n"
            f"Bounce every stem over the same range: from the very start of the song to its end, the same range as {'the mix' if base == 'mix' else f'`{base}`'}. "
            "Trimming or re-cutting a clip doesn't change where its bounce starts."
        )
    return out


def _db(x: np.ndarray) -> float:
    return float(20.0 * np.log10(np.sqrt(np.mean(np.square(x, dtype=np.float64))) + 1e-12)) if x.size else -240.0


def _onsets(audio: np.ndarray, sr: int) -> np.ndarray:
    hop = max(1, int(sr * _HOP_S))
    x = audio.mean(axis=0) if audio.ndim > 1 else audio
    k = len(x) // hop
    e = np.sqrt(np.mean(np.square(x[: k * hop].reshape(k, hop), dtype=np.float64), axis=1))
    return np.diff(np.log(e + 1e-6), prepend=0.0).clip(0.0)


def stem_start_in_mix(stem: np.ndarray, mix: np.ndarray, sr: int) -> float | None:
    """Seconds into the mix where the stem's first sample belongs (0 when bounced from the same
    start), from matching note onsets. None when the match isn't clear enough to trust."""
    from scipy.signal import correlate

    a, b = _onsets(mix, sr), _onsets(stem, sr)
    if len(a) < 10 or len(b) < 10 or not b.any():
        return None
    # where the stem has sound: its first sound can't land before the song starts, and its sound
    # can only run past the mix's end by a tail's worth (the mix bounce may have cut it)
    hop = max(1, int(sr * _HOP_S))
    loud = np.flatnonzero(_frame_db(stem, hop) > -60.0)
    if loud.size == 0:
        return None
    lags = np.arange(-(len(b) - 1), len(a))
    ok = (lags + loud[0] >= -1) & (lags + loud[-1] <= len(a) + int(TAIL_S / _HOP_S))
    c = correlate(a - a.mean(), b - b.mean(), mode="full", method="fft")
    c = np.where(ok, c, -np.inf)
    i = int(np.argmax(c))
    inside = c[ok]
    peak = c[i]
    rest = np.delete(c, slice(max(0, i - 20), i + 21))
    rest = rest[np.isfinite(rest)]
    if not np.isfinite(peak) or (rest.size and peak < 3.0 * np.std(inside)):   # no clear winner: don't guess
        return None
    return float(lags[i]) * _HOP_S


def _frame_db(audio: np.ndarray, hop: int) -> np.ndarray:
    x = np.abs(audio).max(axis=0) if audio.ndim > 1 else np.abs(audio)
    k = len(x) // hop
    return 20.0 * np.log10(x[: k * hop].reshape(k, hop).max(axis=1) + 1e-12)


def audio_hash(path: str | Path) -> str:
    """Content hash of a file, used to skip re-analysis of unchanged stems."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def stems_hash(paths: dict[str, Path]) -> str:
    h = hashlib.sha256()
    for name in sorted(paths):
        h.update(name.encode())
        h.update(audio_hash(paths[name]).encode())
    return h.hexdigest()
