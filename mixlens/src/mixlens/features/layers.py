"""What is playing, and when: the measurements behind arrangement advice.

Averages over a whole song can't say "your hooks have half the hi-hats your
references do", so everything here is measured separately on the song's big
sections (`lift`) and quieter sections (`base`), as cut by dsp/structure.py. The
same code runs on your mix and on every reference.

- layer_presence  % of the time each element is playing in that tier
- layer_level     how loud each element is against the mix in that tier (dB)
- layer_width     stereo width of the main elements in that tier (dB)
- hat_rate        hi-hat range hits per second, away from the kick and snare
- perc_rate       snare, clap and percussion range hits per second
- harm_density    roughly how many different notes ring at once in the harmonic layers
- harm_register   how much harmonic-layer energy sits in each register (dB)
- arr_lift        how much bigger the big sections are than the quiet ones
- arr_layers      average number of elements playing in that tier
- arr_growth      how much the last big section outgrows the first
- arr_events      how often elements enter or leave, per minute
- arr_drops       how many times the song drops down after its first big section
- arr_first_lift  seconds until the first big section
- arr_tempo       the song's tempo, so hit rates can be compared per beat later

The element split comes from Demucs, so it is approximate: a bright synth pluck
can read as "guitar". Advice built on these must always be reference-relative,
which cancels some of that, and never stated as fact about what you recorded.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
from scipy.ndimage import maximum_filter1d, median_filter, minimum_filter1d
from scipy.signal import butter, sosfiltfilt

from mixlens.config import Config
from mixlens.dsp.structure import BASE, LIFT, estimate_tempo, fold_near, second_band_power, segment_song, tier_mask
from mixlens.io.loader import to_mono
from mixlens.types import FeatureRow

EPS = 1e-12
MIN_TIER_S = 10
MIN_LIFT_S = 4  # a quiet 8-second intro still counts when measuring the step up from it
SILENT_LEVEL_DB = -60.0

# element -> how far under the mix (dB) it can sit and still count as playing.
# Guitar and piano get a stricter bar: the 6-stem model bleeds more than the 4-stem one.
ACTIVE_DB = {"kick": -24.0, "bass": -24.0, "other": -22.0, "vocals": -24.0, "guitar": -20.0, "piano": -20.0}
WHOLE_STEMS = ("bass", "guitar", "piano", "other", "vocals")
WIDTH_ELEMENTS = ("drums", "other", "guitar", "vocals")
TIMELINE_ORDER = ("kick", "perc", "hats", "bass", "guitar", "piano", "other", "vocals")

KICK_HZ = (20, 150)
PERC_HZ = (200, 2500)   # below where hats have much energy, so a hat isn't counted as percussion
COINCIDENT_S = 0.03     # a top-end hit this close to a kick or snare is that drum's own click
MIN_STEM_REGION_HZ = 150.0
HATS_HZ = (7000, 16000)
REGISTERS = {"low-mid": (200, 500), "mid": (500, 2000), "upper": (2000, 6000), "air": (6000, 16000)}
ALL_HZ = (20, 20000)


@dataclass
class LayerAnalysis:
    rows: list[FeatureRow] = field(default_factory=list)
    timeline: dict = field(default_factory=dict)


def _db(x) -> np.ndarray:
    return 10.0 * np.log10(np.maximum(x, EPS))


def _band(mono: np.ndarray, sr: int, lo: float, hi: float) -> np.ndarray:
    return second_band_power(mono, sr, edges=(lo, hi))[:, 0]


def _hits(mono: np.ndarray, sr: int, lo: float, hi: float, floor_db: float, gate_db: float = 24.0) -> tuple[np.ndarray, np.ndarray]:
    """(times in s, peak dB) of distinct hits in a frequency range: a local peak that jumps
    at least 6 dB over the moment before it and carries on past a single click. The loudness
    gate is local, because one crash shouldn't erase the quiet hats playing around it."""
    hi = min(hi, sr / 2 * 0.99)
    y = sosfiltfilt(butter(4, [lo, hi], btype="bandpass", fs=sr, output="sos"), mono)
    hop = int(0.005 * sr)
    n = len(y) // hop
    if n < 20:
        return np.array([]), np.array([])
    env = _db((y[:n * hop].reshape(n, hop) ** 2).mean(axis=1))
    block = 400  # 2 seconds of envelope frames
    starts = np.arange(0, n, block)
    local = np.array([np.percentile(env[i:i + block], 98) for i in starts])
    gate = np.maximum(np.repeat(local, block)[:n] - gate_db, floor_db)
    peak_like = env >= maximum_filter1d(env, size=13)                          # highest within +-30 ms
    jump = env - minimum_filter1d(env, size=12, origin=5)                      # rise over the previous 60 ms
    sustains = env - np.append(env[1:], env[-1]) <= 18.0                        # vinyl crackle stops dead; a hat rings
    found = np.flatnonzero(peak_like & (jump >= 6.0) & (env >= gate) & sustains)
    return found * hop / sr, env[found]


