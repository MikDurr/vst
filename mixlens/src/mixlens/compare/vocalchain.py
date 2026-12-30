"""Your vocal chain against your vocal references, stage by stage in the order a chain runs:
tuning, EQ, compression, de-essing, saturation, space, width, vocoder and harmonies.

Each stage says whether your vocal sits inside the references' range (their middle 80%),
and if not, which way to move and roughly how far. With a `Sound` (the vocal you're after), the
stages it sets are judged against that instead, and the few moves that matter most come first.
Stages you've pinned are still shown, but never flagged.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from mixlens.compare.vocalsound import (DIAL_BY_KEY, LISTEN, LOW, TITLES, WANTS, DialView, Move, Sound, merge_moves, readings,
                                        return_trouble, words_trouble)

WORTH_DOING = 0.1        # moves smaller than this stay on their stage's card
IN_LINE, DIFFERS, PINNED, NOT_MEASURED = "in line", "differs", "your style", "not measured"
UNSURE = ("Your own vocal files and the vocal separated from the mix say opposite things here, so it can't be compared fairly with your "
          "references. Separation often loses part of a vocoded or layered vocal.")
NO_REVERB = ("Reverb is read from your own dry and wet vocal files, because separating a vocal from a mix strips most of it. "
             "This version has no reading from them.")
ROUGH = "rough"  # measurements that can be fooled; said so on the card


@dataclass(frozen=True)
class Metric:
    feature: str
    label: str
    unit: str
    floor: float           # smallest difference worth mentioning
    higher: str            # what a higher value than the references means, in words
    lower: str
    fix_higher: str        # what to do when you're higher
    fix_lower: str
    scale: float = 1.0     # display multiplier (e.g. 100 for percentages)


@dataclass(frozen=True)
class Stage:
    key: str
    title: str
    blurb: str
    metrics: tuple[Metric, ...] = ()
    rough: bool = False


STAGES: tuple[Stage, ...] = (
    Stage("tuning", "Tuning", "How hard pitch correction pulls notes into place, and how fast it jumps between them.", (
        Metric("vc_tune_dev", "Distance from the note", "cents", 3, "looser tuning (further off the note)", "tighter tuning",
               "Tune harder: raise the correction amount or lower the retune speed, or tune more notes by hand.",
               "Ease the tuning off a little (a slower retune speed or some humanize) if you want it to sound less locked."),
        Metric("vc_glide", "Time sliding between notes", "ms", 15, "slower moves between notes (more natural slides)",
               "faster, snappier jumps between notes",
               "Use a faster retune speed (0-10 ms in Auto-Tune) for the hard jump between notes.",
               "Slow the retune speed down (20-50 ms) or add humanize so notes glide instead of jumping."),
        Metric("vc_tune_snap", "Sung time locked to a note", "%", 0.08, "more of the vocal locked to notes", "less of the vocal locked to notes",
               "", "", 100),
    )),
    Stage("eq", "EQ", "The vocal's tone curve against your references' vocals.", ()),
    Stage("compression", "Compression", "How much the vocal's level moves, and how spiky its consonants and transients are.", (
        Metric("vc_level_spread", "Level movement", "dB", 0.7, "more level movement (less compressed)", "a more even level (more compressed)",
               "Compress more: clip-gain or ride the quiet words up first, then a compressor around 4:1 taking 5-8 dB off the loud lines. "
               "Two gentle compressors in series sound more natural than one working hard.",
               "Ease the compression (less gain reduction or a lower ratio) so the performance breathes a bit more."),
        Metric("vc_crest", "Transient spikes", "dB", 1.0, "spikier transients", "flatter transients",
               "Catch the peaks: a faster attack (1-5 ms), or a fast limiter or clipper before the main compressor.",
               "Let the consonants through: a slower attack (10-30 ms) on the compressor, or less limiting."),
    )),
    Stage("deess", "De-essing", "How far the S's and T's spike above the rest of the vocal.", (
        Metric("vc_sib", "S spikes", "dB", 2.0, "louder S's", "softer S's",
               "De-ess more around 5-9 kHz (aim for 3-6 dB on the S's), and put the de-esser after any top-end boost.",
               "Ease the de-esser: too much makes the vocal sound lispy."),
    )),
    Stage("saturation", "Saturation", "How dense and gritty the vocal's upper harmonics are.", (
        Metric("vc_grit", "Grit", "dB", 1.0, "grittier, more saturated", "cleaner",
               "Back off the saturation drive, or blend it in parallel instead of on the whole vocal.",
               "Try gentle saturation (tape or tube) in parallel for density and bite."),
    ), rough=True),
    Stage("space", "Reverb and delay", "How much reverb sits on the vocal, how long it rings, and whether there are delay repeats.", (
        Metric("vc_wet", "How much hangs on after each word", "dB", 1.0, "a wetter vocal", "a drier vocal",
               "Turn the vocal reverb return down, or duck it under the dry vocal.",
               "Turn the vocal reverb return up 2-3 dB, or lengthen its decay, before adding a second reverb."),
    )),
    Stage("width", "Width", "How wide the vocal is: doubles, harmonies panned out, stereo wideners.", (
        Metric("vc_width", "Width", "dB", 2.0, "a wider vocal", "a narrower, more centred vocal",
               "Keep the lead more centred: pull the doubles' level down or narrow the widener.",
               "Widen it: add tight doubles panned left and right, or a subtle widener (pitch-shifted, short delays) on a parallel bus."),
    )),
    Stage("vocoder", "Vocoder and harmonies", "How still the vocal's pitches hold, the way a synth's do, and how many notes ring at once.", (
        Metric("vc_steady", "Synth-like pitch", "%", 0.02, "more vocoded", "less vocoded",
               "Blend more of the natural voice back in under the vocoder.",
               "Turn the vocoder up against the natural voice, or feed it a brighter, sustained saw chord so it has more to work with.", 100),
        Metric("vc_chordal", "Notes at once", "notes", 0.4, "more chord-like (vocoder or harmony stacks)", "more of a single line",
               "Thin the stack: fewer harmony layers or a lower vocoder blend under the lead.",
               "Add a vocoder or harmony stack under the lead, blended low."),
    ), rough=True),
    Stage("level", "Place in the mix", "How loud the vocal sits against the music while it sings.", (
        Metric("vir_med", "Vocal against the music", "LU", 1.0, "a louder vocal", "a quieter vocal",
               "Bring the vocal down 1-2 dB, or ride it down in the busiest sections.", "Raise the vocal 1-2 dB."),
    )),
    Stage("words", "Clear words", "How many consonants poke through the music, which is what makes a lyric readable.", ()),
)
STAGE_KEYS = [s.key for s in STAGES]
PINNABLE = [k for k in STAGE_KEYS if k not in DIAL_BY_KEY and k != "words"]
STAGE_TITLES = {s.key: s.title for s in STAGES}

EQ_REGIONS = ((0, 150, "rumble and chest"), (150, 350, "warmth and mud"), (350, 800, "boxiness"), (800, 2000, "nasal honk"),
              (2000, 5000, "presence and harshness"), (5000, 10000, "bite and sibilance"), (10000, 30000, "air"))


@dataclass
class MetricResult:
    metric: Metric
    yours: float | None
    lo: float | None
    med: float | None
    hi: float | None
    n: int
    direction: str   # "higher" | "lower" | "ok" | "unsure" | "none"

    def fmt(self, v: float | None) -> str:
        if v is None:
            return "-"
        m = self.metric
        return f"{v * m.scale:.0f}{'%' if m.unit == '%' else ' ' + m.unit}" if m.unit == "%" else f"{v:.1f} {m.unit}"


@dataclass
class StageResult:
    stage: Stage
    verdict: str
    summary: str
    moves: list[str] = field(default_factory=list)
    metrics: list[MetricResult] = field(default_factory=list)
    eq_curve: pd.DataFrame | None = None      # band, hz, yours, lo, med, hi


@dataclass
class VocalChainReport:
    stages: list[StageResult]
    n_refs: int
    headline: str
    measured: bool
    dials: list[DialView] = field(default_factory=list)
    moves: list[Move] = field(default_factory=list)   # every stage worth changing, in chain order

    @property
    def top(self) -> list[Move]:
        """The three that matter most, still in chain order."""
        best = sorted((m for m in self.moves if m.score >= WORTH_DOING), key=lambda m: -m.score)[:3]
        return [m for m in self.moves if m in best]


def _stats(vals: list[float]) -> tuple[float, float, float]:
    a = np.asarray(vals, dtype=float)
    return float(np.percentile(a, 10)), float(np.median(a)), float(np.percentile(a, 90))


def _agree(ys: list[float], judge, middle: float) -> tuple[float, str]:
    """The reading and verdict to go with when there are two: fine if either is, off only when both are off the
    same way (then the milder one counts), and "unsure" when they fall on opposite sides."""
    verdicts = [judge(y) for y in ys]
    if "ok" in verdicts:
        return ys[verdicts.index("ok")], "ok"
    return (min(ys, key=lambda y: abs(y - middle)), verdicts[0]) if len(set(verdicts)) == 1 else (ys[0], "unsure")


def _metric(m: Metric, yours: dict, refs: list[dict], sound: Sound | None = None, stage: str = "") -> MetricResult:
    ys = readings(yours, m.feature)
    y = ys[0] if ys else None
    if y is not None and sound and sound.choice(stage) != "refs":
        t = sound.target(stage, m.feature)
        if t is None:                    # it doesn't define the sound you picked, so it isn't judged
            return MetricResult(m, y, None, None, None, 0, "none")
        y, d = _agree(ys, lambda v: "higher" if v > t.hi + m.floor / 2 and not t.open_hi else
                      "lower" if v < t.lo - m.floor / 2 and not t.open_lo else "ok", (t.lo + t.hi) / 2)
        return MetricResult(m, y, t.lo, (t.lo + t.hi) / 2, t.hi, len(sound.values(m.feature)), d)
    vals = [r[(m.feature, "")] for r in refs if (m.feature, "") in r and np.isfinite(r[(m.feature, "")])]
    if y is None or len(vals) < 2:
        return MetricResult(m, y, None, None, None, len(vals), "none")
    lo, med, hi = _stats(vals)
    y, d = _agree(ys, lambda v: "higher" if v > hi and v - med >= m.floor else "lower" if v < lo and med - v >= m.floor else "ok", med)
    return MetricResult(m, y, lo, med, hi, len(vals), d)


def _hz(band: str) -> float:
    return float(band.removesuffix("Hz"))


def eq_moves(yours: dict, refs: list[dict]) -> tuple[list[str], pd.DataFrame | None, bool]:
    """Broad EQ moves that would bring your vocal's tone curve into your references' range."""
    bands = sorted({b for (f, b) in yours if f == "vc_ltas"}, key=_hz)
    rows = []
    for b in bands:
        vals = [r[("vc_ltas", b)] for r in refs if ("vc_ltas", b) in r]
        if len(vals) < 2:
            continue
        lo, med, hi = _stats(vals)
        ys = readings(yours, "vc_ltas", b)       # where the two readings differ, the one that asks for less
        rows.append({"band": b, "hz": _hz(b), "yours": float(np.clip(med, min(ys), max(ys))), "lo": lo, "med": med, "hi": hi})
    if not rows:
        return [], None, False
    df = pd.DataFrame(rows)
    diff = (df["yours"] - df["med"]).rolling(3, center=True, min_periods=1).mean()
    outside = (df["yours"] > df["hi"]) | (df["yours"] < df["lo"])
    regions, cur = [], None
    for i, d in enumerate(diff):
        sign = 1 if d >= 2 else -1 if d <= -2 else 0
        if sign and outside.iloc[i]:
            if cur and cur["sign"] == sign and cur["end"] == i - 1:
                cur["end"] = i
                cur["diffs"].append(d)
            else:
                cur = {"sign": sign, "start": i, "end": i, "diffs": [d]}
                regions.append(cur)
        else:
            cur = None if not (cur and cur["end"] == i - 1 and sign == 0) else cur
    moves = []
    biggest = sorted(regions, key=lambda r: -abs(np.mean(r["diffs"])) * (r["end"] - r["start"] + 1))[:4]
    for r in sorted(biggest, key=lambda r: r["start"]):  # listed low to high, the way you'd set an EQ
        lo_hz, hi_hz = df["hz"].iloc[r["start"]], df["hz"].iloc[r["end"]]
        centre = float(np.sqrt(lo_hz * hi_hz))
        amount = min(6.0, abs(float(np.mean(r["diffs"]))))
        name = next(n for a, b, n in EQ_REGIONS if a <= centre < b)
        span = f"around {_pretty(centre)}" if lo_hz == hi_hz else f"at {_pretty(lo_hz)}-{_pretty(hi_hz)}"
        verb = "Cut" if r["sign"] > 0 else "Boost"
        shape = "shelf" if centre >= 10000 or centre <= 120 else "bell"
        if verb == "Cut" and centre <= 150:
            moves.append(f"High-pass the vocal around {_pretty(round(hi_hz * 0.9, -1))}. There's more rumble under it than in your references.")
            continue
        moves.append(f"{verb} about {amount:.0f} dB {span} ({name}) with a broad {shape}.")
    return moves, df, bool(moves)


def _pretty(hz: float) -> str:
    return f"{hz / 1000:.1f} kHz".replace(".0 kHz", " kHz") if hz >= 1000 else f"{hz:.0f} Hz"


def note_value(ms: float, bpm: float | None) -> str:
    """'about a dotted 1/8 note' for a delay time at a tempo, or '' if it's not near one."""
    if not bpm or ms <= 0:
        return ""
    beat = 60000 / bpm
    options = [(beat * m, name) for m, name in ((0.25, "1/16"), (0.5, "1/8"), (1, "1/4"), (2, "1/2"))]
    options += [(beat * m * 1.5, "dotted " + name) for m, name in ((0.25, "1/16"), (0.5, "1/8"), (1, "1/4"))]
    length, name = min(options, key=lambda o: abs(ms - o[0]))
    return f"about a {name} note" if abs(ms - length) < 0.1 * ms else ""


