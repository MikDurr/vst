"""Arrangement advice: "this could use another guitar layer", backed by your references.

The rule that keeps this honest: nothing is suggested because of a genre opinion.
A suggestion fires only when your references actually do the thing and mostly agree,
and it says how many of them do. Differences smaller than `FLOOR` are never reported,
because the stem split can't resolve them. Rules are measured independently, then
reconciled at the end so the list doesn't argue with itself.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace

import numpy as np
import pandas as pd

from mixlens.compare.deviation import robust_z
from mixlens.compare.glossary import pretty_hz
from mixlens.dsp.structure import BASE, LIFT, fold_near
from mixlens.io.sidecar import bar_from_seconds

ADD, RAISE, THIN, ARRANGE = "add", "raise", "thin", "arrange"
HIGH, MEDIUM, LOW = "high", "medium", "low"
_CONF_RANK = {HIGH: 0, MEDIUM: 1, LOW: 2}

# Work order within one confidence level: song shape first, then what to remove, then the
# foundation, and only then the layers on top.
_ORDER = {"form": 0, "contrast": 1, "crowded": 2, "kick": 3, "bass": 4, "hats": 5, "perc": 6, "other": 7, "guitar": 8, "piano": 9,
          "vocals": 10, "intro": 11, "growth": 12, "motion": 13}

# Features owned by this module. The generic "outside your references" list skips them,
# since a line like "layer presence is low" helps nobody when a real suggestion exists.
ARRANGEMENT_FEATURES = {"layer_presence", "layer_level", "layer_width", "hat_rate", "perc_rate", "harm_density",
                        "harm_register", "arr_lift", "arr_lift_share", "arr_layers", "arr_growth", "arr_events",
                        "arr_drops", "arr_first_lift", "arr_tempo"}

# The smallest difference worth mentioning: below this the stem split can't tell.
FLOOR = {"layer_presence": 25.0, "layer_level": 3.0, "layer_width": 3.0, "hat_rate": 0.75, "perc_rate": 0.5,
         "harm_density": 0.7, "harm_register": 4.0, "arr_lift": 1.5, "arr_lift_share": 15.0, "arr_layers": 0.75,
         "arr_growth": 1.0, "arr_events": 2.0, "arr_drops": 1.0, "arr_first_lift": 15.0,
         "stem_level": 2.0, "stem_width": 3.0, "ltas": 2.0, "stem_centroid": 0.4}
BAND_FLOOR = {("arr_lift", "layers"): 0.75, ("arr_lift", "width"): 2.0, ("arr_growth", "layers"): 0.5}

ELEMENT = {"kick": "kick", "perc": "snare/percussion", "hats": "hi-hats", "bass": "bass",
           "guitar": "guitar", "piano": "piano or keys", "other": "synths and pads", "vocals": "vocals"}
ROW_LABEL = {"kick": "Kick", "perc": "Snare & percussion", "hats": "Hi-hats", "bass": "Bass",
             "guitar": "Guitar", "piano": "Piano / keys", "other": "Synths & pads", "vocals": "Vocals"}
TIER_WORD = {LIFT: "biggest sections", BASE: "quieter sections"}
PLAYING = 40.0      # % of a tier an element has to play in, to count as part of that tier
ABSENT = 15.0       # % below which it effectively isn't there
INAUDIBLE_DB = -40.0
RATE_FEATURES = ("hat_rate", "perc_rate")


@dataclass(frozen=True)
class Comparison:
    feature: str
    band: str
    you: float
    median: float
    low: float
    high: float
    n: int
    above: int      # references meaningfully above you
    below: int      # references meaningfully below you
    near: int       # references about where you are
    z: float

    @property
    def gap(self) -> float:
        return self.median - self.you


@dataclass(frozen=True)
class Suggestion:
    kind: str           # add | raise | thin | arrange
    element: str
    title: str
    why: str
    action: str
    evidence: str
    confidence: str     # high | medium | low
    support: str        # "7 of 9 references"
    where: str = ""
    caveat: str = ""
    score: float = 0.0
    tier: str = LIFT
    zone: str = ""      # frequency range it works in, for spotting clashes between suggestions


@dataclass(frozen=True)
class LayerRow:
    element: str
    label: str
    tier: str
    you: float | None
    ref_median: float | None
    ref_low: float | None
    ref_high: float | None
    refs_playing: int
    n: int
    status: str


@dataclass(frozen=True)
class SectionNote:
    start: float
    end: float
    name: str
    tier: str
    level: float
    playing: list[str]
    missing: list[str]
    extra: list[str]
    hats: str
    note: str


@dataclass(frozen=True)
class CloseRef:
    ref_id: int
    title: str
    similarity: float
    differences: list[str]


@dataclass
class ArrangementReport:
    has_refs: bool
    measured: bool                  # this version has layer measurements at all
    n_refs: int                     # references the suggestions are based on
    n_set: int = 0                  # references in the whole set
    target: str = ""                # a single reference's title, when aiming at one
    suggestions: list[Suggestion] = field(default_factory=list)
    rows: list[LayerRow] = field(default_factory=list)
    sections: list[SectionNote] = field(default_factory=list)
    closest: list[CloseRef] = field(default_factory=list)
    timeline: dict | None = None
    guitar_checked: bool = False
    fit_warning: str = ""           # the references may be the wrong set for this mix
    notes: list[str] = field(default_factory=list)  # places your references disagree


class RefTable:
    """Each reference's raw value for each measurement, not only the range: 'seven of
    your nine references do this' needs the individual songs."""

    def __init__(self, df: pd.DataFrame | None, titles: dict[int, str] | None = None):
        self.titles = titles or {}
        self.by_key: dict[tuple[str, str], dict[int, float]] = {}
        if df is not None and not df.empty:
            for ref_id, feat, band, value in zip(df["entity_id"], df["feature"], df["band"], df["value"]):
                self.by_key.setdefault((feat, band), {})[int(ref_id)] = float(value)
        self.ref_ids = sorted({r for vals in self.by_key.values() for r in vals})

    def only(self, ref_id: int) -> "RefTable":
        out = RefTable(None, self.titles)
        out.by_key = {k: {ref_id: v[ref_id]} for k, v in self.by_key.items() if ref_id in v}
        out.ref_ids = [ref_id]
        return out

    def measured_layers(self) -> list[int]:
        return sorted({r for (f, _b), vals in self.by_key.items() if f == "layer_presence" for r in vals})


