"""How well a set of your songs hang together: what should match across a project
(loudness, tone, width, vocal treatment, balance) and what should differ so the songs
don't blur into one (tempo, energy shape, instrumentation, groove, harmony).

"How different is different" comes from your reference bank: each measurement is scaled
by how much it varies across the references, so 2 dB means a lot for loudness and very
little for vocal reverb. Two of your songs count as 'too alike' when they're far closer
than two typical references are to each other.
"""
from __future__ import annotations

import warnings
from dataclasses import dataclass, field
from itertools import combinations

import numpy as np
import pandas as pd

MATCH, DIFFER = "match", "differ"
CONSISTENT, STANDS_OUT, SPREAD, NOT_COMPARED = "consistent", "stands out", "spread out", "not compared"
VARIED, ALIKE = "varied", "alike"

# A mix this quiet with this much headroom hasn't been through a limiter yet.
UNMASTERED_LUFS, UNMASTERED_PLR = -12.0, 12.0
LIMITED_SHARE = 0.02   # peaks on a ceiling this often means a limiter is on it (raw mixes sit under 1%)
MASTER_ASPECTS = {"loudness", "squash"}

LIFT_ELEMENTS = ("bass", "guitar", "hats", "kick", "other", "perc", "piano", "vocals")
REGISTERS = ("low-mid", "mid", "upper", "air")


@dataclass(frozen=True)
class Aspect:
    key: str
    title: str
    kind: str                      # MATCH or DIFFER
    components: tuple              # ((feature, band) or derived name, floor), ...
    unit: str = "dB"
    more: str = ""                 # how a higher value reads, e.g. "louder"
    less: str = ""
    fix: str = ""                  # what to do about a song that stands out (MATCH only)


ASPECTS: tuple[Aspect, ...] = (
    Aspect("loudness", "Loudness", MATCH, ((("lufs_i", ""), 1.0),), "LU", "louder", "quieter",
           "Match the limiter's output so the songs play back at the same level."),
    Aspect("squash", "How squashed", MATCH, ((("plr", ""), 1.0),), "dB", "more open (less limited)", "more squashed",
           "Bring the limiting and bus compression in line with the other songs."),
    Aspect("low_end", "Low end", MATCH, (("low_end", 1.5),), "dB", "heavier in the low end", "lighter in the low end",
           "A low shelf on the master, or the kick and bass levels, will bring it in line."),
    Aspect("top_end", "Top end", MATCH, (("top_end", 1.5),), "dB", "brighter", "darker",
           "A high shelf on the master (above about 6 kHz) will bring it in line."),
    Aspect("presence", "Upper mids", MATCH, ((("presence_ratio", ""), 1.5),), "dB", "more forward in the upper mids",
           "softer in the upper mids", "A broad EQ move around 4-8 kHz on the master will bring it in line."),
    Aspect("width", "Stereo width", MATCH, (("width", 1.5),), "dB", "wider", "narrower",
           "Adjust the widest layers (pads, synths, backing vocals), or the master's stereo width."),
    Aspect("vocal_level", "Vocal level", MATCH, ((("vir_med", ""), 1.0),), "LU", "louder in the vocal", "lower in the vocal",
           "Ride the lead vocal fader or bus to sit like the other songs."),
    Aspect("vocal_space", "Vocal reverb", MATCH, ((("vox_tail_level", ""), 2.5),), "dB", "wetter on the vocal", "drier on the vocal",
           "Set the vocal reverb and delay returns to match the other songs."),
    Aspect("kick_bass", "Kick versus bass", MATCH, ((("kick_bass_ratio", ""), 3.0),), "dB", "more kick-led in the low end",
           "more bass-led in the low end", "Rebalance kick against bass below 100 Hz."),
    Aspect("drums", "Drum level", MATCH, ((("stem_level", "drums"), 2.0),), "dB", "louder in the drums", "quieter in the drums",
           "Bring the drum bus up or down to match."),
    Aspect("tempo", "Tempo", DIFFER, ((("arr_tempo", ""), 5.0),), "BPM"),
    Aspect("energy", "Energy shape", DIFFER, ((("arr_lift", "loud"), 0.3), (("arr_growth", "loud"), 0.2),
                                                (("arr_first_lift", ""), 6.0)), ""),
    Aspect("instruments", "Instrumentation", DIFFER, tuple(((("layer_presence", f"{e}|lift"), 0.1)) for e in LIFT_ELEMENTS), ""),
    Aspect("groove", "Groove", DIFFER, ((("hat_rate", "lift"), 0.3), (("perc_rate", "lift"), 0.3)), ""),
    Aspect("harmony", "Harmony", DIFFER, ((("harm_density", "lift"), 0.3),) +
           tuple(((("harm_register", f"{r}|lift"), 1.0)) for r in REGISTERS), ""),
    Aspect("movement", "Movement", DIFFER, ((("arr_events", ""), 1.0), (("spectral_motion", ""), 1.0)), ""),
)
ASPECT_BY_KEY = {a.key: a for a in ASPECTS}
DIFFER_HELP = {
    "tempo": "the songs' tempos",
    "energy": "how big the big sections get, how the song grows, and how soon it gets there",
    "instruments": "which elements play in the big sections",
    "groove": "how busy the hats and percussion are",
    "harmony": "how full the chords are and where they sit",
    "movement": "how often parts come and go, and how much the tone changes",
}

