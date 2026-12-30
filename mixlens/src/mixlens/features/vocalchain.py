"""What a vocal chain did to a vocal, measured from the finished vocal alone.

Run on the separated lead vocal of your mix and of each reference (both through the same
separator, so artefacts cancel out). Every measurement is named for the chain stage it
reflects:

- tuning     vc_tune_dev (cents off the nearest note), vc_tune_snap (share of sung time
             locked to a note), vc_glide (ms spent sliding between notes: retune speed)
- EQ         vc_ltas (1/3-octave tone curve, relative to the 1-4 kHz mean)
- compression vc_level_spread (LU of loudness movement), vc_crest (dB of transient peak)
- de-essing  vc_sib (how far S's spike above the vocal's upper mids)
- saturation vc_grit (how noise-like/dense the 2-8 kHz harmonics are) -- rough
- delay      vc_delay_ms, vc_delay_level (repeats heard after phrases end) -- rough
- width      vc_width (side vs mid of the vocal: doubles, wideners)
- wetness    vc_wet, and vc_steady for how synth-like the pitch is: see `vocalsound`
- vocoder    vc_chordal (how chord-like the vocal is: vocoders and stacked harmonies) -- rough
"""
from __future__ import annotations

import numpy as np

from mixlens.config import Config
from mixlens.features.vocalsound import sound_rows
from mixlens.types import FeatureRow

EPS = 1e-12
PITCH_SR = 16000
HOP_S = 0.01
VC_BANDS_HZ = (100, 125, 160, 200, 250, 315, 400, 500, 630, 800, 1000, 1250, 1600, 2000, 2500,
               3150, 4000, 5000, 6300, 8000, 10000, 12500, 16000)


def _mono(x: np.ndarray) -> np.ndarray:
    x = np.asarray(x, dtype=np.float32)
    return x.mean(axis=0) if x.ndim == 2 else x


def _active(mono: np.ndarray, sr: int, hop: int, below_db: float = 30.0) -> np.ndarray:
    """Frames where the vocal is actually singing (within `below_db` of its loud parts)."""
    n = len(mono) // hop
    if n == 0:
        return np.zeros(0, dtype=bool)
    rms = np.sqrt(np.mean(mono[: n * hop].reshape(n, hop) ** 2, axis=1) + EPS)
    db = 20 * np.log10(rms + EPS)
    return db > np.percentile(db, 95) - below_db


# ---------------------------------------------------------------- tuning
def tuning(mono: np.ndarray, sr: int) -> list[FeatureRow]:
    import librosa

    y = librosa.resample(mono, orig_sr=sr, target_sr=PITCH_SR) if sr != PITCH_SR else mono
    hop = int(PITCH_SR * HOP_S)
    # Coarse pYIN (semitone steps, fast) decides where the voice is singing; plain YIN, which
    # interpolates between bins, gives the fine pitch that tuning is judged on.
    coarse, voiced, _prob = librosa.pyin(y, fmin=70, fmax=1100, sr=PITCH_SR, frame_length=1024, hop_length=hop,
                                         resolution=1.0, max_transition_rate=60)
    fine = librosa.yin(y, fmin=70, fmax=1100, sr=PITCH_SR, frame_length=1024, hop_length=hop)
    n = min(len(coarse), len(fine))
    coarse, voiced, fine = coarse[:n], voiced[:n], fine[:n]
    agree = np.abs(12 * np.log2(np.maximum(fine, 1) / np.maximum(np.nan_to_num(coarse, nan=1.0), 1))) < 0.75
    f0 = np.where(voiced & np.isfinite(coarse) & agree, fine, np.nan)
    midi = 69 + 12 * np.log2(f0 / 440.0)
    ok = np.isfinite(midi)
    if ok.sum() < 50:
        return []
    cents = (midi[ok] * 100) % 100
    # The song's own tuning reference (A=440 or not): the circular mean of where notes land.
    ang = cents / 100 * 2 * np.pi
    offset = (np.angle(np.mean(np.exp(1j * ang))) / (2 * np.pi)) * 100
    dev_all = np.full_like(midi, np.nan)
    dev_all[ok] = ((midi[ok] * 100 - offset + 50) % 100) - 50     # -50..50 cents from the nearest note
    dev = np.abs(dev_all[ok])
    rows = [FeatureRow("vc_tune_dev", float(np.median(dev))),
            FeatureRow("vc_tune_snap", float(np.mean(dev <= 10)))]

    # Retune speed: how long the voice spends between notes when it moves from one held
    # note to the next. Hard tuning jumps (a frame or two); a natural voice slides.
    note = np.where(ok, np.round(midi - offset / 100), np.nan)
    stable = ok & (np.abs(np.nan_to_num(dev_all, nan=99)) <= 15)
    glides, i, n = [], 0, len(midi)
    while i < n:
        if stable[i]:
            j = i
            while j + 1 < n and stable[j + 1] and note[j + 1] == note[i]:
                j += 1
            k = j + 1
            while k < n and ok[k] and not stable[k]:
                k += 1
            if j - i >= 2 and k < n and stable[k] and note[k] != note[i] and k - j - 1 <= 30:
                m = k
                while m + 1 < n and stable[m + 1] and note[m + 1] == note[k]:
                    m += 1
                if m - k >= 2:
                    glides.append((k - j - 1) * HOP_S * 1000)
            i = k if k > i else i + 1
        else:
            i += 1
    if len(glides) >= 10:
        rows.append(FeatureRow("vc_glide", float(np.median(glides))))
    return rows