def per_beat(values: dict, table: RefTable) -> tuple[dict, RefTable]:
    """Hit rates are stored per second. To compare them, turn each song's into hits per beat
    at the pulse nearest your song's, so 8ths are 8ths at 128 and at 174 BPM."""
    yours = values.get(("arr_tempo", ""))
    if not yours:
        return values, table
    new_values = {k: (v / (yours / 60.0) if k[0] in RATE_FEATURES else v) for k, v in values.items()}
    out = RefTable(None, table.titles)
    out.ref_ids = table.ref_ids
    tempos = table.by_key.get(("arr_tempo", ""), {})
    for key, refs in table.by_key.items():
        if key[0] in RATE_FEATURES:
            # A reference with no tempo was measured by an older version: its rate can't be converted.
            out.by_key[key] = {r: v / (fold_near(tempos[r], yours) / 60.0) for r, v in refs.items() if r in tempos}
        else:
            out.by_key[key] = refs
    return new_values, out


def floor_for(feature: str, band: str = "") -> float:
    return BAND_FLOOR.get((feature, band), FLOOR.get(feature, 3.0))


def compare(values: dict, table: RefTable, feature: str, band: str = "") -> Comparison | None:
    you = values.get((feature, band))
    refs = table.by_key.get((feature, band))
    if you is None or not refs:
        return None
    arr = np.array(list(refs.values()))
    floor = floor_for(feature, band)
    med = float(np.median(arr))
    q75, q25 = np.percentile(arr, [75, 25])
    scale = max(float(q75 - q25) / 1.349, floor)
    above, below = int((arr - you >= floor).sum()), int((you - arr >= floor).sum())
    return Comparison(feature, band, you, med, float(np.percentile(arr, 10)), float(np.percentile(arr, 90)), len(arr),
                      above, below, len(arr) - above - below, (you - med) / scale)


def _agreed(c: Comparison) -> bool:
    """A meaningful minority sitting right where you are means the references are split, not
    that you're off."""
    return c.near / c.n < 0.3


def _fires_low(c: Comparison | None) -> bool:
    return c is not None and c.gap >= floor_for(c.feature, c.band) and c.above / c.n >= 0.6 and _agreed(c)


def _fires_high(c: Comparison | None) -> bool:
    return c is not None and -c.gap >= floor_for(c.feature, c.band) and c.below / c.n >= 0.6 and _agreed(c)


def _confidence(agree: int, n: int, z: float) -> str:
    share = agree / max(n, 1)
    if n < 3:
        return LOW
    if n >= 5 and share >= 0.8 and abs(z) >= 1.5:
        return HIGH
    return MEDIUM if share >= 0.7 else LOW


def _lower(conf: str) -> str:
    return MEDIUM if conf == HIGH else LOW


def _support(agree: int, n: int, single: str = "") -> str:
    if single:
        return f"based on {single} only"
    if n == 1:
        return "based on your one reference"
    return f"{agree} of {n} references"


def _hits_word(x: float) -> str:
    """Hat hits per beat away from the kick and snare: 8ths land near 1, 16ths near 3."""
    if x < 0.3:
        return "almost none"
    if x < 0.7:
        return "sparse hits"
    if x < 2.0:
        return "about 8th notes"
    if x < 4.5:
        return "about 16th notes"
    return "faster than 16ths"


def _unit(feature: str, band: str = "") -> str:
    if band == "layers" or feature == "arr_layers":
        return "elements"
    return {"hat_rate": "hits per beat", "perc_rate": "hits per beat", "arr_events": "per minute", "arr_drops": "times",
            "arr_first_lift": "seconds"}.get(feature, "")


def _fmt(feature: str, x: float, band: str = "") -> str:
    if feature in ("layer_presence", "arr_lift_share"):
        return f"{x:.0f}%"
    unit = _unit(feature, band)
    if feature == "arr_drops":
        return f"{x:.0f} time{'' if round(x) == 1 else 's'}"
    if feature == "arr_first_lift":
        return f"{x:.0f} {unit}"
    if feature == "harm_density":
        return f"{x:.1f}"
    if unit:
        return f"{x:.1f} {unit}"
    return f"{x:+.1f} dB"


