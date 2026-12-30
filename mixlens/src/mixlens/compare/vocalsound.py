"""The vocal sound you're after, and the few moves that get you there without losing it.

Each dial (vocoder, level, reverb, tuning, width) is either set to a sound you name or follows your vocal
references. A named sound is a third of your own measured references: "heavy" is more than two thirds of them.
Reverb is the exception: separating a vocal strips it, so references can't say, and it's read on a fixed scale
from your own dry and wet files.
Going for a sound also brings the trouble it usually causes, so that's checked too: words lost in a vocoder,
quiet turning into buried, and reverb that's muddy or sits on top of the next word."""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

REFS, LOW, MID, HIGH = "refs", "low", "mid", "high"
REVERB_HEARD = -14       # `vc_wet` below this has no real tail, so there's no reverb to clean up
MIN_LIBRARY = 8          # fewer measured references than this and a third of them means little
BURIED = 5               # quieter than all but this percentage of your references isn't understated, it's buried
CLEAR = 10               # and the words should come through better than in this percentage


@dataclass(frozen=True)
class Dial:
    key: str                       # the vocal-chain stage it sets
    title: str
    labels: dict[str, str]
    features: dict[str, int]       # measurement -> +1 when more of it means more of the sound. The first one is shown.
    ends: tuple[str, str]
    scale: tuple[float, ...] = ()  # a fixed scale instead of the references: bottom, low/mid, mid/high, top


DIALS: tuple[Dial, ...] = (
    Dial("vocoder", "Vocoder", {LOW: "Natural", MID: "A touch", HIGH: "Heavy"}, {"vc_steady": 1}, ("natural voice", "synth-like")),
    Dial("level", "Place in the mix", {LOW: "Understated", MID: "Balanced", HIGH: "Upfront"}, {"vir_med": 1}, ("tucked in", "upfront")),
    Dial("space", "Reverb", {LOW: "Dry", MID: "Some", HIGH: "Drenched"}, {"vc_wet": 1}, ("dry", "wet"), (-20, -14, -10, -4)),
    Dial("tuning", "Tuning", {LOW: "Loose", MID: "Tuned", HIGH: "Hard"}, {"vc_tune_dev": -1, "vc_glide": -1}, ("loose", "locked")),
    Dial("width", "Width", {LOW: "Centred", MID: "Medium", HIGH: "Wide"}, {"vc_width": 1}, ("centred", "wide")),
)
DIAL_BY_KEY = {d.key: d for d in DIALS}
WANTS = {"vocoder": {LOW: "a natural voice", MID: "a touch of vocoder", HIGH: "a heavy vocoder"},
         "level": {LOW: "an understated vocal", MID: "a balanced vocal", HIGH: "an upfront vocal"},
         "space": {LOW: "a dry vocal", MID: "some reverb", HIGH: "a drenched vocal"},
         "tuning": {LOW: "loose tuning", MID: "clean tuning", HIGH: "hard tuning"},
         "width": {LOW: "a centred vocal", MID: "a medium-wide vocal", HIGH: "a wide vocal"}}
DEFAULT_SOUND = {"vocoder": HIGH, "level": LOW, "space": HIGH, "tuning": HIGH, "width": REFS}
LIBRARY_FEATURES = sorted({f for d in DIALS if not d.scale for f in d.features} | {"csi", "vc_sib"})


@dataclass
class Target:
    lo: float
    hi: float
    open_lo: bool = False          # nothing wrong with going past this end
    open_hi: bool = False


@dataclass
class DialView:
    """Where a dial is set and where your vocal is, as shares (0 to 1) of your measured references."""
    dial: Dial
    choice: str
    yours: float | None
    band: tuple[float, float] | None
    off: bool = False              # something on this dial's stage still needs work


@dataclass
class Move:
    key: str
    title: str
    why: str
    do: list[str]
    listen: str
    evidence: str
    score: float