def detect_hits(mono: np.ndarray, sr: int, lo: float, hi: float, floor_db: float, gate_db: float = 24.0) -> np.ndarray:
    return _hits(mono, sr, lo, hi, floor_db, gate_db)[0]


def _snare_like(drums: np.ndarray, sr: int, floor: float, beats_per_s: float) -> np.ndarray:
    """The kit's big mid-range hits. With no snare, a hat's own leakage is the loudest thing in
    this range, and it comes far more often than a snare could: those windows are dropped."""
    times = detect_hits(drums, sr, *PERC_HZ, floor, gate_db=12.0)
    if len(times) == 0:
        return times
    window = 4.0
    counts = np.bincount((times / window).astype(int))
    # Fold the pulse first: a typed 140 and an estimated 70 must judge "too fast for a snare" alike.
    busy = counts / (window * fold_near(beats_per_s * 60.0, 120.0) / 60.0) > 1.5
    return times[~busy[(times / window).astype(int)]]


def _away_from(times: np.ndarray, others: np.ndarray, gap_s: float = COINCIDENT_S) -> np.ndarray:
    """True for each of `times` with no hit of `others` within `gap_s`."""
    if len(times) == 0 or len(others) == 0:
        return np.ones(len(times), dtype=bool)
    others = np.sort(others)
    i = np.clip(np.searchsorted(others, times), 1, len(others) - 1)
    return np.minimum(np.abs(times - others[i]), np.abs(times - others[i - 1])) > gap_s


def harmonic_density(mono: np.ndarray, sr: int, n_sec: int) -> np.ndarray:
    """Effective number of pitch classes ringing, per second: 1 for a single note,
    higher for chords. Bright, harmonically rich sounds read high too, so this only
    means something against references measured the same way."""
    import librosa

    y = librosa.resample(mono.astype(np.float32), orig_sr=sr, target_sr=22050)
    y = librosa.effects.harmonic(y, margin=3.0)  # stabs and leftover drums otherwise read as many notes
    hop = 4096
    chroma = librosa.feature.chroma_cqt(y=y, sr=22050, hop_length=hop)
    seconds = np.floor(np.arange(chroma.shape[1]) * hop / 22050).astype(int)
    out = np.zeros(n_sec)
    for s in range(n_sec):
        frames = chroma[:, seconds == s]
        if frames.size == 0:
            continue
        p = frames.mean(axis=1) ** 2
        total = p.sum()
        if total > EPS:
            p = p / total
            out[s] = float(np.exp(-(p * np.log(p + EPS)).sum()))
    return out


def _second_side_mid(audio: np.ndarray, sr: int, n_sec: int) -> tuple[np.ndarray, np.ndarray]:
    if audio.ndim == 1 or audio.shape[0] < 2:
        mono = to_mono(audio)
        mid, side = mono, np.zeros_like(mono)
    else:
        mid, side = (audio[0] + audio[1]) / 2.0, (audio[0] - audio[1]) / 2.0
    grid = lambda x: (x[: n_sec * sr].reshape(n_sec, sr) ** 2).mean(axis=1)
    return grid(mid), grid(side)