def _evidence(c: Comparison, label: str) -> str:
    low, high = _fmt(c.feature, c.low, c.band), _fmt(c.feature, c.high, c.band)
    if c.n == 1 or low == high:
        theirs = _fmt(c.feature, c.median, c.band)
    else:
        unit = _unit(c.feature, c.band)
        # one unit per range: "2.8 to 3.3 hits per beat"
        theirs = f"{low.removesuffix(' ' + unit) if unit else low} to {high}"
    return f"{label}: you {_fmt(c.feature, c.you, c.band)}, references {theirs}"


# ---------------------------------------------------------------- where in the song
def _bar(t: float, bpm: float | None) -> int:
    return int(round(bar_from_seconds(t, bpm))) if bpm else 0


def _span_text(start: float, end: float, bpm: float | None) -> str:
    if bpm:
        first, last = _bar(start, bpm), max(_bar(end, bpm) - 1, _bar(start, bpm))
        return f"bars {first}-{last}" if last > first else f"bar {first}"
    return f"{int(start // 60)}:{int(start % 60):02d}-{int(end // 60)}:{int(end % 60):02d}"


def _section_name(start: float, end: float, named: dict, bpm: float | None) -> str:
    mid = (start + end) / 2
    for name, (a, b) in (named or {}).items():
        if a <= mid < b:
            return name
    return _span_text(start, end, bpm)


def _merged(spots: list[dict]) -> list[tuple[float, float]]:
    """Back-to-back sections of the same size read as one stretch."""
    out: list[tuple[float, float]] = []
    for s in spots:
        if out and abs(out[-1][1] - s["start"]) < 0.5:
            out[-1] = (out[-1][0], s["end"])
        else:
            out.append((s["start"], s["end"]))
    return out


def where(timeline: dict | None, tier: str) -> str:
    if not timeline:
        return ""
    bpm, named = timeline.get("bpm"), timeline.get("named_sections") or {}
    spots = [s for s in timeline.get("sections", []) if s["tier"] == tier]
    if named:
        names = list(dict.fromkeys(_section_name(s["start"], s["end"], named, bpm) for s in spots))
    else:
        names = [_span_text(a, b, bpm) for a, b in _merged(spots)]
    if not names:
        return ""
    return ", ".join(names[:4]) + (" and more" if len(names) > 4 else "")


# ---------------------------------------------------------------- crowding
ZONES = ("low-mid", "mid", "presence")


def _crowded(values: dict, envs: dict, zone: str) -> bool:
    """Is this frequency zone already busier than the references'? Adding there means
    making room first."""
    for pair in ("other~drums", "vocals~other", "bass~other"):
        env = (envs or {}).get(("masking", f"{pair}|{zone}"))
        v = values.get(("masking", f"{pair}|{zone}"))
        if env is not None and v is not None and env.n >= 3 and robust_z(v, env) >= 1.5:
            return True
    return False


class _Builder:
    def __init__(self, values, table, envs, timeline, single, instrumental):
        self.values, self.table, self.envs = values, table, envs or {}
        self.timeline, self.single, self.instrumental = timeline, single, instrumental
        self.out: list[Suggestion] = []
        self.notes: list[str] = []

    def get(self, feature: str, band: str = "") -> Comparison | None:
        return compare(self.values, self.table, feature, band)

    def add(self, kind, element, title, why, action, c: Comparison, label, agree, *, tier=LIFT, zone="", extra_evidence="",
            cap_medium=False):
        conf = _confidence(agree, c.n, c.z)
        if cap_medium and conf == HIGH:
            conf = MEDIUM   # the measurement itself is too rough to be sure, however much the references agree
        caveat = ""
        if kind == ADD and zone and _crowded(self.values, self.envs, zone):
            conf = _lower(conf)
            caveat = "This range is already more crowded than your references', so make room before adding anything: thin or EQ what's there first."
        spot = where(self.timeline, tier) if tier else ""
        evidence = _evidence(c, label) + (f". {extra_evidence}" if extra_evidence else "")
        self.out.append(Suggestion(kind, element, title, why, action, evidence, conf, _support(agree, c.n, self.single), spot, caveat,
                                   round(min(abs(c.z), 4.0) * agree / c.n, 2), tier or LIFT, zone))

    def split(self, c: Comparison | None, what: str) -> None:
        """Record it when the references are divided on something you differ from most of."""
        if c is None or c.n < 4 or _agreed(c):
            return
        more = c.above if c.gap > 0 else c.below
        if more / c.n >= 0.3 and abs(c.gap) >= floor_for(c.feature, c.band) / 2:
            word = "have more" if c.gap > 0 else "have less"
            self.notes.append(f"Your references split on {what}: {more} {word}, {c.near} are about where you are. Your call, not a fix.")


def _hat_pattern_idea(median: float) -> str:
    return {"about 16th notes": "a quiet 16th-note closed hat", "faster than 16ths": "a fast closed-hat pattern with rolls",
            }.get(_hits_word(median), "an 8th-note closed hat")


