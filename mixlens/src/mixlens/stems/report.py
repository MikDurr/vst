"""From measurements to at most three findings: rank by amount over range x share of the song x
confidence, keep one finding per problem, and write them out as plain text. Vocal rides (`rides.py`) are listed
after them and don't take one of the three places."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import yaml

from mixlens.config import Config
from mixlens.stems.background import loud_note
from mixlens.stems.clashes import Clash, pair_clashes
from mixlens.stems.fixes import Fix, cap, for_clash, for_zone, hz, hz_range, the
from mixlens.stems.loader import GroupSet, load_group_set
from mixlens.stems.rides import RideReport, RideSettings, find_rides, measure, read_ride_settings, render_rides
from mixlens.stems.zones import (BUILDUP, CULPRIT, EPS, HIGH, LOW, MEDIUM, MIXED, PAIR, Spectra, ZoneResult, compute_spectra,
                                 ltas_db, merge, windows, zone_results)

WEIGHT = {HIGH: 1.0, MEDIUM: 0.7, LOW: 0.4}
CLASH = "clash"
NOTHING = "Nothing stands out, trust your ears."


@dataclass
class Settings:
    """What stuck mode reads from song.yaml: tempo, bar numbering, sections (in bars) and `vocal_rides`."""
    song: str = ""
    bpm: float | None = None
    beats_per_bar: int = 4
    first_bar: int = 1
    sections: dict[str, tuple[int, int]] = field(default_factory=dict)
    instrumental: bool = False
    rides: RideSettings = field(default_factory=RideSettings)
    file: Path | None = None      # the song.yaml it came from, which is also where the page saves


@dataclass
class Finding:
    title: str
    verdict: str                  # the plain-language verdict line
    mute: str                     # the mute test, in one line
    fix: Fix
    confidence: str
    first: int
    last: int
    low: float
    high: float
    groups: list[str]
    score: float
    details: list[str]
    kind: str = MIXED             # the zone verdict, or CLASH
    also: list[tuple[int, int]] = field(default_factory=list)   # other bars with the same problem

    @property
    def where(self) -> str:
        """The bars it covers, e.g. "bars 29-44, also 5-12"."""
        spans = [f"{a}-{b}" if a != b else str(a) for a, b in [(self.first, self.last), *sorted(self.also)]]
        return ("bar " if self.first == self.last else "bars ") + spans[0] + (", also " + ", ".join(spans[1:]) if self.also else "")


@dataclass
class Report:
    song: str
    version: str
    groups: list[str]
    first_bar: int
    last_bar: int
    findings: list[Finding]
    notes: list[str]
    background: list[str] = field(default_factory=list)   # there, but not judged
    rides: RideReport | None = None                       # None without a vocal group
    skipped: str = ""                                     # why there are no findings, when they weren't looked for


def read_settings(folder: Path) -> Settings:
    """song.yaml from the bounce folder or the folder above it. Sections come from `section_bars` (bars, as
    typed), or from `sections` (seconds, as the app stores them) converted with the tempo."""
    for d in (folder, folder.parent):
        p = d / "song.yaml"
        if p.exists():
            data = yaml.safe_load(p.read_text()) or {}
            s = Settings(str(data.get("song") or ""), float(data["bpm"]) if data.get("bpm") else None,
                         int(data.get("beats_per_bar") or 4), int(data.get("first_bar") or 1), {}, bool(data.get("instrumental")),
                         read_ride_settings(data.get("vocal_rides")), p)
            s.sections = {n: (int(a), int(b)) for n, (a, b) in (data.get("section_bars") or {}).items()}
            if not s.sections and s.bpm and data.get("sections"):
                bar = s.beats_per_bar * 60.0 / s.bpm
                s.sections = {n: (int(a // bar) + 1, max(int(a // bar) + 1, int(np.ceil(b / bar)))) for n, (a, b) in data["sections"].items()}
            return s
    return Settings()


def parse_bars(text: str) -> tuple[int, int] | None:
    """"61-76" or "61" as (first, last); None when blank."""
    if not text.strip():
        return None
    a, _dash, b = text.replace(" ", "").replace("–", "-").partition("-")
    if not a.isdigit() or (_dash and not b.isdigit()) or int(b or a) < int(a):
        raise ValueError(f"Bars should look like 61-76, not {text}.")
    return int(a), int(b or a)


def _own_share(sp: Spectra, i: int, first: int, last: int) -> dict[str, float]:
    """Each part's energy in zone `i` over those bars, as a share of its own energy across all zones."""
    m = (sp.bar_of_frame >= first) & (sp.bar_of_frame <= last)
    return {n: float(sp.zone[n][i, m].sum() / (sp.zone[n][:, m].sum() + EPS)) for n in sp.names}