def _delay_note(yours: dict, refs: list[dict], bpm: float | None) -> tuple[str, str]:
    """(finding, move) about delay repeats, or empty strings."""
    has = [r.get(("vc_delay_ms", ""), 0) > 0 for r in refs if ("vc_delay_ms", "") in r]
    mine = max(readings(yours, "vc_delay_ms"), default=0)
    if len(has) < 3:
        return "", ""
    share = float(np.mean(has))
    times = [r[("vc_delay_ms", "")] for r in refs if r.get(("vc_delay_ms", ""), 0) > 0]
    if share >= 0.6 and mine <= 0:
        ms = float(np.median(times))
        nv = note_value(ms, bpm)
        return (f"{share * 100:.0f}% of your references have audible delay repeats after phrases; yours doesn't.",
                f"Add a delay send ({ms:.0f} ms{', ' + nv + ' at your tempo' if nv else ''}), ducked under the dry vocal so the repeats "
                "only show up in the gaps.")
    if share <= 0.25 and mine > 0:
        return (f"Your vocal has audible delay repeats ({mine:.0f} ms); only {share * 100:.0f}% of your references do.",
                "Pull the delay back or duck it harder, unless the repeats are part of the hook.")
    if mine > 0 and times:
        return f"Delay repeats at {mine:.0f} ms (references with delay: around {np.median(times):.0f} ms).", ""
    return "", ""