def _hats(b: _Builder) -> None:
    lead = "your lead parts" if b.instrumental else "the vocal's consonants"
    scale = "A rough guide: about 1 hit per beat away from the kick and snare is 8ths, about 3 is 16ths."
    for tier in (LIFT, BASE):
        rate, presence, level = b.get("hat_rate", tier), b.get("layer_presence", f"hats|{tier}"), b.get("layer_level", f"hats|{tier}")
        if rate is None:
            continue
        word = TIER_WORD[tier]
        b.split(rate, f"hi-hats in the {word}")
        if _fires_low(rate) or _fires_low(presence):
            c = rate if _fires_low(rate) else presence
            none = presence is not None and presence.you < ABSENT
            theirs = _hits_word(rate.median)
            yours = "yours is closer to " + _hits_word(rate.you) if _hits_word(rate.you) != theirs else f"yours is lighter, at {rate.you:.1f} hits per beat against {rate.median:.1f}"
            b.add(ADD, "hats", f"Your {word} could use a hi-hat or shaker layer" if none else f"Your {word} could use another hi-hat or top-percussion layer",
                  f"Your references play {theirs} up top here; {yours}. That top-end motion is a lot of what makes a section feel driven.",
                  f"{_hat_pattern_idea(rate.median).capitalize()}, a shaker, or open hats on the off-beats. Vary the velocity so it grooves, and high-pass around 1 kHz so it stays out of the snare."
                  if tier == LIFT else
                  "A quiet hat or shaker pattern, sparser than in your big sections so they can still step up.",
                  c, f"Hi-hat hits away from the kick and snare, {word}", rate.above if c is rate else presence.above, tier=tier,
                  extra_evidence=scale, zone="top")
            return
        if _fires_high(rate):
            b.add(THIN, "hats", f"The hi-hats are busier than your references in your {word}",
                  f"You're at {rate.you:.1f} hits per beat, your references at {rate.median:.1f}. A very busy top end can tire the ear and crowd {lead}.",
                  "Drop the pattern to half as many hits, or mute one hat layer so it has space.",
                  rate, f"Hi-hat hits away from the kick and snare, {word}", rate.below, tier=tier, extra_evidence=scale, zone="top")
            return
        plays = presence is not None and presence.you >= PLAYING  # "they're there, but quiet" has to be true
        if plays and _fires_low(level):
            b.add(RAISE, "hats", f"The hats are there, but quieter than your references in your {word}",
                  "The pattern is about as busy as your references', it just doesn't read as loudly.",
                  "Raise the hat bus 1-3 dB, or add a little saturation or a high shelf on it so it cuts through.",
                  level, f"Hat hits against the mix, {word}", level.above, tier=tier)
            return
        if plays and _fires_high(level):
            b.add(THIN, "hats", f"The hats are louder than your references in your {word}",
                  "The top end of the kit stands out more than it does in your references, which can sound brittle on small speakers.",
                  "Pull the hat bus down 1-3 dB, or soften the transients with a little tape saturation.",
                  level, f"Hat hits against the mix, {word}", level.below, tier=tier, zone="top")
            return


def _percussion(b: _Builder) -> None:
    rate = b.get("perc_rate", LIFT)
    lead = "your lead parts" if b.instrumental else "the vocal"
    b.split(rate, "percussion")
    if _fires_low(rate):
        b.add(ADD, "perc", "Your biggest sections could use more percussion",
              f"About {rate.you:.1f} snare, clap and percussion hits per beat against your references' {rate.median:.1f}, so the groove has less motion.",
              "Layer a clap on the snare, add ghost notes, or bring in a light tom or percussion loop between the backbeats.",
              rate, "Snare and percussion hits, biggest sections", rate.above, zone="mid")
    elif _fires_high(rate):
        b.add(THIN, "perc", "The drums are busier in the mids than your references",
              f"More snare and percussion hits per beat than your references, which can crowd the midrange and {lead}.",
              "Mute a percussion layer or pull its level, keeping the backbeat and the hits that define the groove.",
              rate, "Snare and percussion hits, biggest sections", rate.below, zone="mid")


_INSTRUMENT_TITLE = {"guitar": "a guitar layer", "piano": "a piano or keys part"}


def _instrument(b: _Builder, name: str, zone: str, add_action: str) -> None:
    """Guitar or keys: only suggested when most references clearly have one. Capped at medium
    confidence, since the separator can mistake a bright synth for either."""
    label = ELEMENT[name]
    for tier in (LIFT, BASE):
        presence = b.get("layer_presence", f"{name}|{tier}")
        if presence is None:
            continue
        refs = b.table.by_key[("layer_presence", f"{name}|{tier}")]
        with_it = sum(v >= PLAYING for v in refs.values())
        word = TIER_WORD[tier]
        share = with_it / len(refs)
        if presence.you < ABSENT and share >= 0.7:
            b.add(ADD, name, f"Your {word} could use {_INSTRUMENT_TITLE[name]}",
                  f"{with_it} of your {len(refs)} references have what sounds like {label} here, and your mix doesn't seem to."
                  if len(refs) > 1 else f"Your reference has what sounds like {label} here, and your mix doesn't seem to.",
                  add_action, presence, f"{ROW_LABEL[name]} playing, {word}", with_it, tier=tier, zone=zone, cap_medium=True)
            return
        if presence.you < ABSENT and 0.3 <= share < 0.7 and len(refs) >= 4:
            b.notes.append(f"Your references split on {label} in the {word}: {with_it} of {len(refs)} seem to have it, and your mix doesn't. Your call, not a fix.")
            return
        level = b.get("layer_level", f"{name}|{tier}")
        if presence.you >= PLAYING and _fires_low(level):
            move = f"Raise it 1-3 dB, or carve 2-3 dB around 2-3 kHz out of whatever it's fighting." if level.gap < 8 else \
                f"Bring it up until it matches by ear: you're about {level.gap:.0f} dB behind."
            b.add(RAISE, name, f"In your {word}, the {label} sits further back than in your references",
                  f"You have it, but it sits about {level.gap:.0f} dB lower against the mix than your references' does.",
                  move, level, f"{ROW_LABEL[name]} against the mix, {word}", level.above, tier=tier, cap_medium=True)
            return