def _peaks(sp: Spectra, r: ZoneResult) -> dict[str, float]:
    """The 1/3-octave centre inside the zone where each part is strongest over those bars."""
    m = (sp.bar_of_frame >= r.window.first) & (sp.bar_of_frame <= r.window.last)
    ks = [k for k, (_lo, c, _hi) in enumerate(sp.edges) if r.low <= c < r.high]
    return {n: sp.edges[ks[int(np.argmax(sp.band[n][ks][:, m].sum(axis=1)))]][1] for n in sp.names} if ks else {}


def _pct(shares, k=3) -> str:
    return ", ".join(f"{n.replace('_', ' ')} {s * 100:.0f}%" for n, s in shares[:k])


def _mute_line(mute) -> str:
    return "Mute test: it drops " + ", ".join(f"{d:.1f} dB without {the(n)}" for n, d in mute[:3]) + "."


def zone_finding(r: ZoneResult, sp: Spectra, total_bars: int) -> Finding:
    own = _own_share(sp, [z["name"] for z in sp.zones].index(r.zone), r.window.first, r.window.last)
    fix = for_zone(r, own, _peaks(sp, r))
    where = f"the {r.zone} range ({hz_range(r.low, r.high)})"
    names = [n for n, _s in r.shares]
    title, verdict = {
        CULPRIT: (f"Too much of {the(names[0])} in {where}",
                  f"One culprit: {_pct(r.shares, 1)} of it."),
        BUILDUP: (f"Buildup in {where}", f"No single culprit. {cap(_pct(r.shares))}."),
        PAIR: (f"{cap(names[0])} and {names[1]} fight in {where}", f"Two parts share it: {_pct(r.shares, 2)}."),
        MIXED: (f"{cap(where)} is crowded", f"No clear pattern: {_pct(r.shares)}."),
    }[r.verdict]
    details = [f"{r.window.label}: {r.verdict}, n_eff {r.n_eff:.1f}, "
               + (f"{r.excess_db:+.1f} dB against its usual level" if r.ref_excess_db is None or r.excess_db != r.ref_excess_db
                  else f"{r.excess_db:+.1f} dB over your references"),
               "Shares: " + _pct(r.shares, len(r.shares)),
               "Mute test (dB the zone drops without each part): " + ", ".join(f"{n} {d:.1f}" for n, d in r.mute_db)]
    if r.ref_excess_db is not None:
        details.append(f"Against your references' tone range: {r.ref_excess_db:+.1f} dB")
    score = max(r.excess_db, 0.5) * r.window.bars / total_bars * WEIGHT[r.confidence]
    return Finding(title, verdict, _mute_line(r.mute_db), fix, r.confidence, r.window.first, r.window.last, r.low, r.high,
                   names[:3], score, details, r.verdict)


