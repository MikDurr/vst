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

from mixlens.config import Config
from mixlens.io.loader import STARTS_MATCH_S, check_alignment, load_wav, stem_start_in_mix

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


def find_group_files(folder: str | Path, version: str | None = None) -> tuple[dict[str, Path], str, str]:
    """{name: path} for one version's bounces, plus its song and version names from the files."""
    folder = Path(folder)
    found: dict[str, dict[str, Path]] = {}
    songs: dict[str, str] = {}
    for p in sorted(folder.glob("*.wav")):
        m = NAME_RE.match(p.name)
        if not m or m["name"].lower() in SONG_STEMS:
            continue
        ver = m["version"] or ""
        found.setdefault(ver, {})[m["name"].lower()] = p
        songs[ver] = m["song"] or ""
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


def check_group_set(audio: dict[str, np.ndarray], sr: int, cfg: Config) -> GroupSet:
    """The safety checks, on audio already loaded: lengths and start, the sum check, the reverb."""
    audio = {k: _stereo(v.astype(np.float32)) for k, v in audio.items()}
    groups = {k: v for k, v in audio.items() if k not in (DRY, FULL, VERB)}
    if not groups:
        raise ValueError("Only the whole mix is here. Bounce at least two instrument groups (kick, drums, bass, synths, "
                         "guitars, vocals, ...) alongside `dry`.")
    n, tol = audio[DRY].shape[-1], int(0.01 * sr)
    for k in (FULL, VERB):   # a reverb tail past the end of `dry` is fine: nothing in `dry` plays against it
        if k in audio and audio[k].shape[-1] > n + tol:
            start = stem_start_in_mix(audio[k], audio[DRY], sr)
            if start is not None and abs(start) <= STARTS_MATCH_S:
                audio[k] = audio[k][:, :n]
    audio = check_alignment(audio, tolerance_samples=tol, sr=sr, base=DRY)
    dry = audio[DRY]
    groups = {k: audio[k] for k in groups}
    notes: list[str] = []

    residual = dry - sum(groups.values())
    rel = db(residual) - db(dry)
    warn, stop = cfg.get("stuck.sum_warn_db", -30.0), cfg.get("stuck.sum_stop_db", -15.0)
    if rel > stop or rel > warn:
        where = _loudest_zone(residual, sr, cfg)
        causes = ("a group is missing (every part playing in `dry` needs to be in exactly one group file), "
                  "the master chain or Ozone was left on for some bounces, a bus compressor reacts differently to one "
                  "group than to the whole mix, or sidechain ducking didn't trigger while a group was soloed")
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