# ---------------------------------------------------------------- tone, dynamics, sibilance, grit
def tone_and_dynamics(mono: np.ndarray, sr: int) -> list[FeatureRow]:
    import librosa

    n_fft, hop = 4096, 1024
    mag = np.abs(librosa.stft(mono, n_fft=n_fft, hop_length=hop)) ** 2
    freqs = librosa.fft_frequencies(sr=sr, n_fft=n_fft)
    act = _active(mono, sr, hop)[: mag.shape[1]]
    if act.sum() < 20:
        return []
    m = mag[:, : len(act)][:, act]

    def band(lo, hi, frames=None):
        sel = (freqs >= lo) & (freqs < hi)
        x = m[sel].sum(axis=0) if frames is None else frames[sel].sum(axis=0)
        return x

    rows = []
    mean_spec = m.mean(axis=1)
    ref = 10 * np.log10(mean_spec[(freqs >= 1000) & (freqs < 4000)].sum() + EPS)
    for c in VC_BANDS_HZ:
        lo, hi = c / 2 ** (1 / 6), c * 2 ** (1 / 6)
        sel = (freqs >= lo) & (freqs < hi)
        if sel.any():
            rows.append(FeatureRow("vc_ltas", float(10 * np.log10(mean_spec[sel].sum() + EPS) - ref), f"{c}Hz"))

    # S's: the loudest moments of 5-10 kHz against the vocal's 1-4 kHz body, frame by frame
    hf = 10 * np.log10(band(5000, 10000) + EPS)
    body = 10 * np.log10(band(1000, 4000) + EPS)
    rows.append(FeatureRow("vc_sib", float(np.percentile(hf - body, 97))))

    # Grit: saturation fills in the space between harmonics, so 2-8 kHz gets flatter (more noise-like)
    sel = (freqs >= 2000) & (freqs < 8000)
    sub = m[sel] + EPS
    flat = np.exp(np.mean(np.log(sub), axis=0)) / np.mean(sub, axis=0)
    rows.append(FeatureRow("vc_grit", float(10 * np.log10(np.median(flat) + EPS))))

    # Compression: how much the sung level moves (400 ms windows) and how spiky it is (50 ms)
    win = int(0.4 * sr)
    n = len(mono) // win
    if n >= 10:
        lvl = 10 * np.log10(np.mean(mono[: n * win].reshape(n, win) ** 2, axis=1) + EPS)
        lvl = lvl[lvl > np.percentile(lvl, 95) - 20]
        if len(lvl) >= 5:
            rows.append(FeatureRow("vc_level_spread", float(np.std(lvl))))
    w = int(0.05 * sr)
    n = len(mono) // w
    if n >= 20:
        seg = mono[: n * w].reshape(n, w)
        rms = np.sqrt(np.mean(seg ** 2, axis=1) + EPS)
        peak = np.max(np.abs(seg), axis=1) + EPS
        loud = rms > np.percentile(rms, 95) * 10 ** (-20 / 20)
        if loud.sum() >= 10:
            rows.append(FeatureRow("vc_crest", float(np.median(20 * np.log10(peak[loud] / rms[loud])))))
    return rows


# ---------------------------------------------------------------- width
def width(vocal: np.ndarray, sr: int) -> list[FeatureRow]:
    v = np.asarray(vocal, dtype=np.float32)
    if v.ndim != 2 or v.shape[0] < 2:
        return []
    mid, side = (v[0] + v[1]) / 2, (v[0] - v[1]) / 2
    hop = int(0.1 * sr)
    act = _active(mid, sr, hop)
    n = len(act)
    if act.sum() < 10:
        return []
    me = np.mean(mid[: n * hop].reshape(n, hop) ** 2, axis=1)[act].sum()
    se = np.mean(side[: n * hop].reshape(n, hop) ** 2, axis=1)[act].sum()
    return [FeatureRow("vc_width", float(10 * np.log10((se + EPS) / (me + EPS))))]