def clash_finding(c: Clash, total_bars: int, cfg: Config) -> Finding:
    rng = hz_range(c.low, c.high)
    conf = HIGH if c.score >= cfg.get("stuck.clash_min", 0.45) + 0.15 else MEDIUM
    if c.kick_bass:
        title = f"Kick and bass collide at {rng}"
        verdict = f"Right after each kick, the kick and the bass are about as loud as each other there (clash {c.score:.2f})."
    else:
        title = f"{cap(c.a)} and {c.b} clash at {rng}"
        verdict = f"Both play at about the same level there, near the top of the mix (clash {c.score:.2f})."
    amount = cfg.get("stuck.clash_amount_db", 3.0) * c.score / cfg.get("stuck.clash_min", 0.45)
    details = [f"bars {c.first}-{c.last}, {hz(c.low)} to {hz(c.high)}: clash {c.score:.2f} over {c.cells} band-bars",
               "Own energy in this range: " + ", ".join(f"{n} {s * 100:.0f}%" for n, s in c.own_share.items())]
    return Finding(title, verdict, "", for_clash(c), conf, c.first, c.last, c.low, c.high, [c.a, c.b],
                   amount * c.bars / total_bars * WEIGHT[conf], details, CLASH)


def _overlaps(f: Finding, g: Finding) -> bool:
    return f.first <= g.last and g.first <= f.last and f.low < g.high and g.low < f.high


def choose(findings: list[Finding], n: int) -> list[Finding]:
    """The top `n`, one per problem. The same fix in the same range elsewhere in the song is noted on the
    better finding ("also bars 5-12") instead of taking a second slot."""
    out: list[Finding] = []
    for f in sorted(findings, key=lambda f: -f.score):
        same = next((g for g in out if f.low < g.high and g.low < f.high and set(f.fix.cut) & set(g.fix.cut)), None)
        if same:
            if not _overlaps(f, same) and set(f.fix.cut) == set(same.fix.cut):
                same.also.append((f.first, f.last))
            continue
        if len(out) < n:
            out.append(f)
    return out


def update_rides(rep: Report, want: RideSettings, cfg: Config, bars: tuple[int, int] | None = None) -> None:
    """Work the rides out again with these settings, from what's already measured. A ride up says so when a clash
    in the same bars may be why the vocal sinks."""
    rep.rides = rides = find_rides(rep.rides.drift, cfg, want, bars)
    for r in (r for r in rides.rides if r.move > 0):
        for k, f in enumerate(rep.findings, 1):
            spans = [(f.first, f.last), *f.also]
            if f.kind == CLASH and set(f.groups) & set(rides.drift.vocals) and any(a <= r.last and r.first <= b for a, b in spans):
                r.notes.append(f"Finding {k} is a clash with the vocal in the same bars. If you fix that first, you may need less than this.")
                break


def analyze(gs: GroupSet, cfg: Config, settings: Settings, bars: tuple[int, int] | None = None, ref_envelopes=None) -> Report:
    """Everything after loading: spectra, zones, clashes, then the top findings."""
    if not settings.bpm:
        from mixlens.dsp.structure import estimate_tempo
        settings.bpm = estimate_tempo(gs.dry.mean(axis=0), gs.sr) or 120.0
        gs.notes.append(f"No tempo given, so bar numbers use a detected {settings.bpm:.0f} BPM. Set the BPM if they look off.")
    sp = compute_spectra(gs, cfg, settings.bpm, settings.beats_per_bar, settings.first_bar)
    ws = windows(sp, settings.sections, cfg.get("stuck.window_bars", 4))
    refx = _ref_excess(sp, ref_envelopes) if ref_envelopes else None
    bar_s = settings.beats_per_bar * 60.0 / settings.bpm
    drift = measure(gs, cfg, settings.rides.vocal_groups, bar_s, settings.first_bar, list(settings.sections.values()))
    skipped = ""
    if drift and len(drift.music) == 1:
        skipped = ("Only the vocal rides were checked. The music is all in one file, so there's no telling which part crowds a range. "
                   "Bounce it as separate groups to check that too.")
    if len(ws) < 3 and refx is None and not skipped:
        gs.notes.append("These bounces cover too few bar ranges to tell what's normal for this song, and it has no measured "
                        "references, so everything below is about how the parts share each range, at lower confidence.")
    if gs.background is not None and (loud := loud_note(gs.background, gs.sr, sp, cfg)):
        gs.notes.append(loud)
    total_bars = sp.last_bar - sp.first_bar + 1
    zs = [] if skipped else merge(zone_results(sp, ws, cfg, refx))
    found = []
    for r in zs:
        f = zone_finding(r, sp, total_bars)
        if bars:
            f.first, f.last = max(f.first, bars[0]), min(f.last, bars[1])
            if f.first > f.last:
                continue
        found.append(f)
    best_per_pair: dict[frozenset, Clash] = {}
    for c in [] if skipped else pair_clashes(sp, gs, cfg, bars):
        best_per_pair.setdefault(frozenset((c.a, c.b)), c)
    found += [clash_finding(c, total_bars, cfg) for c in best_per_pair.values()]
    findings = choose(found, cfg.get("stuck.max_findings", 3))
    rep = Report(gs.song or settings.song, gs.version, list(gs.groups), sp.first_bar, sp.last_bar, findings, gs.notes,
                 gs.background_names, RideReport(drift) if drift else None, skipped)
    if drift:
        update_rides(rep, settings.rides, cfg, bars)
    return rep


