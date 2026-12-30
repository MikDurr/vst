"""Vocal rides: where the vocal drifts from its own usual distance to the music, and how far to move it back.

The vocal is only ever compared with itself in this song, never with references or a fixed level, so a tucked-in
vocal stays tucked in. Turning the whole vocal up or down changes nothing here."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import yaml
from scipy.signal import butter, sosfiltfilt

from mixlens.config import Config
from mixlens.dsp.loudness import momentary_lufs_series
from mixlens.stems.loader import GroupSet
from mixlens.stems.zones import HIGH, MEDIUM

Span = tuple[int, int]                 # first and last bar, inclusive, as in Logic
QUIET, PURPOSE = "quiet", "purpose"    # why a block is left alone
STEADY = "Your vocal keeps a steady distance from the music. Nothing to ride."
HOW = ("Do it with a Gain plugin last on the vocal stack, and automate its gain. Automation you already have is in the bounces, "
       "so these moves go on top of it.")
LISTEN = "The vocal should feel equally tucked in, not clearer."
NO_REVERB = "The reverb isn't counted, because `full` minus `dry` mixes the vocal's reverb with everything else's."


@dataclass
class RideSettings:
    """`vocal_rides` in song.yaml, all optional."""
    target_bars: Span | None = None
    leave_alone: list[Span] = field(default_factory=list)
    vocal_groups: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)      # settings that couldn't be read


@dataclass
class Drift:
    """The vocal against the music, frame by frame: all it takes to work the rides out again without the audio."""
    vocals: list[str]
    music: list[str]
    bar: np.ndarray                    # the bar each frame is in
    use: np.ndarray                    # frames where both really play
    vocal_lu: np.ndarray
    music_lu: np.ndarray
    mid_gap: np.ndarray
    first: int
    last: int
    sections: list[Span]


@dataclass
class Level:
    """Medians over some frames, in LU: the vocal against the music (full and 300 Hz-5 kHz), and each by itself."""
    gap: float
    mid: float
    vocal: float
    music: float
    spread: float = 0.0


@dataclass
class Block:
    first: int
    last: int
    level: Level
    left_alone: str = ""


@dataclass
class Ride:
    first: int
    last: int
    move: float                        # dB, plus is up
    off: float                         # how far the vocal is from its usual spot, plus is sticking out
    mid_off: float
    spread: float
    confidence: str
    why: str
    notes: list[str] = field(default_factory=list)
    wait: str = ""                     # something to fix first, instead of this move
    whole: Span = (0, 0)               # all its bars, when only some of them are shown

    @property
    def weight(self) -> float:
        return abs(self.move) * (self.last - self.first + 1)


@dataclass
class RideReport:
    drift: Drift
    rides: list[Ride] = field(default_factory=list)
    quiet: list[Span] = field(default_factory=list)
    on_purpose: list[Span] = field(default_factory=list)
    target: Level | None = None
    target_bars: Span | None = None
    more: int = 0                      # smaller rides that aren't shown
    message: str = ""                  # said when there are no rides
    notes: list[str] = field(default_factory=list)

    @property
    def compared(self) -> str:
        where = f"where it sits in {bar_list([self.target_bars])}" if self.target_bars else "where your vocal usually sits in this song"
        return f"Compared with {where}, not with your references."


def read_ride_settings(raw) -> RideSettings:
    """`vocal_rides` as typed in song.yaml. Anything unreadable is skipped and said, never a crash."""
    s = RideSettings()
    if not isinstance(raw, dict):
        s.problems += ["`vocal_rides` in song.yaml isn't laid out as settings, so it was skipped."] if raw else []
        return s

    def span(v) -> Span | None:
        ok = isinstance(v, (list, tuple)) and len(v) == 2 and all(type(x) is int for x in v) and 1 <= v[0] <= v[1]
        return (v[0], v[1]) if ok else None

    if raw.get("target_bars") is not None:
        s.target_bars = span(raw["target_bars"])
        s.problems += [] if s.target_bars else ["`target_bars` in song.yaml should look like [13, 28], so it was skipped."]
    alone = raw.get("leave_alone") or []
    alone = [alone] if span(alone) else alone if isinstance(alone, list) else [None]      # one range without the outer brackets is fine
    s.leave_alone = [x for x in map(span, alone) if x]
    s.problems += [] if len(s.leave_alone) == len(alone) else ["`leave_alone` in song.yaml should look like [[89, 108]], so part of it was skipped."]
    names = raw.get("vocal_groups") or []
    s.vocal_groups = [str(n) for n in ([names] if isinstance(names, str) else names)]
    return s


def save_ride_settings(yml: Path, target_bars: Span | None, leave_alone: list[Span]) -> None:
    """Write the two choices made on the page to song.yaml, keeping everything else in it."""
    data = (yaml.safe_load(yml.read_text()) if yml.exists() else None) or {}
    rides = data["vocal_rides"] if isinstance(data.get("vocal_rides"), dict) else {}
    rides |= {"target_bars": list(target_bars) if target_bars else None, "leave_alone": [list(s) for s in leave_alone]}
    data["vocal_rides"] = {k: v for k, v in rides.items() if v}
    if not data["vocal_rides"]:
        del data["vocal_rides"]
    yml.write_text(yaml.dump(data, sort_keys=False, allow_unicode=True))


def _plain(name: str) -> str:
    return re.sub(r"[\s_-]+", " ", name.lower()).strip()


def vocal_names(names: list[str], cfg: Config, chosen: list[str] = ()) -> list[str]:
    """The groups that are vocals: the ones song.yaml names, or any with a vocal word in its name."""
    if chosen:
        return [n for n in names if _plain(n) in {_plain(c) for c in chosen}]
    words = set(cfg.get("stuck.rides.vocal_words", []))
    return [n for n in names if words & set(re.findall(r"[a-z]+", n.lower()))]


def _loudness(x: np.ndarray, sr: int) -> tuple[np.ndarray, np.ndarray]:
    """(times, momentary LUFS). Measured at a set level and shifted back, because the meter reads silence as
    -70, which would pass for singing under a vocal that's been turned far down."""
    rms = float(np.sqrt(np.mean(np.square(x, dtype=np.float64)))) or 1.0
    t, lufs = momentary_lufs_series(x / rms, sr)
    return t, lufs + 20 * np.log10(rms)


