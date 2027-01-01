"""Find the group bounces in a folder, check they belong together, and work out the reverb.

Files follow the repo's `{song}__{version}__{name}.wav` naming, or are just `{name}.wav`.
`dry` (aux returns muted) and `full` (returns on) are the whole mix; `verb` is optional; every
other name is an instrument group, read from the files rather than a fixed list, apart from background
sounds (`background`, `misc`, `noise`), which count towards `dry` but aren't judged.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from itertools import combinations
from pathlib import Path

import numpy as np
import soundfile as sf
from scipy.signal import correlate

from mixlens.config import Config
from mixlens.io.loader import load_wav
from mixlens.stems.background import is_background, unexplained_db
from mixlens.stems.ducking import recover
from mixlens.stems.levels import compare, louder_than_mix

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
    background: np.ndarray | None = None            # white noise, one-off sounds: in `dry`, but not among the parts
    background_names: list[str] = field(default_factory=list)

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


def load_group_set(folder: str | Path, cfg: Config, version: str | None = None, bar_s: float | None = None, first_bar: int = 1) -> GroupSet:
    """Load and check one version's bounces from disk. With the tempo (`bar_s`), problems are located by bar."""
    files, song, version = find_group_files(folder, version)
    if DRY not in files:
        raise FileNotFoundError("No `dry` bounce: bounce everything playing with the reverb and delay returns muted, "
                                "and name it `dry` (or `{song}__{version}__dry.wav`).")
    rates = {name: sf.info(str(p)).samplerate for name, p in files.items()}
    if len(set(rates.values())) > 1:
        listed = ", ".join(f"`{n}` {r} Hz" for n, r in sorted(rates.items()))
        raise ValueError(f"The bounces use different sample rates ({listed}). Bounce them all at the same rate.")
    audio = {name: load_wav(p, target_sr=cfg.sample_rate)[0] for name, p in files.items()}
    gs = check_group_set(audio, cfg.sample_rate, cfg, bar_s, first_bar)
    gs.song, gs.version = song, version
    return gs


def _stereo(a: np.ndarray) -> np.ndarray:
    return np.repeat(a, 2, axis=0) if a.shape[0] == 1 else a[:2]


def _fit(a: np.ndarray, n: int) -> np.ndarray:
    """Cut or pad with silence at the end to `n` samples."""
    return a[:, :n] if a.shape[-1] >= n else np.pad(a, ((0, 0), (0, n - a.shape[-1])))


def _song_end(audio: dict[str, np.ndarray], sr: int, under_db: float) -> int:
    """The sample where the song is over: the last half second any file is within `under_db` of `dry`'s loud parts.
    A bounce that runs on past it only holds plugin hiss, which would be judged like music."""
    step = sr // 2
    level = {k: np.array([db(v[:, i: i + step]) for i in range(0, v.shape[-1], step)]) for k, v in audio.items()}
    playing = np.flatnonzero(np.max(list(level.values()), axis=0) > np.percentile(level[DRY], 90) - under_db)
    n = audio[DRY].shape[-1]
    return min(n, (int(playing[-1]) + 1) * step) if len(playing) else n


def _length(seconds: float) -> str:
    return f"{seconds:.1f} s" if seconds >= 0.95 else f"{seconds * 1000:.0f} ms"