REGISTER_ADVICE = {
    "low-mid": ("warmth", "200-500 Hz", "A warm pad, or an octave-down double of your main chord part"),
    "mid": ("body", "500 Hz-2 kHz", "A rhythm guitar, keys, or a mid-range chord stab"),
    "upper": ("presence", "2-6 kHz", "A bright arp, plucks, or a clean guitar an octave up"),
    "air": ("sheen", "6-16 kHz", "A shimmer pad, an airy noise layer, or a high octave of your lead"),
}


def _harmony(b: _Builder, overcrowded: bool) -> None:
    presence = b.get("layer_presence", f"other|{LIFT}")
    if presence is None or presence.you < ABSENT:
        return  # nothing to judge the fullness or register of
    density = b.get("harm_density", LIFT)
    if _fires_low(density):
        b.add(ADD, "other", "Your biggest sections could use a fuller harmonic layer",
              f"Your synths and pads sound less full than your references' ({density.you:.1f} against {density.median:.1f}, where 1 is a single note and 6 or more is dense or distorted).",
              "A pad or a guitar playing the full chord, a counter-melody that fills the notes your main part leaves out, or saturation on what's there.",
              density, "Harmonic fullness, biggest sections", density.above, zone="mid", cap_medium=True)
    elif _fires_high(density) and (overcrowded or _crowded(b.values, b.envs, "mid")):
        b.add(THIN, "other", "There may be too many harmonic parts in your biggest sections",
              "They sound fuller than your references', and the mix already has more going on than theirs, so parts are probably covering each other.",
              "Solo your harmonic parts and mute whichever one you don't miss. Fewer parts usually sounds bigger.",
              density, "Harmonic fullness, biggest sections", density.below, zone="mid", cap_medium=True)

    # Holes in the register: the one furthest behind the references gets a suggestion. A gap
    # the references don't really fill either (far below the mix) isn't one anyone would hear.
    holes = [(r, c) for r in REGISTER_ADVICE if _fires_low(c := b.get("harm_register", f"{r}|{LIFT}")) and c.median > INAUDIBLE_DB]
    if holes:
        reg, c = max(holes, key=lambda rc: rc[1].gap)
        what, hz, ideas = REGISTER_ADVICE[reg]
        zone = {"low-mid": "low-mid", "mid": "mid", "upper": "presence", "air": "top"}[reg]
        b.add(ADD, "other", f"Your harmonic parts leave a gap in the {what} range ({hz})",
              f"In your biggest sections, your synths and other harmonic parts carry about {c.gap:.0f} dB less here than your references' do.",
              f"{ideas}, or brighten what's already there before adding a new part.",
              c, f"Harmonic parts at {hz}, against the mix above the bass, biggest sections", c.above, zone=zone, cap_medium=True)


def _vocals(b: _Builder) -> None:
    if b.instrumental:
        return
    presence = b.get("layer_presence", f"vocals|{LIFT}")
    if presence is not None and presence.you < ABSENT:
        return
    width = b.get("layer_width", f"vocals|{LIFT}")
    if _fires_low(width):
        b.add(ADD, "vocals", "The vocals in your big sections could use doubles or harmonies",
              "The vocal is narrower here than in your references, which often means they have stacked doubles or harmonies panned out (reverb and delay can do this too).",
              "Two doubles panned about 60% left and right, tucked 6-10 dB under the lead, plus an octave double or a harmony a third up on the key lines.",
              width, "Vocal width, side against centre (lower is narrower), biggest sections", width.above, zone="mid")


def _low_end(b: _Builder) -> None:
    for name in ("kick", "bass"):
        c = b.get("layer_presence", f"{name}|{LIFT}")
        if not _fires_low(c):
            continue
        if c.you < ABSENT:
            title, why = f"No {name} in your biggest sections", f"{c.above} of {c.n} references have one here. If that's deliberate, ignore this."
            action = f"Check you haven't muted it by accident. If you want one, start with a simple {name} pattern and build from there."
        else:
            title = f"The {name} drops out more than in your references"
            why = f"It plays for {c.you:.0f}% of your biggest sections, against {c.median:.0f}% in your references, so the foundation comes and goes."
            action = "Check for parts you've muted by accident. If it's deliberate, keep the gaps short and use them as fills."
        b.add(ADD, name, title, why, action, c, f"{name.capitalize()} playing, biggest sections", c.above)


def _form(b: _Builder) -> bool:
    """The song's shape. True when it found the song never comes down, which explains the
    smaller symptoms, so they aren't listed as well."""
    drops, share = b.get("arr_drops"), b.get("arr_lift_share")
    if drops is None or share is None:
        return False
    if not ((share.you >= 80 and _fires_low(drops)) or (_fires_high(share) and drops.you <= drops.median)):
        return False
    spot = where(b.timeline, LIFT)
    title = f"Your track stays at full size through {spot}" if spot and "," not in spot else "Your track rarely comes down from full size"
    c = drops if _fires_low(drops) else share
    b.add(ARRANGE, "form", title,
          f"{'Your reference drops' if drops.n == 1 else 'Your references drop'} down about {_fmt('arr_drops', drops.median)} after {'its' if drops.n == 1 else 'their'} first big section, and you drop down {_fmt('arr_drops', drops.you)}. Big moments only feel big next to something smaller.",
          "Pick 4-8 bars around the middle and strip them to one or two parts, then bring everything back on a downbeat.",
          c, "Drops after the first big section" if c is drops else "Time spent in big sections",
          c.above if c is drops else c.below, tier=None)
    return True