@dataclass
class Sound:
    """What you want (`choices`, per dial) and the library it's judged on ({feature: values})."""
    choices: dict[str, str]
    library: dict[str, list[float]] = field(default_factory=dict)

    def values(self, feature: str) -> np.ndarray:
        a = np.asarray(self.library.get(feature, []), dtype=float)
        return a[np.isfinite(a)]

    def choice(self, key: str) -> str:
        """The dial's setting, or "like my references" when too little is measured to say what heavy is."""
        d = DIAL_BY_KEY.get(key)
        if d is not None and d.scale:
            picked = self.choices.get(key)
            return picked if picked in d.labels else DEFAULT_SOUND[key]
        enough = d is not None and len(self.values(next(iter(d.features)))) >= MIN_LIBRARY
        return self.choices.get(key, DEFAULT_SOUND.get(key, REFS)) if enough else REFS

    def target(self, key: str, feature: str) -> Target | None:
        """The range a named sound asks of one measurement, or None when it follows your vocal references."""
        d, want = DIAL_BY_KEY.get(key), self.choice(key)
        if d is not None and d.scale:
            lo, hi = {LOW: d.scale[:2], MID: d.scale[1:3], HIGH: d.scale[2:]}[want]
            return Target(lo, hi, open_lo=want == LOW, open_hi=want == HIGH)
        a = self.values(feature)
        if d is None or want == REFS or feature not in d.features or len(a) < MIN_LIBRARY:
            return None
        if d.features[feature] < 0:
            want = {LOW: HIGH, HIGH: LOW}.get(want, want)
        floor, third, two, top = np.percentile(a, [BURIED if key == "level" else 0, 33, 67, 100])
        if want == LOW:
            return Target(float(floor), float(third), open_lo=key != "level")
        return Target(float(third), float(two)) if want == MID else Target(float(two), float(top), open_hi=True)

    def rank(self, feature: str, value: float | None, sign: int = 1) -> float | None:
        """The share of your references with less of it, from 0 to 1."""
        a = self.values(feature)
        if value is None or not len(a):
            return None
        below = float((a < value).mean())
        return below if sign > 0 else 1 - below

    def view(self, key: str, value: float | None, refs: list[dict]) -> DialView:
        """One dial for the page. `value`: the reading the stage was judged on, or None when it couldn't be."""
        d, want = DIAL_BY_KEY[key], self.choice(key)
        f, sign = next(iter(d.features.items()))
        if d.scale:
            place = lambda v: float(np.clip((v - d.scale[0]) / (d.scale[-1] - d.scale[0]), 0, 1))
            t = self.target(key, f)
            return DialView(d, want, None if value is None else place(value), (place(t.lo), place(t.hi)))
        band = {LOW: (BURIED / 100 if key == "level" else 0.0, 0.33), MID: (0.33, 0.67), HIGH: (0.67, 1.0)}.get(want)
        if band is None:
            r = [x[(f, "")] for x in refs if (f, "") in x]
            ends = [self.rank(f, v, sign) for v in np.percentile(r, [10, 90])] if len(r) >= 2 else [None]
            band = None if None in ends else (min(ends), max(ends))
        return DialView(d, want, self.rank(f, value, sign), band)


def readings(yours: dict, feature: str, band: str = "") -> list[float]:
    """Your vocal's readings of one thing: from your own files when there are any, then from the separated vocal.
    Separation shifts some of them, a vocoded or quiet vocal's most, so nothing is flagged unless they agree."""
    return [yours[k] for k in ((feature + "_true", band), (feature, band)) if k in yours and np.isfinite(yours[k])]


TITLES = {
    ("tuning", "higher"): "Tune it harder", ("tuning", "lower"): "Loosen the tuning",
    ("vocoder", "lower"): "Push the vocoder further", ("vocoder", "higher"): "Pull the vocoder back",
    ("compression", "higher"): "Even out the level", ("compression", "lower"): "Let it breathe",
    ("deess", "higher"): "Tame the S's", ("deess", "lower"): "Bring the S's back",
    ("saturation", "higher"): "Clean it up a little", ("saturation", "lower"): "Add some grit",
    ("space", "lower"): "Make it wetter", ("space", "higher"): "Dry it up a little",
    ("width", "lower"): "Widen it", ("width", "higher"): "Bring it to the centre",
    ("level", "lower"): "Bring it up a little", ("level", "higher"): "Tuck it further in",
}
LISTEN = {
    "tuning": "Notes should land where you want them without clicks between words.",
    "vocoder": "It should sound more like the synth, and you should still catch every word.",
    "eq": "Switch between your vocal and a reference vocal: they should feel equally bright and full.",
    "compression": "Quiet words should stay put without the loud ones sounding squashed.",
    "deess": "S's should be there without poking out, and never lisp.",
    "saturation": "Turn it down until you miss it. That's the amount.",
    "space": "The space should bloom between lines, and the start of each word should stay clean.",
    "width": "Check it in mono: the words should stay put.",
    "level": "At low volume you should still follow the lyric, without the vocal sitting on top of the song.",
    "words": "Play a line to someone who hasn't heard it. They should catch most of the words.",
}
SPLIT_S = ("Blend the dry S's and T's back in: copy the dry vocal to its own track, high-pass it around 4 kHz, and bring it up under the "
           "vocoder until the words read. In Logic's EVOC 20 the U/V Detection section does the same job.")
