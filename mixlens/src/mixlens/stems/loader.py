"""Find the group bounces in a folder, check they belong together, and work out the reverb.

Files follow the repo's `{song}__{version}__{name}.wav` naming, or are just `{name}.wav`.
`dry` (aux returns muted) and `full` (returns on) are the whole mix; `verb` is optional; every
other name is an instrument group, read from the files rather than a fixed list.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import soundfile as sf
from scipy.signal import correlate

from mixlens.config import Config
from mixlens.io.loader import load_wav
from mixlens.stems.ducking import recover

DRY, FULL, VERB = "dry", "full", "verb"
REVERB = "reverb"                                   # the reverb's name among the parts
SONG_STEMS = {"mix", "inst", "vox_dry", "vox_wet"}  # the regular analysis stems, not groups
NAME_RE = re.compile(r"^(?:(?P<song>.+?)__(?P<version>.+?)__)?(?P<name>[^_][^/]*?)\.wav$", re.IGNORECASE)


@dataclass
class GroupSet:
    sr: int
    groups: dict[str, np.ndarray]                   # name -> (channels, samples)
    dry: np.ndarray
    verb: np.ndarray | None                         # None when no reverb was found
    song: str = ""
    version: str = ""
    notes: list[str] = field(default_factory=list)  # warnings worth showing with the results
    residual_db: float = -240.0                     # dry - sum(groups), against dry

    @property
    def parts(self) -> dict[str, np.ndarray]:
        """Everything that adds up to the full mix: the groups, then the reverb."""
        return {**self.groups, **({REVERB: self.verb} if self.verb is not None else {})}

    @property
    def seconds(self) -> float:
        return self.dry.shape[-1] / self.sr


def db(x: np.ndarray) -> float:
    return float(10.0 * np.log10(np.mean(np.square(x, dtype=np.float64)) + 1e-24)) if x.size else -240.0


def scan_folder(folder: str | Path) -> tuple[dict[str, dict[str, Path]], dict[str, str]]:
    """({version: {name: path}}, {version: song}) for every group bounce in a folder."""
    found: dict[str, dict[str, Path]] = {}
    songs: dict[str, str] = {}
    for p in sorted(p for p in Path(folder).iterdir() if p.suffix.lower() == ".wav"):
        m = NAME_RE.match(p.name)
        if not m or m["name"].lower() in SONG_STEMS:
            continue
        ver = m["version"] or ""
        found.setdefault(ver, {})[m["name"].lower()] = p
        songs[ver] = m["song"] or ""
    return found, songs


def find_group_files(folder: str | Path, version: str | None = None) -> tuple[dict[str, Path], str, str]:
    """{name: path} for one version's bounces, plus its song and version names from the files."""
    found, songs = scan_folder(folder) if Path(folder).is_dir() else ({}, {})
    if not found:
        raise FileNotFoundError(f"No group bounces (.wav) in {folder}.")
    if version is None:
        if len(found) > 1:
            raise ValueError(f"{folder} holds more than one version ({', '.join(sorted(v or '(no version)' for v in found))}): "
                             "pick one with --version.")
        version = next(iter(found))
    if version not in found:
        raise FileNotFoundError(f"No bounces for version '{version}' in {folder}.")
    return found[version], songs[version], version


def load_group_set(folder: str | Path, cfg: Config, version: str | None = None) -> GroupSet:
    """Load and check one version's bounces from disk."""
    files, song, version = find_group_files(folder, version)
    if DRY not in files:
        raise FileNotFoundError("No `dry` bounce: bounce everything playing with the reverb and delay returns muted, "
                                "and name it `dry` (or `{song}__{version}__dry.wav`).")
    rates = {name: sf.info(str(p)).samplerate for name, p in files.items()}
    if len(set(rates.values())) > 1:
        listed = ", ".join(f"`{n}` {r} Hz" for n, r in sorted(rates.items()))
        raise ValueError(f"The bounces use different sample rates ({listed}). Bounce them all at the same rate.")
    audio = {name: load_wav(p, target_sr=cfg.sample_rate)[0] for name, p in files.items()}
    gs = check_group_set(audio, cfg.sample_rate, cfg)
    gs.song, gs.version = song, version
    return gs


def _stereo(a: np.ndarray) -> np.ndarray:
    return np.repeat(a, 2, axis=0) if a.shape[0] == 1 else a[:2]


def _fit(a: np.ndarray, n: int) -> np.ndarray:
    """Cut or pad with silence at the end to `n` samples."""
    return a[:, :n] if a.shape[-1] >= n else np.pad(a, ((0, 0), (0, n - a.shape[-1])))