def _contrast(b: _Builder, form_fired: bool) -> None:
    loud, layers, width, bright = (b.get("arr_lift", k) for k in ("loud", "layers", "width", "bright"))
    if not form_fired and (_fires_low(loud) or _fires_low(layers)):
        c = loud if _fires_low(loud) else layers
        base_layers, lift_layers = b.get("arr_layers", BASE), b.get("arr_layers", LIFT)
        has_drums = any((b.values.get(("layer_presence", f"{k}|{LIFT}")) or 0) >= PLAYING for k in ("kick", "perc"))
        if _fires_low(lift_layers) and not _fires_high(base_layers):
            action = "Your quieter sections are already sparse, so build the big sections up: bring in one or two new parts on their first beat."
        else:
            drop = "Drop the bass or drums" if has_drums else "Drop the bass or a main part"
            action = f"Thin out the sections before the big ones, since taking away works better than adding. {drop} for a bar or two before it lands, and bring in one new layer on the downbeat."
        gaps = [(cmp.below, k) for k in ("kick", "perc", "hats", "bass", "other", "guitar", "piano")
                if _fires_high(cmp := b.get("layer_presence", f"{k}|{BASE}"))]
        tip = f" Your quieter sections have more {ELEMENT[max(gaps)[1]]} than your references', so that's the first thing to strip back." if gaps else ""
        b.add(ARRANGE, "contrast", "Your big sections don't step up enough from the rest",
              "The jump into your biggest sections is smaller than your references', so they don't hit as hard however loud they are." + tip,
              action, c, "Step up into the biggest sections", c.above, tier=BASE)
    if _fires_low(width):
        b.add(ARRANGE, "contrast", "Your big sections don't get wider than the rest of the song",
              "In your references the stereo image opens up at the big moments, and in your mix it doesn't move as much.",
              "Keep the quieter sections narrower and bring in wide doubled parts, stereo delays or wider reverbs for the big sections.",
              width, "Width step up into the biggest sections", width.above)
    elif _fires_low(bright):
        b.add(ARRANGE, "contrast", "Your big sections don't open up in the top end",
              "Your references get brighter going into their big sections, and yours stays about the same.",
              "Automate a filter or high shelf opening into the big section, or hold back your brightest layer until it arrives.",
              bright, "Brightness step up into the biggest sections", bright.above)

    first = b.get("arr_first_lift")
    if _fires_high(first):
        b.add(ARRANGE, "intro", "It takes a while to reach the first big section",
              f"About {first.you:.0f} seconds in, against {first.median:.0f} in your references. Listeners often decide early, so check it's holding attention until then.",
              "Try shortening the intro, or give the first section one part that hints at what's coming.",
              first, "Time to the first big section", first.below, tier=None)

    growth = b.get("arr_growth", "layers")
    if _fires_low(growth):
        idea = "a countermelody or a new percussion layer" if b.instrumental else "an extra vocal stack, a countermelody, or a new percussion layer"
        b.add(ARRANGE, "growth", "The last big section doesn't outgrow the first",
              "Your references usually have more going on in their final big section than in their first, so the song feels like it's going somewhere.",
              f"Save something for the end: {idea} that only arrives in the last one.",
              growth, "Elements added by the last big section", growth.above, tier=None)

    events = b.get("arr_events")
    if not form_fired and _fires_low(events):
        b.add(ARRANGE, "motion", "Elements rarely come in or drop out",
              f"A part changes about every {60 / max(events.you, 0.1):.0f} seconds in your mix, and every {60 / max(events.median, 0.1):.0f} in your references. That change keeps the ear interested.",
              "Mute parts for 2-4 bars at phrase ends, or bring a part in for only half of a section. Region mute (M) is a quick way to try it.",
              events, "Elements entering or leaving", events.above, tier=None)


def _fit_warning(values: dict, table: RefTable, instrumental: bool) -> str:
    """Are these even the right references? No amount of agreement between them helps if the
    mix isn't the same kind of thing."""
    missing, extra = [], []
    n = len(table.measured_layers())
    if not n:
        return ""
    def have(name):
        refs = table.by_key.get(("layer_presence", f"{name}|{LIFT}"), {})
        return sum(v >= PLAYING for v in refs.values()) / len(refs) if refs else None
    for name in ("kick", "perc", "hats"):
        you, share = values.get(("layer_presence", f"{name}|{LIFT}")), have(name)
        if you is None or share is None:
            continue
        if you < ABSENT and share >= 0.8:
            missing.append(name)
        elif you >= PLAYING and share <= 0.2:
            extra.append(name)
    refs_word = "all your references" if n > 1 else "your reference"
    if len(missing) >= 2:
        return f"This mix has almost no drums, but {refs_word} do. Check this is the right reference set before acting on these suggestions."
    if len(extra) >= 2:
        return f"This mix has drums, but {refs_word} mostly don't. Check this is the right reference set before acting on these suggestions."
    voc_you, voc_refs = values.get(("layer_presence", f"vocals|{LIFT}")), table.by_key.get(("layer_presence", f"vocals|{LIFT}"), {})
    if not instrumental and voc_you is not None and voc_you >= PLAYING and voc_refs and max(voc_refs.values()) < ABSENT:
        return f"This mix has vocals, but {refs_word} don't. Check this is the right reference set before acting on these suggestions."
    return ""