def _off_by(res: "StageResult") -> float:
    """How far a stage is outside its range, in widths of that range, for ranking."""
    if res.eq_curve is not None:
        c = res.eq_curve[res.eq_curve["hz"] >= 150]        # rumble measures big but hardly shows in a mix
        return float(np.maximum(np.maximum(c["yours"] - c["hi"], c["lo"] - c["yours"]), 0).max() / 8) if len(c) else 0.0
    out = [max(m.yours - m.hi, m.lo - m.yours) / max(m.hi - m.lo, 2 * m.metric.floor) for m in res.metrics if m.direction in ("higher", "lower")]
    return max(out, default=0.0) * (0.7 if res.stage.rough else 1.0)


def _move(res: "StageResult", extra: float = 0.0) -> Move:
    way = next((m.direction for m in res.metrics if m.direction in ("higher", "lower")), "")
    title = TITLES.get((res.stage.key, way)) or {"eq": "Shape the tone", "words": "Get the words back",
                                                 "space": "Clean up the reverb"}.get(res.stage.key, res.stage.title)
    ev = " · ".join(f"{m.metric.label}: you {m.fmt(m.yours)}, aim for {m.fmt(m.lo)} to {m.fmt(m.hi)}" for m in res.metrics
                    if m.direction in ("higher", "lower"))
    return Move(res.stage.key, title, res.summary, res.moves[:3], LISTEN.get(res.stage.key, ""), ev, _off_by(res) + extra)