TOO_ALIKE = 0.35     # a pair of songs this close (relative to two typical references) sounds samey
ALL_ALIKE = 0.3      # every pair this close on one aspect: that aspect never changes
# A project is held to a tighter standard than a whole bank of different artists: a song stands
# out once it's this many reference-spreads from the rest, and a set spreads out past SPREAD_AT.
STANDS_OUT_AT = 0.6
SPREAD_AT = 0.8


# ---------------------------------------------------------------- reading values
def _hz(band: str) -> float | None:
    try:
        return float(band.removesuffix("Hz"))
    except ValueError:
        return None


def derived(values: dict) -> dict:
    """Single numbers built from several measurements: low and top end from the tonal
    balance curve, overall width from the mid and high bands."""
    out = {}
    ltas = {_hz(b): v for (f, b), v in values.items() if f == "ltas" and _hz(b)}
    low = [v for hz, v in ltas.items() if hz <= 100]
    top = [v for hz, v in ltas.items() if hz >= 5000]
    if low:
        out["low_end"] = float(np.mean(low))
    if top:
        out["top_end"] = float(np.mean(top))
    width = [values[("side_mid", b)] for b in ("mid", "high") if ("side_mid", b) in values]
    if width:
        out["width"] = float(np.mean(width))
    return out


def _component(values: dict, extra: dict, comp) -> float | None:
    v = extra.get(comp) if isinstance(comp, str) else values.get(comp)
    return None if v is None or not np.isfinite(v) else float(v)


def _vector(values: dict, extra: dict, aspect: Aspect) -> np.ndarray:
    return np.array([np.nan if (v := _component(values, extra, c)) is None else v for c, _floor in aspect.components])


def looks_unmastered(values: dict) -> bool:
    """Quiet with lots of headroom, and no sign of a limiter. A dynamic master (say -13 LUFS with a
    -1 dBTP ceiling) is quiet with headroom too, but its peaks keep landing on the ceiling."""
    lufs, plr = values.get(("lufs_i", "")), values.get(("plr", ""))
    if lufs is None or plr is None or lufs >= UNMASTERED_LUFS or plr <= UNMASTERED_PLR:
        return False
    share = values.get(("ceiling_share", ""))
    return share is None or share < LIMITED_SHARE


# ---------------------------------------------------------------- the bank's scale
@dataclass
class Scale:
    """Per component: how much it varies across the references (robust std). Per aspect:
    how far apart two typical references are, in those units."""
    spread: dict[str, np.ndarray]
    typical: dict[str, float]