def _hits_per_second(times: np.ndarray, n_sec: int) -> np.ndarray:
    if len(times) == 0:
        return np.zeros(n_sec)
    return np.bincount(np.minimum(times.astype(int), n_sec - 1), minlength=n_sec).astype(float)


def _smooth(active: np.ndarray) -> np.ndarray:
    return median_filter(active.astype(int), size=5, mode="nearest").astype(bool)


def extract_layers(
    mix: np.ndarray,
    stems: dict[str, np.ndarray],
    sr: int,
    cfg: Config,
    bpm: float | None = None,
    extra: dict[str, np.ndarray] | None = None,
) -> LayerAnalysis:
    """`stems` is the 4-stem split (vocals may be absent for instrumentals) and `extra`
    any further elements from the 6-stem split (guitar, piano)."""
    all_stems = {**stems, **(extra or {})}
    samples = min([mix.shape[-1]] + [v.shape[-1] for v in all_stems.values()])
    clean = lambda a: np.nan_to_num(a[..., :samples], nan=0.0, posinf=0.0, neginf=0.0)
    mix, all_stems = clean(mix), {k: clean(v) for k, v in all_stems.items()}
    mono = to_mono(mix)
    n_sec = len(mono) // sr
    if n_sec < 8 or "drums" not in all_stems:
        return LayerAnalysis()

    bpm = bpm if bpm and np.isfinite(bpm) and bpm > 0 else None
    tempo = bpm or estimate_tempo(mono, sr)
    beats_per_s = (tempo or 120.0) / 60.0

    mix_s = _band(mono, sr, *ALL_HZ)
    mix_db = _db(mix_s)
    audible = mix_db > np.percentile(mix_db, 95) - 45.0
    mix_rms_db = float(_db(np.mean(mono ** 2)))
    mix_td = (mono[: n_sec * sr].reshape(n_sec, sr) ** 2).mean(axis=1)

    monos = {k: to_mono(v) for k, v in all_stems.items()}
    drums = monos["drums"]

    power: dict[str, np.ndarray] = {
        "kick": _band(drums, sr, *KICK_HZ), "perc": _band(drums, sr, *PERC_HZ), "hats": _band(drums, sr, *HATS_HZ),
    }
    for name in WHOLE_STEMS:
        if name in monos:
            power[name] = _band(monos[name], sr, *ALL_HZ)

    floor = mix_rms_db - 50.0
    perc_times = detect_hits(drums, sr, *PERC_HZ, floor, gate_db=18.0)
    kick_times = detect_hits(drums, sr, *KICK_HZ, floor, gate_db=12.0)
    top_times, top_peaks = _hits(drums, sr, *HATS_HZ, floor)
    # Kicks and snares have bright clicks of their own. Only top-end hits away from them are
    # counted as hats. So hats on the beat go uncounted: straight 8ths read as about 1 hit
    # per beat and 16ths as about 3, while a kit with no hats reads zero.
    separate = _away_from(top_times, np.concatenate([_snare_like(drums, sr, floor, beats_per_s), kick_times]))
    hat_times, hat_peaks = top_times[separate], top_peaks[separate]
    hat_s, perc_s = _hits_per_second(hat_times, n_sec), _hits_per_second(perc_times, n_sec)

    # Hits decide whether hats and percussion are playing: their level is far below
    # the mix even when they're obvious. A real pattern repeats, so one stray hit doesn't count.
    active: dict[str, np.ndarray] = {
        "hats": _smooth(hat_s >= 1) & audible, "perc": _smooth(perc_s >= 1) & audible,
    }
    # Stems living above the bass are judged against the mix above the bass too, so raising
    # the kick doesn't make a synth "stop playing".
    upper_s = _band(mono, sr, MIN_STEM_REGION_HZ, 20000)
    upper = {k: _band(monos[k], sr, MIN_STEM_REGION_HZ, 20000) for k in ("guitar", "piano", "other", "vocals") if k in monos}
    for name in power:
        if name not in active:
            db = _db(upper[name]) - _db(upper_s) if name in upper else _db(power[name]) - mix_db
            active[name] = _smooth(db >= ACTIVE_DB[name]) & audible

    # One new element counts about as much as a dB of level when deciding which sections are big.
    size = np.sum([active[k] for k in active], axis=0).astype(float) + 0.1 * (hat_s + perc_s)
    segments = segment_song(mono, sr, bpm, cfg.get("layers.lift_margin_db", 2.0), extra_score=size)

    density = harmonic_density(monos["other"], sr, n_sec) if "other" in monos else None
    registers = {k: _band(monos["other"], sr, *hz) for k, hz in REGISTERS.items()} if "other" in monos else {}
    side_mid = {k: _second_side_mid(all_stems[k], sr, n_sec) for k in WIDTH_ELEMENTS if k in all_stems}
    mix_mid, mix_side = _second_side_mid(mix, sr, n_sec)
    mix_hf = _band(mono, sr, 4000, 20000)

    rows: list[FeatureRow] = []
    tier_stats: dict[str, dict] = {}
    layers_now = np.sum([active[k] for k in active], axis=0)
    for tier in (LIFT, BASE):
        mask = tier_mask(segments, tier, n_sec)
        if mask.sum() < MIN_LIFT_S:
            continue
        mix_tier = mix_s[mask].mean()
        tier_stats[tier] = {
            "mask": mask,
            "loud": float(_db(mix_tier)),
            "bright": float(_db(mix_hf[mask].mean()) - _db(mix_tier)),
            "width": float(max(_db(mix_side[mask].mean()) - _db(mix_mid[mask].mean()), SILENT_LEVEL_DB)),
            "layers": float(layers_now[mask].mean()),
        }
        if mask.sum() < MIN_TIER_S:
            continue  # too short to describe, but long enough to say how big the step up is
        upper_tier = upper_s[mask].mean()
        hat_in_tier = hat_peaks[mask[np.minimum(hat_times.astype(int), n_sec - 1)]] if len(hat_times) else np.array([])
        for name, p in power.items():
            rows.append(FeatureRow("layer_presence", float(100.0 * active[name][mask].mean()), f"{name}|{tier}"))
            if name == "hats":  # level of the hits themselves: a riser in the drum stem shouldn't count
                level = float(np.median(hat_in_tier) - _db(mix_td[mask].mean())) if len(hat_in_tier) else SILENT_LEVEL_DB
                rows.append(FeatureRow("layer_level", float(max(level, SILENT_LEVEL_DB)), f"{name}|{tier}"))
            else:
                rows.append(FeatureRow("layer_level", float(max(_db(p[mask].mean() / max(mix_tier, EPS)), SILENT_LEVEL_DB)), f"{name}|{tier}"))
        for name, (m, s) in side_mid.items():
            if _db(m[mask].mean() + s[mask].mean()) > mix_rms_db - 40.0:  # width of a near-silent stem is noise
                rows.append(FeatureRow("layer_width", float(max(_db(s[mask].mean()) - _db(m[mask].mean()), SILENT_LEVEL_DB)), f"{name}|{tier}"))
        seconds = float(mask.sum())
        rows.append(FeatureRow("hat_rate", float(hat_s[mask].sum() / seconds), tier))
        rows.append(FeatureRow("perc_rate", float(perc_s[mask].sum() / seconds), tier))
        if density is not None:
            playing = mask & active.get("other", mask)
            if playing.sum() >= 4:
                rows.append(FeatureRow("harm_density", float(np.median(density[playing])), tier))
            for reg, p in registers.items():
                rows.append(FeatureRow("harm_register", float(max(_db(p[mask].mean() / max(upper_tier, EPS)), SILENT_LEVEL_DB)), f"{reg}|{tier}"))
        rows.append(FeatureRow("arr_layers", float(layers_now[mask].mean()), tier))

    lift_tier, base_tier = tier_stats.get(LIFT), tier_stats.get(BASE)
    if lift_tier is not None:
        share = 100.0 * lift_tier["mask"].sum() / max(int(audible.sum()), 1)
        rows.append(FeatureRow("arr_lift_share", float(min(share, 100.0))))
        # With no quieter sections at all, the song simply doesn't lift: that's a real zero.
        for key in ("loud", "bright", "width", "layers"):
            rows.append(FeatureRow("arr_lift", lift_tier[key] - base_tier[key] if base_tier else 0.0, key))
        rows += _growth(segments, mix_s, active, n_sec)
        rows += _form(segments)
    changes = sum(int(np.abs(np.diff(active[k].astype(int))).sum()) for k in active)
    rows.append(FeatureRow("arr_events", float(changes / max(n_sec / 60.0, 0.1))))
    if tempo:
        rows.append(FeatureRow("arr_tempo", float(tempo)))

    return LayerAnalysis(rows, _timeline(segments, power, active, mix_s, hat_s, density, tempo, n_sec))