def _mids(x: np.ndarray, sr: int, cfg: Config) -> np.ndarray:
    lo, hi = cfg.get("stuck.rides.mid_hz", [300, 5000])
    return sosfiltfilt(butter(4, [lo, hi], "bandpass", fs=sr, output="sos"), x)


def make_spans(first: int, last: int, sections: list[Span], leave_alone: list[Span], size: int) -> list[Span]:
    """Blocks of `size` bars, counted afresh from each section, and cut where a left-alone range begins or ends."""
    inside = lambda bars: {b for b in bars if first < b <= last}
    starts = sorted({first} | inside(x for a, b in sections for x in (a, b + 1)))
    grid = {b for s, e in zip(starts, [*starts[1:], last + 1]) for b in range(s, e, size)}
    cuts = sorted(grid | inside(x for a, b in leave_alone for x in (a, b + 1)))
    return [(a, b - 1) for a, b in zip(cuts, [*cuts[1:], last + 1])]


def _round(x: float) -> float:
    """To the nearest 0.5 dB, halves up."""
    return float(np.floor(abs(x) * 2 + 0.5) / 2 * np.sign(x))


def _amount(x: float) -> str:
    return f"{abs(_round(x)):g} dB"


def _why(vocal: float, music: float, off: float) -> str:
    """Which of the two moved. `vocal` and `music`: how far each is from its own usual level."""
    if (vocal - music) * off <= 0:     # medians of a gap and of its two sides can disagree when neither moves much
        return "The distance between them shifts here, though neither moves much by itself."
    louder = lambda x: "louder" if x > 0 else "quieter"
    if abs(vocal) >= 2 * abs(music):
        return f"The vocal itself is {_amount(vocal)} {louder(vocal)} here."
    if abs(music) >= 2 * abs(vocal):
        moved = f"is {_amount(music)} louder" if music > 0 else f"drops {_amount(music)}"
        return f"The music {moved} here and the vocal {'stays put' if abs(vocal) < 1 else 'moves much less'}."
    return f"Both move here: the vocal is {_amount(vocal)} {louder(vocal)} and the music is {_amount(music)} {louder(music)}."