def _start_in(part: np.ndarray, whole: np.ndarray, sr: int) -> float | None:
    """Seconds into `whole` where `part` begins, by matching the audio itself, as `dry` contains every
    group. None when there's no clear match (the group isn't in there, or sounds different in it)."""
    step = max(1, sr // 11025)
    a, b = (x[:, : x.shape[-1] // step * step].mean(axis=0).reshape(-1, step).mean(axis=1) for x in (whole, part))
    c = np.abs(correlate(a, b, mode="full", method="fft"))
    i = int(np.argmax(c))
    return (i - (len(b) - 1)) * step / sr if c[i] > 8.0 * np.sqrt(np.mean(c ** 2)) else None


def check_group_set(audio: dict[str, np.ndarray], sr: int, cfg: Config) -> GroupSet:
    """The safety checks, on audio already loaded: lengths and start, the sum check, the reverb."""
    audio = {k: _stereo(v.astype(np.float32)) for k, v in audio.items()}
    groups = {k: v for k, v in audio.items() if k not in (DRY, FULL, VERB)}
    if not groups:
        raise ValueError("Only the whole mix is here. Bounce at least two instrument groups (kick, drums, bass, synths, "
                         "guitars, vocals, ...) alongside `dry`.")
    # Logic's Bounce and Export end files at different points, so everything is padded or trimmed to where
    # both `dry` and the longest group still run. Whether they start together is settled by the sum below.
    as_bounced, n = audio, min(audio[DRY].shape[-1], max(v.shape[-1] for v in groups.values()))
    audio = {k: _fit(v, n) for k, v in audio.items()}
    dry = audio[DRY]
    groups = {k: audio[k] for k in groups}
    notes: list[str] = []

    residual = dry - sum(groups.values())
    rel = db(residual) - db(dry)
    warn, stop = cfg.get("stuck.sum_warn_db", -30.0), cfg.get("stuck.sum_stop_db", -15.0)
    if rel > stop:   # if a different start point explains it, say which bounce and by how much
        off = {k: s for k in groups if abs(s := _start_in(as_bounced[k], as_bounced[DRY], sr) or 0.0) > 0.01}
        if off:
            raise ValueError("These bounces don't start at the same point as `dry`: "
                             + ", ".join(f"`{k}` starts {abs(s):.1f} s {'later' if s > 0 else 'earlier'}" for k, s in off.items())
                             + ". Bounce everything from bar 1, not from where the part comes in. Different end points are fine.")
    if rel > warn:   # ducking lost by soloing? Use it only if it explains the mismatch, not just some of it
        ducked, most = recover(groups, dry, sr, cfg.get("stuck.duck_window_ms", 9.0))
        left = dry - sum(ducked.values())
        after = db(left) - db(dry)
        if after <= warn and after <= rel - cfg.get("stuck.duck_min_better_db", 6.0):
            down = sorted((k for k in most if most[k] >= 1.5), key=lambda k: -most[k])
            notes.append("Some parts are quieter in `dry` than when bounced alone, which is what ducking does"
                         + (": " + ", ".join(f"{k} by up to {min(most[k], 40):.0f} dB" for k in down) if down else "")
                         + ". MixLens worked out that volume change from `dry` and put it back, so these results include it.")
            groups, residual, rel = ducked, left, after
    if rel > warn:
        where = _loudest_zone(residual, sr, cfg)
        causes = ("a group is missing (every part playing in `dry` needs to be in exactly one group file), "
                  "the master chain or Ozone was left on for some bounces, a bus compressor reacts differently to one "
                  "group than to the whole mix, or ducking that is more than a plain volume change (a ducked EQ or multiband) didn't trigger while a group was soloed")
        msg = (f"The groups don't add up to `dry`: what's left over is {rel:.0f} dB against the mix"
               + (f", mostly in the {where}" if where else "") + f". Likely causes: {causes}.")
        if rel > stop:
            raise ValueError(msg + " Fix the bounces and try again.")
        notes.append(msg + " Results may be off by about that much.")

    verb = audio.get(VERB)
    if verb is None and FULL in audio:
        verb = audio[FULL] - dry
    if verb is not None:
        ref = audio[FULL] if FULL in audio else dry + verb
        if FULL in audio and VERB not in audio and db(verb) > db(dry) - 3.0:
            raise ValueError("`full` minus `dry` is nearly as loud as the mix itself, so they don't line up or aren't "
                             "the same mix. Bounce both over the same range, with only the reverb and delay returns muted for `dry`.")
        if db(verb) - db(ref) < cfg.get("stuck.no_reverb_db", -40.0):
            notes.append("No reverb found: `full` and `dry` are the same, so the reverb isn't part of these results.")
            verb = None
    elif FULL not in audio:
        notes.append("No `full` bounce, so the reverb and delay returns aren't part of these results.")
    return GroupSet(sr=sr, groups=groups, dry=dry, verb=verb, notes=notes, residual_db=rel)


def _loudest_zone(residual: np.ndarray, sr: int, cfg: Config) -> str:
    """The zone holding most of what's left over, as a hint to which group is missing."""
    power = np.abs(np.fft.rfft(residual.mean(axis=0))) ** 2
    freqs = np.fft.rfftfreq(residual.shape[-1], 1.0 / sr)
    zones = cfg.get("stuck.zones", [])
    if not zones:
        return ""
    z = max(zones, key=lambda z: power[(freqs >= z["low"]) & (freqs < z["high"])].sum())
    return f"{z['name']} range ({z['low']}-{z['high']} Hz)"