def bank_scale(bank: pd.DataFrame) -> Scale:
    """`bank` has entity_id, feature, band, value: the full-mix rows of your references."""
    per_ref: dict[int, dict] = {}
    for (rid, feat, band), v in bank.set_index(["entity_id", "feature", "band"])["value"].items():
        per_ref.setdefault(int(rid), {})[(feat, band)] = float(v)
    vecs = {a.key: np.array([_vector(vals, derived(vals), a) for vals in per_ref.values()]).reshape(len(per_ref), len(a.components))
            for a in ASPECTS}
    spread, typical = {}, {}
    for a in ASPECTS:
        floors = np.array([f for _c, f in a.components], dtype=float)
        m = vecs[a.key]
        with np.errstate(all="ignore"), warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)  # a measurement no reference has yet
            q75, q25 = (np.nanpercentile(m, 75, axis=0), np.nanpercentile(m, 25, axis=0)) if len(m) else (floors * 0, floors * 0)
        robust = np.where(np.isfinite(q75 - q25), (q75 - q25) / 1.349, 0.0)
        spread[a.key] = np.maximum(robust, floors)
        dists = [_distance(m[i], m[j], spread[a.key]) for i, j in combinations(range(len(m)), 2)]
        dists = [d for d in dists if d is not None]
        typical[a.key] = float(np.median(dists)) if len(dists) >= 6 else 1.0
        typical[a.key] = max(typical[a.key], 0.5)
    return Scale(spread, typical)


def _distance(a: np.ndarray, b: np.ndarray, scale: np.ndarray) -> float | None:
    ok = np.isfinite(a) & np.isfinite(b)
    if not ok.any():
        return None
    return float(np.sqrt(np.mean(((a[ok] - b[ok]) / scale[ok]) ** 2)))


# ---------------------------------------------------------------- the report
@dataclass
class SongPoint:
    song: str
    value: float          # MATCH: the aspect's value (one component)
    offset: float         # difference from the other songs' median, in the aspect's unit
    stands_out: bool
    left_out: str = ""    # why this song isn't part of this check


@dataclass
class MatchResult:
    aspect: Aspect
    verdict: str
    points: list[SongPoint]
    summary: str
    fixes: list[str] = field(default_factory=list)


@dataclass
class DifferResult:
    aspect: Aspect
    verdict: str
    pair_similarity: dict[tuple[str, str], float]   # 0-100
    summary: str


@dataclass
class ConsistencyReport:
    songs: list[str]
    match: list[MatchResult]
    differ: list[DifferResult]
    similarity: pd.DataFrame          # overall arrangement similarity, 0-100, songs x songs
    too_alike: list[tuple[str, str, float, list[str]]]  # pair, similarity, the aspects they share
    unmastered: list[str]
    headline: str
    has_bank: bool


def similarity_pct(r: float) -> float:
    """Distance relative to two typical references -> 0-100: identical 100, typical pair 50."""
    return 100.0 / (1.0 + r)


def _fmt(v: float, unit: str) -> str:
    return f"{v:+.1f} {unit}".strip()