def _start_in(part: np.ndarray, whole: np.ndarray, sr: int, min_gain: float) -> float | None:
    """Seconds into `whole` where `part` begins, by matching the audio itself, as `dry` contains every
    group. None when there's no clear match (the group isn't in there, or sounds different in it): lined up
    right, it's in `dry` at about its own volume, while a chance match only explains a sliver of it."""
    step = max(1, sr // 11025)
    a, b = (x[:, : x.shape[-1] // step * step].mean(axis=0).reshape(-1, step).mean(axis=1) for x in (whole, part))
    c = np.abs(correlate(a, b, mode="full", method="fft"))
    i = int(np.argmax(c))
    clear = c[i] > 8.0 * np.sqrt(np.mean(c ** 2)) and c[i] >= min_gain * float(np.dot(b, b))
    return (i - (len(b) - 1)) * step / sr if clear else None


def _copies(groups: dict[str, np.ndarray], same_db: float) -> list[tuple[str, str]]:
    """Pairs of files holding the same audio, which is what a wrong selection in Logic gives."""
    return [(a, b) for a, b in combinations(groups, 2)
            if db(groups[a]) > -90.0 and db(groups[a] - groups[b]) - db(groups[a]) < same_db]


def _wrong_files(groups: dict[str, np.ndarray], dry: np.ndarray, sr: int, cfg: Config) -> str:
    """The bounces that can't be right whatever else is going on, all at once so they can be redone in one go."""
    found = [f"`{a}` and `{b}` are the same audio, so one of them was bounced from the wrong tracks."
             for a, b in _copies(groups, cfg.get("stuck.same_file_db", -60.0))]
    found += [f"`{k}` is much louder in its own file than in `dry` (at least {by:.0f} dB), so it was probably bounced without its fader, "
              "volume automation or plugins, or with Normalize on." for k, by in louder_than_mix(groups, dry, sr, cfg).items()]
    return " ".join(found)


def check_group_set(audio: dict[str, np.ndarray], sr: int, cfg: Config, bar_s: float | None = None, first_bar: int = 1) -> GroupSet:
    """The safety checks, on audio already loaded: lengths and start, the sum check, the reverb."""
    audio = {k: _stereo(v.astype(np.float32)) for k, v in audio.items()}
    groups = {k: v for k, v in audio.items() if k not in (DRY, FULL, VERB)}
    behind = [k for k in groups if is_background(k, cfg)]
    if len(behind) == len(groups):
        raise ValueError("Only the whole mix is here. Bounce at least two instrument groups (kick, drums, bass, synths, "
                         "guitars, vocals, ...) alongside `dry`.")
    # Logic's Bounce and Export end files at different points, so everything is padded or trimmed to where
    # both `dry` and the longest group still run. Whether they start together is settled by the sum below.
    as_bounced, n = audio, min(audio[DRY].shape[-1], max(v.shape[-1] for v in groups.values()))
    audio = {k: _fit(v, n) for k, v in audio.items()}
    notes: list[str] = []
    end = _song_end({k: v for k, v in audio.items() if k not in (FULL, VERB)}, sr, cfg.get("stuck.song_end_db", 35.0))
    if n - end > 5 * sr:
        at = f"in bar {first_bar + int((end - 1) / sr / bar_s)}" if bar_s else f"at {end // sr // 60}:{end // sr % 60:02d}"
        notes.append(f"The song ends {at}, so the near-silence after it isn't judged. Move Logic's end marker there and it'll bounce faster too.")
        audio = {k: v[:, :end] for k, v in audio.items()}
    dry = audio[DRY]
    groups = {k: audio[k] for k in groups}

    warn, stop = cfg.get("stuck.sum_warn_db", -30.0), cfg.get("stuck.sum_stop_db", -15.0)

    def leftover(parts: dict[str, np.ndarray]) -> tuple[np.ndarray, float]:
        """What `dry` has that the parts don't, and its level. Background noise that isn't the same twice is fine."""
        left = dry - sum(parts.values())
        level = db(left) - db(dry)
        if behind and level > warn:
            noise = sum(parts[k] for k in behind)
            level = min(level, max(unexplained_db(left + noise, noise, dry, sr, cfg), -240.0))
        return left, level

    residual, rel = leftover(groups)
    if rel > stop:   # if a different start point explains it, say which bounce and by how much
        off = {k: s for k in groups if abs(s := _start_in(as_bounced[k], as_bounced[DRY], sr, cfg.get("stuck.start_min_gain", 0.5)) or 0.0) > 0.01}
        if off:
            raise ValueError("These bounces don't start at the same point as `dry`: "
                             + ", ".join(f"`{k}` starts {_length(abs(s))} {'later' if s > 0 else 'earlier'}" for k, s in off.items())
                             + ". Bounce everything from bar 1, not from where the part comes in. Different end points are fine.")
    if rel > warn:   # ducking lost by soloing? Use it only if it explains the mismatch, not just some of it
        window = cfg.get("stuck.duck_window_ms", 9.0)
        ducked, most = recover(groups, dry, sr, window)
        left, after = leftover(ducked)
        if behind and after > warn:   # noise that differs in every bounce can't be matched, so leave it as it is
            ducked, most = recover({k: v for k, v in groups.items() if k not in behind}, dry, sr, window)
            ducked |= {k: groups[k] for k in behind}
            left, after = leftover(ducked)
        if after <= warn and after <= rel - cfg.get("stuck.duck_min_better_db", 6.0):
            down = sorted((k for k in most if most[k] >= 1.5), key=lambda k: -most[k])
            notes.append("Some parts are quieter in `dry` than when bounced alone, which is what ducking does"
                         + (": " + ", ".join(f"{k} by up to {min(most[k], 40):.0f} dB" for k in down) if down else "")
                         + ". MixLens worked out that volume change from `dry` and put it back, so these results include it.")
            groups, residual, rel = ducked, left, after
    # judged on everything left over, or background noise at the wrong volume would excuse itself
    if db(residual) - db(dry) > stop and (wrong := _wrong_files(groups, dry, sr, cfg)):
        raise ValueError(f"{wrong} Bounce what's wrong again, then try again.")
    by_level = False
    if rel > warn:   # parts that play differently on every bounce can't cancel out, so compare how loud they are
        lv = compare(groups, dry, sr, cfg, bar_s, first_bar)
        if lv.missing and rel > stop:
            raise ValueError(f"A part is missing from your files. `dry` has {lv.missing}, that's in none of them. In Logic, play "
                             "that spot and look for a track that isn't in any of the stacks or tracks you exported. Bounce it as its own file, "
                             "or add it to the group it belongs in. If you muted it on purpose, bounce `dry` again without it.")
        by_level = bool(lv.varying) and not lv.missing and lv.off_db <= cfg.get("stuck.level_stop_db", -10.0)
        if by_level:
            who = " and ".join([", ".join(lv.varying[:-1]), lv.varying[-1]] if len(lv.varying) > 1 else lv.varying)
            notes.append(f"{who[:1].upper() + who[1:]} {'play' if len(lv.varying) > 1 else 'plays'} a little differently on every bounce, "
                         "which chorus, detune and some synths do. MixLens compared levels instead, "
                         + ("and they match." if lv.off_db <= cfg.get("stuck.level_warn_db", -15.0) else
                            "and they're close but not exact, so a quiet part may be missing."))
            rel = lv.off_db
    if rel > warn and not by_level:
        where = _loudest_zone(residual, sr, cfg)
        causes = ("a group is missing (every part playing in `dry` needs to be in exactly one file, with white noise and one-off sounds in `background`), "
                  "the master chain or Ozone was left on for some bounces, a bus compressor reacts differently to one "
                  "group than to the whole mix, or ducking that is more than a plain volume change (a ducked EQ or multiband) didn't trigger while a group was soloed")
        msg = (f"The groups don't add up to `dry`: what's left over is {rel:.0f} dB against the mix"
               + (f", mostly in the {where}" if where else "") + f". Likely causes: {causes}.")
        if rel > stop:
            if lv.varying and len(lv.varying) < len(groups):
                raise ValueError(f"The groups don't add up to `dry`: what's left over is {rel:.0f} dB against the mix. The files that don't match it are "
                                 + ", ".join(f"`{k}`" for k in lv.varying) + "; the rest are fine. Bounce those again the same way as the rest: same plugins, "
                                 "faders and automation, with the master chain off. If you changed the mix since bouncing `dry`, bounce `dry` again too.")
            raise ValueError(msg + " Fix the bounces and try again.")
        notes.append(msg + " Results may be off by about that much.")

    verb = audio.get(VERB)
    if verb is None and FULL in audio and by_level:
        notes.append("The reverb isn't part of these results: with parts that change on every bounce, `full` minus `dry` isn't only "
                     "reverb. To include it, bounce just the reverb and delay returns as `verb`.")
    elif verb is None and FULL in audio:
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
    parts = {k: v for k, v in groups.items() if k not in behind}
    background = None
    if behind:   # as it plays in `dry`, which is the real one if it differs in every bounce
        background = dry - sum(parts.values()) if rel <= warn and not by_level else sum(groups[k] for k in behind)
    return GroupSet(sr=sr, groups=parts, dry=dry, verb=verb, notes=notes, residual_db=rel, background=background, background_names=behind)


def _loudest_zone(residual: np.ndarray, sr: int, cfg: Config) -> str:
    """The zone holding most of what's left over, as a hint to which group is missing."""
    power = np.abs(np.fft.rfft(residual.mean(axis=0))) ** 2
    freqs = np.fft.rfftfreq(residual.shape[-1], 1.0 / sr)
    zones = cfg.get("stuck.zones", [])
    if not zones:
        return ""
    z = max(zones, key=lambda z: power[(freqs >= z["low"]) & (freqs < z["high"])].sum())
    return f"{z['name']} range ({z['low']}-{z['high']} Hz)"