def _growth(segments, mix_s, active, n_sec) -> list[FeatureRow]:
    """First big section against the last: does the song keep building?"""
    lifts = [s for s in segments if s.tier == LIFT and s.duration >= 6]
    if len(lifts) < 2:
        return []
    first, last = lifts[0], lifts[-1]
    slice_of = lambda s: slice(int(s.start), min(int(np.ceil(s.end)), n_sec))
    count = lambda s: float(np.sum([active[k][slice_of(s)].mean() for k in active]))
    return [
        FeatureRow("arr_growth", float(_db(mix_s[slice_of(last)].mean()) - _db(mix_s[slice_of(first)].mean())), "loud"),
        FeatureRow("arr_growth", count(last) - count(first), "layers"),
    ]


def _form(segments) -> list[FeatureRow]:
    """When the first big section lands, and how often the song drops back down after it."""
    first = next(s for s in segments if s.tier == LIFT)
    runs: list[tuple[str, float]] = []
    for s in segments:
        if s.start < first.start:
            continue
        tier = BASE if s.tier != LIFT else LIFT
        if runs and runs[-1][0] == tier:
            runs[-1] = (tier, runs[-1][1] + s.duration)
        else:
            runs.append((tier, s.duration))
    if runs and runs[-1][0] == BASE:
        runs.pop()  # an outro isn't a drop: nothing comes back after it
    drops = sum(1 for tier, length in runs if tier == BASE and length >= 4)
    return [FeatureRow("arr_drops", float(drops)), FeatureRow("arr_first_lift", float(first.start))]