def _ref_excess(sp: Spectra, envelopes: dict):
    """How far the full mix's zone sits over the references' p90, for a bar range (frames mask)."""
    p90 = np.array([getattr(envelopes.get(("ltas", f"{c:.1f}Hz")), "p90", np.nan) for _lo, c, _hi in sp.edges])
    if not np.isfinite(p90).any():
        return None

    def excess(i: int, mask: np.ndarray) -> float | None:
        z = sp.zones[i]
        ks = [k for k, (_lo, c, _hi) in enumerate(sp.edges) if z["low"] <= c < z["high"] and np.isfinite(p90[k])]
        if not ks:
            return None
        lv = ltas_db(sp.total_band[:, mask].mean(axis=1), sp.edges)
        return float(np.mean(lv[ks] - p90[ks]))
    return excess


def run(folder: str | Path, cfg: Config, version: str | None = None, bars: tuple[int, int] | None = None,
        ref_envelopes=None, bpm: float | None = None, settings: Settings | None = None) -> Report:
    """Load a folder of group bounces and analyze it, with the folder's song.yaml unless given `settings`."""
    folder = Path(folder)
    settings = settings or read_settings(folder)
    if bpm:
        settings.bpm = bpm
    bar_s = settings.beats_per_bar * 60.0 / settings.bpm if settings.bpm else None
    return analyze(load_group_set(folder, cfg, version, bar_s, settings.first_bar), cfg, settings, bars, ref_envelopes)


def render_text(rep: Report, details: bool = False) -> str:
    """The findings as plain text, with the raw numbers only when `details` is on."""
    head = " ".join(x for x in (rep.song, rep.version) if x) or "This mix"
    out = [f"{head}: bars {rep.first_bar}-{rep.last_bar}, groups: {', '.join(rep.groups)}"
           + (f", background: {', '.join(rep.background)}" if rep.background else ""), ""]
    out += [f"Note: {n}" for n in rep.notes] + ([""] if rep.notes else [])
    if not rep.findings:
        out += [rep.skipped or NOTHING, ""]
    for k, f in enumerate(rep.findings, 1):
        out.append(f"{k}. {f.title}, {f.where} ({f.confidence} confidence)")
        out += [f"   {line}" for line in (f.verdict, f.mute) if line]
        out += [f"   Try: {f.fix.text}", f"   Listen for: {f.fix.listen}"]
        if details:
            out += [f"     · {d}" for d in f.details]
        out.append("")
    if rep.rides:
        out += render_rides(rep.rides, details)
    return "\n".join(out).rstrip() + "\n"