def _ride(blocks: list[Block], moves: list[float], target: Level, cfg: Config, clashes_checked: bool) -> Ride:
    """One ride over neighbouring blocks that move the same way."""
    get = lambda k, d: cfg.get(f"stuck.rides.{k}", d)
    mid_of = lambda f: float(np.median([f(b.level) for b in blocks]))
    off, mid = mid_of(lambda v: v.gap) - target.gap, mid_of(lambda v: v.mid) - target.mid
    apart = max(abs((b.level.gap - target.gap) - (b.level.mid - target.mid)) for b in blocks)
    spread = max(b.level.spread for b in blocks)
    notes = []
    if off < -get("far_off_db", 4.0):
        notes.append("The rest may be something covering it, so " + ("check the clashes." if clashes_checked else
                     "bounce the music as separate groups to check for clashes."))
    elif off > get("far_off_db", 4.0):
        notes.append("It's further out than that, but do this much first and listen.")
    if spread > get("jumpy_db", 8.0):
        notes.append("The level jumps around inside these bars, so even out the phrases first.")
    sure = apart <= get("agree_db", 1.0) and spread <= get("steady_db", 5.0)
    return Ride(blocks[0].first, blocks[-1].last, _round(float(np.median(moves))), off, mid, spread, HIGH if sure else MEDIUM,
                _why(mid_of(lambda v: v.vocal) - target.vocal, mid_of(lambda v: v.music) - target.music, off), notes,
                whole=(blocks[0].first, blocks[-1].last))


def _move(level: Level, target: Level, cfg: Config) -> float:
    """How far to move a block, or 0 when it's close enough or only the lows or highs of the music changed."""
    get = lambda k, d: cfg.get(f"stuck.rides.{k}", d)
    off, mid = level.gap - target.gap, level.mid - target.mid
    if abs(off) < get("tolerance_db", 1.5) or abs(mid) < get("mid_min_db", 1.0) or off * mid < 0:
        return 0.0
    return _round(-np.sign(off) * min(get("strength", 0.75) * min(abs(off), abs(mid)), get("max_db", 3.0)))


def _join(spans: list[Span]) -> list[Span]:
    out: list[Span] = []
    for a, b in sorted(spans):
        if out and a <= out[-1][1] + 1:
            out[-1] = (out[-1][0], max(b, out[-1][1]))
        else:
            out.append((a, b))
    return out


def measure(gs: GroupSet, cfg: Config, vocal_groups: list[str], bar_s: float, first_bar: int = 1, sections: list[Span] = ()) -> Drift | None:
    """The slow part, from the audio. None when there's no vocal, or nothing but vocals."""
    get = lambda k, d: cfg.get(f"stuck.rides.{k}", d)
    names = vocal_names(list(gs.groups), cfg, vocal_groups)
    rest = [k for k in gs.groups if k not in names]
    if not names or not rest:
        return None
    vocal, music = sum(gs.groups[k] for k in names), sum(gs.groups[k] for k in rest) + (0 if gs.background is None else gs.background)
    t, v = _loudness(vocal, gs.sr)
    m = _loudness(music, gs.sr)[1]
    mid = _loudness(_mids(vocal, gs.sr, cfg), gs.sr)[1] - _loudness(_mids(music, gs.sr, cfg), gs.sr)[1]
    use = (v >= v.max() - get("active_lu", 20.0)) & (m >= np.percentile(m, 95) - get("music_lu", 25.0))
    bar, last = first_bar + np.floor(t / bar_s).astype(int), first_bar + int(np.ceil(gs.seconds / bar_s)) - 1
    return Drift(names, rest, bar, use, v, m, mid, first_bar, last, list(sections))