def _timeline(segments, power, active, mix_s, hat_s, density, tempo, n_sec) -> dict:
    """What the arrangement views need, small enough to keep per song: element levels
    every two seconds plus one summary per section."""
    song = max(float(np.percentile(mix_s, 95)), EPS)
    levels: dict[str, list[float]] = {}
    for name in TIMELINE_ORDER:
        if name in power:
            pairs = power[name][: n_sec // 2 * 2].reshape(-1, 2).mean(axis=1)
            levels[name] = [round(float(max(_db(v / song), -60.0)), 1) for v in pairs]
    sections = []
    beats_per_s = (tempo or 120.0) / 60.0
    for s in segments:
        a, b = int(s.start), min(int(np.ceil(s.end)), n_sec)
        if b <= a:
            continue
        sections.append({
            "start": round(s.start, 2), "end": round(min(s.end, float(n_sec)), 2), "tier": s.tier,
            "level": round(float(_db(mix_s[a:b].mean() / song)), 1),
            "playing": {k: round(float(v[a:b].mean()), 2) for k, v in active.items()},
            "hats_per_beat": round(float(hat_s[a:b].mean() / beats_per_s), 2),
            "harm_density": round(float(np.median(density[a:b])), 2) if density is not None else None,
        })
    return {"hop_s": 2.0, "tempo": round(float(tempo), 1) if tempo else None, "n_sec": n_sec, "levels": levels, "sections": sections}
