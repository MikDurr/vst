"""Your vocal chain against your vocal references, stage by stage in the order a chain runs:
tuning, EQ, compression, de-essing, saturation, space, width, vocoder and harmonies.

Each stage says whether your vocal sits inside the references' range (their middle 80%),
and if not, which way to move and roughly how far. Stages you've pinned as 'my style'
(say, hard tuning and a vocoder) are still shown, but never flagged.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

IN_LINE, DIFFERS, PINNED, NOT_MEASURED = "in line", "differs", "your style", "not measured"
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
        Metric("vox_tail_level", "Reverb level", "dB", 2.0, "a wetter vocal", "a drier vocal",
               "Turn the vocal reverb return down, or duck it under the dry vocal.",
               "Turn the vocal reverb return up, or add a short plate under the main reverb."),
        Metric("vox_tail_decay", "Reverb length (how slowly it fades)", "dB/s", 5.0, "a longer reverb tail", "a shorter reverb tail",
               "Shorten the reverb decay, or high-pass and duck the return so the tail clears faster.",
               "Lengthen the reverb decay a little, or add a pre-delayed hall behind the main reverb."),
    )),
    Stage("width", "Width", "How wide the vocal is: doubles, harmonies panned out, stereo wideners.", (
        Metric("vc_width", "Width", "dB", 2.0, "a wider vocal", "a narrower, more centred vocal",
               "Keep the lead more centred: pull the doubles' level down or narrow the widener.",
               "Widen it: add tight doubles panned left and right, or a subtle widener (pitch-shifted, short delays) on a parallel bus."),
    )),
    Stage("vocoder", "Vocoder and harmonies", "How chord-like the vocal is. Vocoders and stacked harmonies ring several notes at once.", (
        Metric("vc_chordal", "Notes at once", "notes", 0.4, "more chord-like (vocoder or harmony stacks)", "more of a single line",
               "Thin the stack: fewer harmony layers or a lower vocoder blend under the lead.",
               "Add a vocoder or harmony stack under the lead, blended low."),
    ), rough=True),
)
STAGE_KEYS = [s.key for s in STAGES]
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
    direction: str   # "higher" | "lower" | "ok" | "none"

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


def _stats(vals: list[float]) -> tuple[float, float, float]:
    a = np.asarray(vals, dtype=float)
    return float(np.percentile(a, 10)), float(np.median(a)), float(np.percentile(a, 90))


def _metric(m: Metric, yours: dict, refs: list[dict]) -> MetricResult:
    y = yours.get((m.feature, ""))
    vals = [r[(m.feature, "")] for r in refs if (m.feature, "") in r and np.isfinite(r[(m.feature, "")])]
    if y is None or len(vals) < 2:
        return MetricResult(m, y, None, None, None, len(vals), "none")
    lo, med, hi = _stats(vals)
    if y > hi and y - med >= m.floor:
        d = "higher"
    elif y < lo and med - y >= m.floor:
        d = "lower"
    else:
        d = "ok"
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
        rows.append({"band": b, "hz": _hz(b), "yours": yours[("vc_ltas", b)], "lo": lo, "med": med, "hi": hi})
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
        span = f"around {_pretty(centre)}" if lo_hz == hi_hz else f"{_pretty(lo_hz)}-{_pretty(hi_hz)}"
        verb = "Cut" if r["sign"] > 0 else "Boost"
        shape = "shelf" if centre >= 10000 or centre <= 120 else "bell"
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
    mine = yours.get(("vc_delay_ms", ""), 0) or 0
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


def build_vocal_chain(yours: dict, refs: list[dict], pins: set[str], bpm: float | None = None) -> VocalChainReport:
    """`yours` and each of `refs`: {(feature, band): value}. `pins`: stage keys that are 'my style'."""
    measured = any(f.startswith("vc_") for f, _b in yours)
    refs = [r for r in refs if any(f.startswith("vc_") for f, _b in r)]
    results = []
    for stage in STAGES:
        pinned = stage.key in pins
        if stage.key == "eq":
            moves, curve, differs = eq_moves(yours, refs)
            verdict = NOT_MEASURED if curve is None else PINNED if pinned else DIFFERS if differs else IN_LINE
            summary = ("Your vocal's tone sits inside your references' range." if verdict == IN_LINE else
                       "Your vocal's tone differs from your vocal references in a few places." if differs else "")
            results.append(StageResult(stage, verdict, summary, [] if pinned else moves, [], curve))
            continue
        metrics = [_metric(m, yours, refs) for m in stage.metrics]
        usable = [m for m in metrics if m.direction != "none"]
        off = [m for m in usable if m.direction in ("higher", "lower")]
        extra_find, extra_move = _delay_note(yours, refs, bpm) if stage.key == "space" else ("", "")
        if not usable:
            results.append(StageResult(stage, NOT_MEASURED, "", [], metrics))
            continue
        if off or extra_move:
            parts = [f"{m.metric.label}: {m.metric.higher if m.direction == 'higher' else m.metric.lower} than your references"
                     for m in off]
            summary = ". ".join(parts + ([extra_find] if extra_find else [])) + "."
            moves = [m.metric.fix_higher if m.direction == "higher" else m.metric.fix_lower for m in off]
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
    return VocalChainReport(results, n, _headline(results, n, measured), measured)


def _headline(results: list[StageResult], n_refs: int, measured: bool) -> str:
    if not measured:
        return "This version's vocal hasn't been measured for the vocal chain yet."
    if n_refs < 2:
        return "Measure at least 2 vocal references to compare your vocal chain against."
    off = [r.stage.title if r.stage.key == "eq" else r.stage.title.lower() for r in results if r.verdict == DIFFERS]
    if not off:
        return "Your vocal chain sits inside your references' range at every stage."
    return "Start with " + off[0] + (", then " + ", ".join(off[1:]) if len(off) > 1 else "") + "."