def _reconcile(out: list[Suggestion], overcrowded: Comparison | None, form_fired: bool, fit: str, single: str) -> list[Suggestion]:
    """Make the list agree with itself."""
    items = list(out)
    if overcrowded is not None:
        # Adding is the wrong advice for a mix carrying too much already.
        items = [s for s in items if s.kind != ADD or s.element in ("kick", "bass")]
        items.append(Suggestion(THIN, "crowded", "Your big sections carry more parts than your references",
                                f"About {overcrowded.you:.1f} elements play at once, against {overcrowded.median:.1f} in your references. Take away before adding anything.",
                                "Solo each part and mute any you don't miss. Group what's left in a Track Stack, and judge it at low volume.",
                                _evidence(overcrowded, "Elements playing at once, biggest sections"), _confidence(overcrowded.below, overcrowded.n, overcrowded.z),
                                _support(overcrowded.below, overcrowded.n, single), zone="mid"))
    if form_fired or any(s.element == "contrast" and s.tier == BASE for s in items):
        items = [s for s in items if not (s.kind == ADD and s.tier == BASE)]  # don't fill the sections that should be emptier
    thinned = {s.zone for s in items if s.kind == THIN and s.zone}
    items = [s for s in items if not (s.kind == ADD and s.zone in thinned)]

    # A fuller-chords part, a guitar and a register gap in the same range are one new part, not three.
    seen_part: set[str] = set()
    kept: list[Suggestion] = []
    for s in sorted(items, key=_sort_key):
        if s.kind == ADD and s.element in ("other", "guitar", "piano"):
            if s.zone in seen_part:
                continue
            seen_part.add(s.zone)
        kept.append(s)
    if fit:
        kept = [replace(s, confidence=LOW) for s in kept]
    return kept


def _sort_key(s: Suggestion):
    return (_CONF_RANK[s.confidence], _ORDER.get(s.element, 20), -s.score)


def _rows(values: dict, table: RefTable) -> list[LayerRow]:
    rows: list[LayerRow] = []
    for tier in (LIFT, BASE):
        for name, label in ROW_LABEL.items():
            band = f"{name}|{tier}"
            if ("layer_presence", band) not in values:
                continue
            c = compare(values, table, "layer_presence", band)
            if c is None:
                rows.append(LayerRow(name, label, tier, values[("layer_presence", band)], None, None, None, 0, 0, ""))
                continue
            refs = table.by_key[("layer_presence", band)]
            status = "less than references" if _fires_low(c) else "more than references" if _fires_high(c) else "in line"
            rows.append(LayerRow(name, label, tier, c.you, c.median, c.low, c.high, sum(v >= PLAYING for v in refs.values()), c.n, status))
    return rows


def _section_notes(timeline: dict | None, table: RefTable) -> list[SectionNote]:
    if not timeline:
        return []
    bpm, named = timeline.get("bpm"), timeline.get("named_sections") or {}
    n_refs = len(table.measured_layers())
    usually = "References usually" if n_refs != 1 else "Your reference"
    out: list[SectionNote] = []
    for s in timeline.get("sections", []):
        if s["tier"] not in (LIFT, BASE):
            continue
        playing = [ROW_LABEL.get(k, k) for k, v in s["playing"].items() if v >= 0.4]
        missing: list[str] = []
        extra: list[str] = []
        for name, share in s["playing"].items():
            refs = table.by_key.get(("layer_presence", f"{name}|{s['tier']}"))
            if not refs:
                continue
            have = sum(v >= PLAYING for v in refs.values()) / len(refs)
            if share < 0.25 and have >= 0.6:
                missing.append(name)
            elif share >= 0.6 and have <= 0.25:
                extra.append(name)
        parts = []
        if missing:
            parts.append(f"{usually} {'has' if n_refs == 1 else 'have'} {_join([ELEMENT[m] for m in missing])} here")
        if extra:
            parts.append(f"{usually} {'leaves' if n_refs == 1 else 'leave'} out {_join([ELEMENT[m] for m in extra])} here")
        note = "; ".join(parts)
        out.append(SectionNote(s["start"], s["end"], _section_name(s["start"], s["end"], named, bpm), s["tier"], s["level"],
                               playing, missing, extra, _hits_word(s["hats_per_beat"]), note))
    return out


