"""One fix per finding, in moves that work in Logic or Neutron 4 (spec 4.4). Cuts only, 2-4 dB, never
a boost. Milestone 2 adds the offline test that drops a fix if it doesn't clear the zone by 1 dB, and
the protect / on_purpose rules from song.yaml."""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from mixlens.stems.clashes import Clash, is_bass
from mixlens.stems.loader import REVERB
from mixlens.stems.zones import BUILDUP, CULPRIT, PAIR, ZoneResult

FEEL = {"sub": "deep", "bass": "full", "mud": "warm", "mids": "solid", "presence": "clear", "air": "airy"}


@dataclass
class Fix:
    text: str                 # "Try: ..."
    listen: str               # "Listen for: ..."
    cut: list[str]            # the parts it changes
    centre_hz: float


def hz(f: float) -> str:
    """Rounded the way an EQ readout shows it: 315 Hz, 2.5 kHz."""
    if f >= 1000:
        return f"{f / 1000:.1f} kHz".replace(".0 kHz", " kHz")
    return f"{int(round(f, -1 if f >= 100 else 0))} Hz"


def hz_range(lo: float, hi: float) -> str:
    return f"{hz(lo).removesuffix(' Hz').removesuffix(' kHz') if (lo >= 1000) == (hi >= 1000) else hz(lo)}-{hz(hi)}"


def centre(lo: float, hi: float) -> float:
    return float(np.sqrt(lo * hi))


def cap(text: str) -> str:
    """First letter up, the rest untouched (str.capitalize would turn "Logic" into "logic")."""
    return text[:1].upper() + text[1:]


def the(name: str) -> str:
    return "the reverb" if name == REVERB else f"the {name.replace('_', ' ')}"


def _amount(excess_db: float) -> int:
    return int(np.clip(round(2 + excess_db / 2), 2, 4))


def _cut(name: str, db: int, lo: float, hi: float, at: float) -> str:
    """A cut on one part. The reverb gets a filter on its return where that's the natural move."""
    c = hz(at)
    if name == REVERB:
        if hi <= 500:
            return f"high-pass the reverb return at {hz(round(centre(lo, hi), -1))}"
        if lo >= 6000:
            return f"low-pass the reverb return at {hz(lo)}"
        return f"cut the reverb return {db} dB around {c}"
    return f"cut {the(name)} {db} dB around {c}"


def _less_character(names: list[str], own: dict[str, float]) -> str:
    """Of two parts, the one with less of its own energy in this range loses less of its sound."""
    return min(names, key=lambda n: own.get(n, 1.0))


EQ = "a wide bell in Logic's Channel EQ, or a dynamic band in Neutron 4's EQ so it only cuts when it builds up"


def for_zone(r: ZoneResult, own: dict[str, float], peak: dict[str, float]) -> Fix:
    """Spec 4.4 for a zone verdict. `own`: each part's own energy in this zone, as a share of all of it;
    `peak`: where in the zone each part is strongest (Hz), which is where its cut goes."""
    lo, hi, feel, mid = r.low, r.high, FEEL.get(r.zone, "full"), centre(r.low, r.high)
    names = [n for n, _s in r.shares]
    if r.verdict == CULPRIT:
        g = names[0]
        c = peak.get(g, mid)
        return Fix(cap(f"{_cut(g, _amount(r.excess_db), lo, hi, c)} ({EQ})."),
                   f"The character of {the(g)}. If it thins out, undo half of the cut.", [g], c)
    if r.verdict == BUILDUP:
        a, b = names[:2]
        if REVERB in (a, b):
            other = b if a == REVERB else a
            text = f"{_cut(REVERB, 2, lo, hi, mid)}, then {_cut(other, 2, lo, hi, peak.get(other, mid))}."
        else:
            text = f"{_cut(a, 2, lo, hi, peak.get(a, mid))}, and {the(b)} 2 dB around {hz(peak.get(b, mid))}."
        keep = names[2] if len(names) > 2 else a
        return Fix(cap(text), f"{cap(the(keep))} should still sound {feel}. If not, undo it.", [a, b], mid)
    if r.verdict == PAIR:
        cut = _less_character(names[:2], own)
        keep = names[1] if cut == names[0] else names[0]
        c = peak.get(cut, mid)
        return Fix(cap(f"{_cut(cut, 3, lo, hi, c)} to make room for {the(keep)}."),
                   f"{cap(the(keep))} should come forward without {the(cut)} disappearing.", [cut], c)
    g = r.mute_db[0][0]
    c = peak.get(g, mid)
    return Fix(f"Mute each part over these bars and listen for which one clears it. The mute test points at {the(g)}: "
               f"{_cut(g, 2, lo, hi, c)}.",
               f"The {r.zone} range should sound less crowded. If nothing changes, leave it.", [g], c)


def for_clash(c: Clash) -> Fix:
    """A pair clash: cut the part that loses less character; kick against bass: duck the bass."""
    mid = centre(c.low, c.high)
    if c.kick_bass:
        bass = c.a if is_bass(c.a) else c.b
        return Fix(f"Duck {the(bass)} 2-3 dB when the kick hits: Logic's Compressor on {the(bass)} with the kick as its "
                   f"side-chain (fast attack, about 100 ms release), or Neutron 4's Unmask with the kick as the key.",
                   "The kick should punch through without the bass pumping.", [bass], mid)
    cut = _less_character([c.a, c.b], c.own_share)
    keep = c.b if cut == c.a else c.a
    return Fix(f"Cut {the(cut)} 2-3 dB around {hz(mid)} ({EQ}, or Neutron 4's Unmask on {the(cut)} keyed from {the(keep)}).",
               f"{cap(the(keep))} should come forward without {the(cut)} disappearing.", [cut], mid)