def _dial_summary(stage: Stage, off: list["MetricResult"], sound: Sound) -> str:
    """What's off against the sound you picked, in words."""
    want = WANTS[stage.key][sound.choice(stage.key)]
    if not off:
        return f"You're after {want}, and that's what you have."
    if stage.key == "level" and off[0].direction == "lower" and sound.choice("level") == LOW:
        return "This is past understated: it's quieter against the music than nearly all your references, so it reads as buried."
    return f"You're after {want}. Yours has " + " and ".join(m.metric.higher if m.direction == "higher" else m.metric.lower for m in off) + " than that."


def build_vocal_chain(yours: dict, refs: list[dict], pins: set[str], bpm: float | None = None, sound: Sound | None = None) -> VocalChainReport:
    """`yours` and each of `refs`: {(feature, band): value}. `pins`: stage keys that are never flagged.
    `sound`: the vocal you're after, which replaces the references on the stages it sets."""
    measured = any(f.startswith("vc_") for f, _b in yours)
    refs = [r for r in refs if any(f.startswith("vc_") for f, _b in r)]
    results, weight = [], {}
    for stage in STAGES:
        named = bool(sound) and sound.choice(stage.key) != "refs"
        pinned = stage.key in pins and not (sound and stage.key in DIAL_BY_KEY)
        if stage.key == "words":
            why, moves, weight["words"] = words_trouble(sound, yours) if sound else ("", [], 0.0)
            known = sound and ("csi", "") in yours and len(sound.values("csi"))
            results.append(StageResult(stage, DIFFERS if moves else IN_LINE if known else NOT_MEASURED,
                                       why or ("The words come through as well as in your references." if known else ""), moves))
            continue
        if stage.key == "eq":
            moves, curve, differs = eq_moves(yours, refs)
            verdict = NOT_MEASURED if curve is None else PINNED if pinned else DIFFERS if differs else IN_LINE
            summary = ("Your vocal's tone sits inside your references' range." if verdict == IN_LINE else
                       "Your vocal's tone differs from your vocal references in a few places." if differs else "")
            results.append(StageResult(stage, verdict, summary, [] if pinned else moves, [], curve))
            continue
        metrics = [_metric(m, yours, refs, sound, stage.key) for m in stage.metrics]
        usable = [m for m in metrics if m.direction not in ("none", "unsure")]
        off = [m for m in usable if m.direction in ("higher", "lower")]
        extra_find, extra_move = _delay_note(yours, refs, bpm) if stage.key == "space" else ("", "")
        wrong, cure, weight[stage.key] = return_trouble(yours, bpm) if stage.key == "space" and sound else ([], [], 0.0)
        unsure = [m for m in metrics if m.direction == "unsure"]
        if not usable and not (extra_find and not sound):
            results.append(StageResult(stage, NOT_MEASURED, UNSURE if unsure else NO_REVERB if stage.key == "space" and measured else "", [], metrics))
            continue
        moves = [m.metric.fix_higher if m.direction == "higher" else m.metric.fix_lower for m in off]
        against = [f"{m.metric.label}: {m.metric.higher if m.direction == 'higher' else m.metric.lower} than your references" for m in off]
        if named or cure:
            if stage.key == "level" and off and off[0].direction == "lower":
                short = off[0].lo - off[0].yours
                moves = [f"Raise the vocal {min(6, max(1, round(short + (sound.choice('level') == LOW))))} dB."
                         + (" That's still a quiet vocal next to your references." if sound.choice("level") == LOW else "")]
            summary = _dial_summary(stage, off, sound) if named else ". ".join(against or ["Inside your references' range"]) + "."
            if wrong:
                text = " and ".join([", ".join(wrong[:-1]), wrong[-1]] if len(wrong) > 1 else wrong)
                summary += f" {text[0].upper() + text[1:]}."
            summary += f" {extra_find}" if extra_find else ""
            moves = [x for x in moves if x] + cure + ([extra_move] if extra_move else [])
            verdict = DIFFERS if off or cure else IN_LINE
        elif off or extra_move:
            summary = ". ".join(against + ([extra_find] if extra_find else [])) + "."
            moves = [x for x in moves if x] + ([extra_move] if extra_move else [])
            verdict = PINNED if pinned else DIFFERS
            if pinned:
                summary = "Your style, so not flagged. " + summary
                moves = []
        else:
            verdict, moves = (PINNED if pinned else IN_LINE), []
            summary = "Inside your references' range." + (f" {extra_find}" if extra_find else "")
        results.append(StageResult(stage, verdict, summary, moves, metrics))
    n = max((m.n for r in results for m in r.metrics if m.n), default=0)   # some metrics only apply to some songs
    report = VocalChainReport(results, n, _headline(results, n, measured), measured)
    if sound and measured:
        shown = {m.metric.feature: m.yours for r in results for m in r.metrics if m.direction != "unsure"}
        off = {r.stage.key for r in results if any(m.direction in ("higher", "lower") for m in r.metrics)}
        report.dials = [sound.view(k, shown.get(next(iter(d.features))), refs) for k, d in DIAL_BY_KEY.items()]
        for v in report.dials:
            v.off = v.dial.key in off
        report.moves = merge_moves([_move(r, weight.get(r.stage.key, 0.0)) for r in results if r.verdict == DIFFERS and r.moves])
        if report.top:
            report.headline = "To get the vocal you're after: " + ", then ".join(m.title[0].lower() + m.title[1:] for m in report.top) + "."
        elif not report.moves:
            report.headline = "Your vocal has the sound you're after, and nothing is getting in its way."
    return report


def _headline(results: list[StageResult], n_refs: int, measured: bool) -> str:
    if not measured:
        return "This version's vocal hasn't been measured for the vocal chain yet."
    if n_refs < 2:
        return "Measure at least 2 vocal references to compare your vocal chain against."
    off = [r.stage.title if r.stage.key == "eq" else r.stage.title.lower() for r in results if r.verdict == DIFFERS]
    if not off:
        return "Your vocal chain sits inside your references' range at every stage."
    return "Start with " + off[0] + (", then " + ", ".join(off[1:]) if len(off) > 1 else "") + "."