def find_rides(d: Drift, cfg: Config, want: RideSettings, bars: Span | None = None) -> RideReport:
    """The rides, from the measurements. Instant, so the page can redo it whenever a setting changes.
    `bars` only limits what's shown."""
    get = lambda k, x: cfg.get(f"stuck.rides.{k}", x)
    rep = RideReport(d, target_bars=want.target_bars, notes=list(want.problems))
    gone = [n for n in want.vocal_groups if _plain(n) not in {_plain(k) for k in d.vocals}]
    if gone:
        rep.notes.append(f"`vocal_groups` in song.yaml lists {', '.join(gone)}, but there's no bounce with that name.")
    gap, last = d.vocal_lu - d.music_lu, d.last

    def level(a: int, b: int, least_s: float) -> Level | None:
        """Medians over the usable frames of bars a to b, or None with too little vocal there."""
        k = d.use & (d.bar >= a) & (d.bar <= b)
        if k.sum() * 0.1 < least_s or not k.any():         # one frame every 0.1 s
            return None
        lo, hi = np.percentile(gap[k], [25, 75])
        return Level(*(float(np.median(x[k])) for x in (gap, d.mid_gap, d.vocal_lu, d.music_lu)), float(hi - lo))

    spans = make_spans(d.first, last, d.sections, want.leave_alone, int(get("block_bars", 4)))
    blocks = [Block(a, b, lv) for a, b in spans if (lv := level(a, b, get("min_active_s", 2.0)))]
    usual = np.median([b.level.vocal for b in blocks]) if blocks else 0.0
    for b in blocks:
        if any(x <= b.first and b.last <= y for x, y in want.leave_alone):
            b.left_alone = PURPOSE
        elif b.level.vocal < usual - get("quiet_part_db", 6.0):
            b.left_alone = QUIET
    left = [b for b in blocks if not b.left_alone]
    shown = lambda ranges: [(a, b) for a, b in ranges if not bars or (a <= bars[1] and b >= bars[0])]
    rep.quiet = shown(_join([(b.first, b.last) for b in blocks if b.left_alone == QUIET]))
    rep.on_purpose = shown(_join([(max(a, d.first), min(b, last)) for a, b in want.leave_alone if a <= last and b >= d.first]))

    rep.target = level(*want.target_bars, 0.0) if want.target_bars else None
    if want.target_bars and not rep.target:
        rep.notes.append(f"There's no vocal over the music in bars {want.target_bars[0]}-{want.target_bars[1]}, so this uses the song's own usual distance.")
        rep.target_bars = None
    if not rep.target and len(left) < 3:
        rep.message = "There isn't enough of the song here to know where your vocal usually sits, so there are no rides."
        return rep
    rep.target = rep.target or Level(*(float(np.median([getattr(b.level, k) for b in left])) for k in ("gap", "mid", "vocal", "music")))

    runs: list[list[tuple[Block, float]]] = []
    for b in left:
        mv = _move(b.level, rep.target, cfg)
        run = runs[-1] if runs else []
        near = [x for _b, x in run] + [mv]
        if mv and run and run[-1][0].last + 1 == b.first and mv * run[-1][1] > 0 and max(near) - min(near) <= get("join_db", 1.0):
            run.append((b, mv))
        elif mv:
            runs.append([(b, mv)])
    rides = [_ride([b for b, _m in r], [x for _b, x in r], rep.target, cfg, len(d.music) > 1) for r in runs]
    if bars:
        rides = [r for r in rides if r.first <= bars[1] and r.last >= bars[0]]
        for r in rides:
            r.first, r.last = max(r.first, bars[0]), min(r.last, bars[1])
    best = sorted(rides, key=lambda r: -r.weight)[:int(get("max_shown", 6))]
    rep.rides, rep.more = sorted(best, key=lambda r: r.first), len(rides) - len(best)
    rep.message = "" if rides else "Nothing to ride in these bars." if bars and runs else STEADY
    return rep


def bar_list(spans: list[Span]) -> str:
    """"bars 25-28 and 49-52"."""
    text = [f"{a}-{b}" if a != b else str(a) for a, b in spans]
    return ("bars " if len(spans) > 1 or "-" in text[0] else "bar ") + (", ".join(text[:-1]) + " and " + text[-1] if len(text) > 1 else text[0])


def render_rides(rep: RideReport, details: bool = False) -> list[str]:
    """The rides as lines of text."""
    out = ["Vocal rides", rep.compared, ""]
    wide = max((len(bar_list([(r.first, r.last)])) for r in rep.rides), default=0)
    for r in rep.rides:
        move = "wait" if r.wait else f"{'up' if r.move > 0 else 'down'} {abs(r.move):g} dB"
        out.append(f"  {bar_list([(r.first, r.last)]):<{wide}}   {move:<11}  {r.wait or r.why}" + ("" if r.wait else f"  ({r.confidence} confidence)"))
        out += [f"  {'':<{wide}}   {'':<11}  {n}" for n in ([] if r.wait else r.notes)]
        if details:
            out.append(f"  {'':<{wide}}   {'':<11}  · {r.off:+.1f} dB from usual, {r.mid_off:+.1f} dB in the mids, spread {r.spread:.1f} dB")
    if rep.message:
        out.append(rep.message)
    out.append("")
    if rep.more:
        out.append(f"{rep.more} smaller one{'s' if rep.more > 1 else ''} not shown.")
    if rep.quiet:
        out.append(f"Left alone: {bar_list(rep.quiet)} (a quieter vocal part).")
    if rep.on_purpose:
        out.append(f"Left alone: {bar_list(rep.on_purpose)} (on purpose, from song.yaml).")
    if any(not r.wait for r in rep.rides):
        out += [HOW, f"Listen for: {LISTEN[0].lower()}{LISTEN[1:]}"]
    if rep.rides or rep.message == STEADY:
        out.append(NO_REVERB)
    out += [f"Note: {n}" for n in rep.notes]
    if details and rep.target:
        out.append(f"  · Vocal: {', '.join(rep.drift.vocals)}. Usual distance from the music: {rep.target.gap:+.1f} LU, {rep.target.mid:+.1f} LU in the mids")
    return out