def build_consistency(songs: dict[str, dict], bank: pd.DataFrame) -> ConsistencyReport:
    """`songs`: {label: {(feature, band): value}}. `bank`: your references' full-mix rows."""
    names = list(songs)
    scale = bank_scale(bank) if not bank.empty else Scale({a.key: np.array([f * 2 for _c, f in a.components]) for a in ASPECTS},
                                                          {a.key: 1.0 for a in ASPECTS})
    extras = {s: derived(v) for s, v in songs.items()}
    unmastered = [s for s in names if looks_unmastered(songs[s])]
    mastered = [s for s in names if s not in unmastered]

    match = [r for a in ASPECTS if a.kind == MATCH and (r := _match(a, names, songs, extras, scale, unmastered, mastered))]
    differ, pair_r = [], {}
    for a in (a for a in ASPECTS if a.kind == DIFFER):
        res = _differ(a, names, songs, extras, scale)
        if res:
            differ.append(res[0])
            for pair, r in res[1].items():
                pair_r.setdefault(pair, {})[a.key] = r

    sim = pd.DataFrame(100.0, index=names, columns=names)
    too_alike = []
    for (x, y), per in pair_r.items():
        mean_r = float(np.mean(list(per.values())))
        sim.loc[x, y] = sim.loc[y, x] = similarity_pct(mean_r)
        if len(per) >= 3 and mean_r < TOO_ALIKE:
            shared = [ASPECT_BY_KEY[k].title.lower() for k, r in sorted(per.items(), key=lambda kv: kv[1]) if r < TOO_ALIKE]
            too_alike.append((x, y, similarity_pct(mean_r), shared))
    too_alike.sort(key=lambda t: -t[2])
    return ConsistencyReport(names, match, differ, sim, too_alike, unmastered,
                             _headline(names, match, differ, too_alike, unmastered), not bank.empty)


def _match(a: Aspect, names, songs, extras, scale: Scale, unmastered, mastered) -> MatchResult | None:
    comp, floor = a.components[0]
    raw = {s: _component(songs[s], extras[s], comp) for s in names}
    left_out = {s: "no vocal" for s, v in raw.items() if v is None}
    group = [s for s in names if raw[s] is not None]
    if a.key in MASTER_ASPECTS and unmastered and mastered:
        # Loudness of a mix before mastering says nothing about the finished song. (With every
        # song unmastered they're still compared with each other.)
        left_out.update({s: "looks unmastered" for s in unmastered})
        group = [s for s in group if s in mastered]
    if len(group) < 2:
        if not group and not left_out:
            return None
        points = [SongPoint(s, raw[s] or 0.0, 0.0, False, left_out.get(s, "")) for s in names if raw[s] is not None or s in left_out]
        why = "Not enough songs to compare" + (": the others look unmastered." if a.key in MASTER_ASPECTS and unmastered else ".")
        return MatchResult(a, NOT_COMPARED, points, why)

    spread = float(scale.spread[a.key][0])
    points = []
    for s in names:
        if s not in group:
            if s in left_out:
                points.append(SongPoint(s, raw[s] if raw[s] is not None else np.nan, np.nan, False, left_out[s]))
            continue
        others = [raw[o] for o in group if o != s]
        offset = raw[s] - float(np.median(others))
        # The odd one out is far from the rest *while the rest agree*: when every song is far
        # from every other, none of them is the outlier, the set is just spread out.
        others_agree = max(others) - min(others) <= min(abs(offset) / 2, max(2 * floor, SPREAD_AT * spread))
        out = len(group) >= 3 and others_agree and abs(offset) >= max(floor, STANDS_OUT_AT * spread)
        points.append(SongPoint(s, raw[s], offset, out))

    vals = [raw[s] for s in group]
    width = max(vals) - min(vals)
    standouts = [p for p in points if p.stands_out]
    if standouts:
        verdict = STANDS_OUT
        summary = "; ".join(f"{p.song} is {abs(p.offset):.1f} {a.unit} {a.more if p.offset > 0 else a.less} than the rest"
                            for p in standouts) + "."
        fixes = [f"{p.song}: {a.fix}" for p in standouts]
    elif width >= max(2 * floor, SPREAD_AT * spread):
        verdict, fixes = SPREAD, []
        hi, lo = max(group, key=lambda s: raw[s]), min(group, key=lambda s: raw[s])
        summary = (f"No single song is the odd one out, but they're {width:.1f} {a.unit} apart: "
                   f"{hi} is the most {_bare(a.more)}, {lo} the most {_bare(a.less)}.")
    else:
        verdict, fixes = CONSISTENT, []
        summary = f"Within {width:.1f} {a.unit} of each other."
    return MatchResult(a, verdict, points, summary, fixes)


def _bare(phrase: str) -> str:
    """'more kick-led in the low end' -> 'kick-led in the low end', for 'the most ...'."""
    phrase = phrase.split(" (")[0]
    return phrase[5:] if phrase.startswith("more ") else phrase