# ---------------------------------------------------------------- delay (rough)
def delay(mono: np.ndarray, sr: int) -> list[FeatureRow]:
    """Line up the vocal's level after every phrase that's followed by a real gap. A delay
    leaves one of two marks there: a bump (the repeat of a short last word) or, after a held
    note, a plateau of echo that stops sharply at the delay time. A reverb tail does neither:
    it fades smoothly. Phrases followed quickly by the next one are skipped, or the next phrase
    would read as an echo."""
    none = [FeatureRow("vc_delay_ms", 0.0), FeatureRow("vc_delay_level", -60.0)]
    hop = int(0.01 * sr)
    n = len(mono) // hop
    if n < 500:
        return []
    db = np.maximum(10 * np.log10(np.mean(mono[: n * hop].reshape(n, hop) ** 2, axis=1) + EPS), -120)
    loud = np.percentile(db, 95)
    on = db > loud - 8           # the dry phrase itself; repeats sit lower than this
    ends = []
    for i in range(40, n - 100):
        if on[i - 1] and not on[i] and on[i - 40:i].mean() > 0.5 and not on[i + 5:i + 95].any():
            ends.append(i)
    if len(ends) < 5:
        return none
    curves = np.array([db[e:e + 95] - np.median(db[e - 30:e]) for e in ends])
    avg = np.convolve(np.median(curves, axis=0), np.ones(3) / 3, mode="same")  # 0-950 ms after the end
    trend = np.minimum.accumulate(avg)
    lift = avg - trend
    found = None
    for i in range(8, 88):
        bump = lift[i] >= 3 and -40 < avg[i] < -3 and lift[i] == lift[max(0, i - 6):i + 7].max()
        held = i >= 12 and np.ptp(avg[i - 10:i]) < 3 and -30 < avg[i - 1] < -3 and avg[i - 1] - avg[min(i + 5, len(avg) - 1)] >= 8
        if bump:
            found = (i, float(avg[i]))
            break
        if held:  # the delay time is where the plateau falls away fastest
            j = max(range(i, min(i + 8, len(avg) - 1)), key=lambda k: avg[k - 1] - avg[k + 1])
            found = (j, float(avg[i - 1]))
            break
    if not found:
        return none
    return [FeatureRow("vc_delay_ms", float(found[0] * 10)), FeatureRow("vc_delay_level", found[1])]


# ---------------------------------------------------------------- chordal / vocoder (rough)
def chordal(mono: np.ndarray, sr: int) -> list[FeatureRow]:
    """Pitch classes ringing at once in the vocal. A single sung line folds down to one or two
    strong pitch classes; a vocoder or a stack of harmonies lights up a chord."""
    import librosa

    hop = 4096
    S = np.abs(librosa.stft(mono, n_fft=8192, hop_length=hop)) ** 2
    freqs = librosa.fft_frequencies(sr=sr, n_fft=8192)
    S[(freqs < 100) | (freqs > 2000)] = 0  # fundamentals and low harmonics only: upper harmonics blur the chroma
    chroma = librosa.feature.chroma_stft(S=S, sr=sr, n_chroma=12)
    energy = S.sum(axis=0)
    act = energy > np.percentile(energy, 95) * 10 ** (-20 / 10)
    if act.sum() < 20:
        return []
    c = chroma[:, act]
    strong = (c >= 0.6 * c.max(axis=0, keepdims=True)).sum(axis=0)
    return [FeatureRow("vc_chordal", float(np.mean(strong)))]


def extract_vocal_chain(vocal: np.ndarray, sr: int, cfg: Config | None = None) -> list[FeatureRow]:
    """Every vocal-chain measurement for one separated lead vocal (channels x samples)."""
    v = np.nan_to_num(np.asarray(vocal, dtype=np.float32))
    mono = _mono(v)
    if np.sqrt(np.mean(mono ** 2)) < 1e-5:
        return []  # no vocal to speak of
    rows: list[FeatureRow] = []
    for step in (lambda: tuning(mono, sr), lambda: tone_and_dynamics(mono, sr), lambda: width(v, sr),
                 lambda: delay(mono, sr), lambda: chordal(mono, sr), lambda: sound_rows(v, sr)):
        rows += step()
    return rows