DUCK_BAND = ("If you don't want it louder, leave the fader and make room instead: cut the synths and guitars 2-3 dB around 2-5 kHz "
             "only while the vocal sings, with a dynamic EQ keyed from it.")


def predelay_ms(bpm: float | None) -> str:
    """A 1/64 note at the song's tempo, which is about as long as a pre-delay gets before it sounds like an echo."""
    return f"about {60000 / bpm / 16:.0f} ms, a 1/64 note at your tempo" if bpm and 80 <= bpm <= 200 else "20-40 ms"


def return_trouble(yours: dict, bpm: float | None) -> tuple[list[str], list[str], float]:
    """(what's wrong with your reverb return, what to do, how much it matters), from your own dry and wet files."""
    low, pre, duck = (yours.get((f, "")) for f in ("ret_low", "ret_predelay", "ret_duck"))
    wrong, do, score = [], [], 0.0
    if yours.get(("vc_wet", ""), -99) < REVERB_HEARD:
        return wrong, do, score
    if low is not None and low > -4:
        wrong.append(f"your reverb return is {low:.0f} dB more bass-heavy than the voice" if low >= 2 else "your reverb return is as bass-heavy as the voice")
        do.append("High-pass the reverb return around 300 Hz. You keep the wash and lose the mud.")
        score = float(np.clip((low + 4) / 10, 0.2, 1.2))
    if pre is not None and pre < 12:
        wrong.append("the reverb starts at the same moment as each word")
        do.append(f"Add pre-delay to the reverb ({predelay_ms(bpm)}), so each word starts clean.")
        score += 0.25
    if duck is not None and -16 < duck < -7:      # much lower than that is a short reverb, which doesn't need it
        wrong.append("nothing pushes the reverb down while you sing")
        do.append("Duck the return 3-5 dB with a compressor keyed from the dry vocal, so it swells between lines instead of over them.")
        score += 0.25
    return wrong, do, score


def words_trouble(sound: Sound, yours: dict) -> tuple[str, list[str], float]:
    """(what's wrong, what to do, how much it matters) when the words don't come through."""
    csi, lib = max(readings(yours, "csi"), default=None), sound.values("csi")
    if csi is None or len(lib) < MIN_LIBRARY:
        return "", [], 0.0
    least, most = np.percentile(lib, [CLEAR, 90])
    if csi >= least:
        return "", [], 0.0
    do, sib, s_lib = [], max(readings(yours, "vc_sib"), default=None), sound.values("vc_sib")
    if sound.choice("vocoder") in (MID, HIGH) and sib is not None and len(s_lib) >= MIN_LIBRARY and sib < np.percentile(s_lib, 33):
        do.append(SPLIT_S)
    do.append(DUCK_BAND)
    why = (f"Only {csi * 100:.0f}% of the consonants come through over the music. Your references manage {least * 100:.0f}% even at the unclear "
           "end." + (" Yours are also softer than most, which vocoders and heavy de-essing do." if len(do) > 1 else ""))
    return why, do, float(0.3 + (least - csi) / (most - least + 1e-9))


def merge_moves(moves: list[Move]) -> list[Move]:
    """When the vocal is simply too low, that's also why the words are lost, so it isn't said twice unless
    the words have a cause of their own."""
    by = {m.key: m for m in moves}
    if "words" in by and by.get("level") and by["level"].title == TITLES[("level", "lower")]:
        by["level"].do.append(DUCK_BAND)
        by["words"].do.remove(DUCK_BAND)
        if not by["words"].do:
            del by["words"]
    return list(by.values())