def _differ(a: Aspect, names, songs, extras, scale: Scale):
    vecs = {s: _vector(songs[s], extras[s], a) for s in names}
    pair_r = {}
    for x, y in combinations(names, 2):
        d = _distance(vecs[x], vecs[y], scale.spread[a.key])
        if d is not None:
            pair_r[(x, y)] = d / scale.typical[a.key]
    if not pair_r:
        return None
    sims = {p: similarity_pct(r) for p, r in pair_r.items()}
    if max(pair_r.values()) < ALL_ALIKE and len(names) >= 2:
        verdict = ALIKE
        summary = f"Every song is close on {DIFFER_HELP[a.key]}."
    else:
        close = [p for p, r in pair_r.items() if r < TOO_ALIKE]
        verdict = VARIED
        summary = ("Varied, though " + ", ".join(f"{x} and {y}" for x, y in close) + " are close." if close
                   else "Nicely varied across your songs.")
    if a.key == "tempo":
        bpm = {s: v[0] for s, v in vecs.items() if np.isfinite(v[0])}
        if bpm:
            summary = summary.rstrip(".") + " (" + ", ".join(f"{s} {v:.0f}" for s, v in bpm.items()) + " BPM)."
    return DifferResult(a, verdict, sims, summary), pair_r


def _headline(names, match, differ, too_alike, unmastered) -> str:
    if len(names) < 2:
        return "Pick at least two songs to compare."
    out = [m for m in match if m.verdict == STANDS_OUT]
    spread = [m for m in match if m.verdict == SPREAD]
    alike = [d for d in differ if d.verdict == ALIKE]
    parts = []
    if not out and not spread:
        parts.append("Your songs sound like one project: their mix choices line up.")
    elif out:
        by_song: dict[str, list[str]] = {}
        for m in out:
            for p in m.points:
                if p.stands_out:
                    by_song.setdefault(p.song, []).append(m.aspect.title.lower())
        parts.append("Mostly cohesive, but " + "; ".join(f"{song} stands out on {_join(things)}"
                                                         for song, things in sorted(by_song.items(), key=lambda kv: -len(kv[1]))) + ".")
    else:
        parts.append("No song is an outlier, but they spread out on " + _join([m.aspect.title.lower() for m in spread]) + ".")
    if too_alike:
        x, y, _s, _shared = too_alike[0]
        parts.append(f"{x} and {y} are very alike in arrangement" + (", and there are other close pairs." if len(too_alike) > 1 else "."))
    elif alike:
        parts.append("They're varied overall, but all close on " + _join([d.aspect.title.lower() for d in alike]) + ".")
    else:
        parts.append("Their arrangements are varied enough that they won't blur together.")
    return " ".join(parts)


def _join(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def rank_bank(values: dict, bank: pd.DataFrame) -> dict[int, float]:
    """How close each reference in the bank sounds to one of your mixes, 0-100, over everything
    above (tone, width, balance, tempo, energy, instrumentation, groove...). Loudness and squash
    are left out: a mix before mastering shouldn't look unlike every finished record."""
    if bank.empty:
        return {}
    scale = bank_scale(bank)
    mine = derived(values)
    per_ref: dict[int, dict] = {}
    for (rid, feat, band), v in bank.set_index(["entity_id", "feature", "band"])["value"].items():
        per_ref.setdefault(int(rid), {})[(feat, band)] = float(v)
    out = {}
    for rid, vals in per_ref.items():
        extra = derived(vals)
        rs = []
        for a in ASPECTS:
            if a.key in MASTER_ASPECTS:
                continue
            d = _distance(_vector(values, mine, a), _vector(vals, extra, a), scale.spread[a.key])
            if d is not None:
                rs.append(d / scale.typical[a.key])
        if len(rs) >= 4:
            out[rid] = similarity_pct(float(np.mean(rs)))
    return out