def _join(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


# ---------------------------------------------------------------- closest references
_SIMILARITY = ("layer_presence", "layer_level", "hat_rate", "perc_rate", "harm_density", "arr_lift", "stem_level", "stem_width", "ltas")


def _describe_difference(feature: str, band: str, you: float, theirs: float) -> str:
    higher = theirs > you
    name, _, tier = band.partition("|")
    in_tier = f" in the {TIER_WORD[tier]}" if tier in TIER_WORD else ""
    span = f"in the {TIER_WORD.get(band, 'song')}"
    if feature == "hat_rate":
        return f"{'busier' if higher else 'sparser'} hi-hats {span} ({theirs:.1f} against your {you:.1f} hits per beat)"
    if feature == "perc_rate":
        return f"{'more' if higher else 'less'} percussion {span}"
    if feature == "harm_density":
        return f"{'fuller' if higher else 'thinner'} harmony {span}"
    if feature == "layer_presence" and name in ELEMENT:
        return f"{ELEMENT[name]} {'playing more' if higher else 'playing less'}{in_tier} ({theirs:.0f}% against your {you:.0f}%)"
    if feature == "layer_level" and name in ELEMENT:
        if max(theirs, you) < INAUDIBLE_DB:
            return ""  # both are separator bleed
        if min(theirs, you) < INAUDIBLE_DB:
            return f"{ELEMENT[name]} you can actually hear{in_tier}" if higher else f"almost no {ELEMENT[name]}{in_tier}, where you have it"
        return f"{'louder' if higher else 'quieter'} {ELEMENT[name]}{in_tier} ({abs(theirs - you):.0f} dB)"
    if feature == "stem_level" and name in ELEMENT:
        return f"{'louder' if higher else 'quieter'} {ELEMENT[name]} overall ({abs(theirs - you):.0f} dB)"
    if feature == "stem_width" and name in ELEMENT:
        return f"{'wider' if higher else 'narrower'} {ELEMENT[name]} ({abs(theirs - you):.0f} dB)"
    if feature == "arr_lift":
        word = {"loud": "louder", "bright": "brighter", "width": "wider", "layers": "fuller"}.get(band, band)
        return f"big sections that step up {'more' if higher else 'less'} ({word})"
    if feature == "ltas":
        try:
            return f"{'more' if higher else 'less'} energy around {pretty_hz(float(band[:-2]))} ({abs(theirs - you):.0f} dB)"
        except ValueError:
            return ""
    return ""


def closest_references(values: dict, table: RefTable, limit: int = 3) -> list[CloseRef]:
    keys = [k for k in table.by_key if k[0] in _SIMILARITY and k in values]
    if not keys or not table.ref_ids:
        return []
    scored: list[CloseRef] = []
    for ref_id in table.ref_ids:
        diffs: list[tuple[float, tuple[str, str], float]] = []
        for key in keys:
            if ref_id in table.by_key[key]:
                floor = floor_for(key[0], key[1])
                diffs.append((abs(table.by_key[key][ref_id] - values[key]) / floor, key, table.by_key[key][ref_id]))
        if not diffs:
            continue
        distance = float(np.mean([min(d[0], 4.0) for d in diffs]))
        top: list[str] = []
        said_tone = False
        for d, (feat, band), theirs in sorted(diffs, key=lambda x: -x[0]):
            if d < 1.0 or len(top) >= 4:
                break
            if feat == "ltas" and said_tone:
                continue  # neighbouring bands are one difference
            line = _describe_difference(feat, band, values[(feat, band)], theirs)
            if line:
                top.append(line)
                said_tone = said_tone or feat == "ltas"
        scored.append(CloseRef(ref_id, table.titles.get(ref_id, f"Reference {ref_id}"), round(100 * (1 - distance / 4.0)), top))
    return sorted(scored, key=lambda r: -r.similarity)[:limit]


def build_arrangement(
    values: dict,
    table: RefTable,
    envs: dict | None = None,
    timeline: dict | None = None,
    instrumental: bool = False,
    target_ref: int | None = None,
) -> ArrangementReport:
    measured = any(f == "layer_presence" for f, _b in values)
    guitar = ("layer_presence", f"guitar|{LIFT}") in values
    values, table = per_beat(values, table)
    all_table = table
    n_set = len(table.measured_layers())
    single = ""
    if target_ref is not None and target_ref in table.ref_ids:
        table = table.only(target_ref)
        single = table.titles.get(target_ref, "that reference")
    refs_measured = table.measured_layers()
    report = ArrangementReport(bool(refs_measured), measured, len(refs_measured), n_set, single, timeline=timeline, guitar_checked=guitar)
    if not measured:
        return report
    report.rows = _rows(values, table)
    report.sections = _section_notes(timeline, table)
    report.closest = closest_references(values, all_table)
    if not refs_measured:
        return report
    report.fit_warning = _fit_warning(values, table, instrumental)
    b = _Builder(values, table, envs, timeline, single, instrumental)
    lift_layers = b.get("arr_layers", LIFT)
    crowded_zones = sum(_crowded(values, b.envs, z) for z in ZONES)
    overcrowded = lift_layers if _fires_high(lift_layers) else None
    _hats(b)
    _percussion(b)
    _harmony(b, overcrowded is not None or crowded_zones >= 2)
    _vocals(b)
    _low_end(b)
    form_fired = _form(b)
    _contrast(b, form_fired)
    _instrument(b, "guitar", "mid", "A double-tracked rhythm guitar panned hard left and right, or a clean arpeggio in the upper mids. A guitar-like synth does the same job; high-pass it around 200 Hz so it stays out of the bass.")
    _instrument(b, "piano", "mid", "Simple chord stabs, or a felt piano, bell or pluck synth an octave up from your pad, kept low so it adds texture rather than another lead.")
    report.suggestions = _reconcile(b.out, overcrowded, form_fired, report.fit_warning, single)
    report.notes = list(dict.fromkeys(b.notes))
    return report
