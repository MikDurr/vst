"""Everything to do on a mix, in the order a mix engineer would do it, plus what
changed since the last version and a write-up you can keep or paste elsewhere.

Order matters: there's no point EQing a part you'll mute, or setting the limiter
before the balance is right.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field, replace

from mixlens.compare.arrangement import ArrangementReport, Suggestion
from mixlens.compare.recommend import CHECK, FIX, NOTE, Recommendation

MAX_FIX_FIRST = 3  # "Fix first" means nothing on nine cards

SAFETY, ARRANGEMENT, BALANCE, VOCAL, TONE, SPACE, MASTER, OTHER = (
    "safety", "arrangement", "balance", "vocal", "tone", "space", "master", "other")
STAGES = (
    (SAFETY, "Before anything else", "These will cause audible problems on some systems."),
    (ARRANGEMENT, "Arrangement and layers", "Decide what's playing first. It changes everything that comes after."),
    (BALANCE, "Balance", "Levels between the elements, and elements fighting for the same space."),
    (VOCAL, "Vocal chain", "Your lead vocal against your vocal references, in chain order. Stages you've marked as your style are left alone."),
    (TONE, "Tone", "EQ and top-end moves, once the parts and levels are right."),
    (SPACE, "Space and width", "Reverb, delay and the stereo image."),
    (MASTER, "Dynamics and master", "Bus compression and limiting come last, once the mix feels right."),
    (OTHER, "Also worth a look", ""),
)

_FEATURE_STAGE = {
    SAFETY: {"true_peak", "clip_runs", "isp_overs", "stem_headroom"},
    BALANCE: {"stem_level", "kick_bass_ratio", "low_end_overlap", "masking", "vir_med", "vir_iqr", "vir_section", "vir_phone", "vir_mono",
              "vir_phone_delta", "vir_mono_delta", "csi", "csi_p10", "csi_phone", "csi_mono", "csi_phone_delta", "csi_mono_delta",
              "vox_consistency", "band_share", "stem_crest"},
    TONE: {"ltas", "air_ratio", "presence_ratio", "hf_density", "hf_flatness", "stem_centroid", "vox_harsh", "vox_sib", "vox_air_ratio"},
    SPACE: {"side_mid", "corr", "side_mid_air", "stem_width", "width_motion", "vox_tail_level", "vox_tail_decay", "vox_tail_bright", "inst_decay",
            "space_contrast", "vox_attack", "wet_dry_true", "csi_wash_drop_true", "duck_depth_true", "predelay_true", "wet_bright_true"},
    MASTER: {"lufs_i", "lra", "plr", "crest", "st_crest", "transient_ratio", "band_crest", "pump_depth", "vox_crest", "vox_floor_true", "flat_top_ratio", "ceiling_share"},
    ARRANGEMENT: {"spectral_motion"},
}
STAGE_OF = {f: stage for stage, feats in _FEATURE_STAGE.items() for f in feats}


def stage_for(feature: str) -> str:
    return STAGE_OF.get(feature, STAGE_OF.get(feature.removesuffix("_true"), OTHER))


@dataclass
class PlanStage:
    key: str
    title: str
    blurb: str
    items: list = field(default_factory=list)   # Recommendation | Suggestion


@dataclass
class MixPlan:
    stages: list[PlanStage]
    headline: str
    ignored: list = field(default_factory=list)   # cards left out because you chose to ignore them

    @property
    def total(self) -> int:
        return sum(len(s.items) for s in self.stages)


def item_key(item) -> str:
    """What a suggestion is about, steady across versions, so ignoring it sticks: the measurement
    behind it, or for an arrangement idea its kind and part. Its numbers can change; this doesn't."""
    if isinstance(item, Suggestion):
        return f"arr|{item.kind}|{item.element}|{item.tier}"
    if item.feature:
        return f"{item.feature}|{item.band}"
    return "title|" + re.sub(r"-?\d+(?:\.\d+)?", "#", item.title)


def _rec_stage(rec: Recommendation) -> str:
    return rec.stage or OTHER


UNMASTERED_BLURB = ("This mix looks unmastered (quiet, with lots of headroom), so these are for when you master it, "
                    "not things to fix in the mix now.")


# ---------------------------------------------------------------- findings from the other tabs
# Vocal-chain stages measure the same things as these whole-vocal measurements, like for like
# against your vocal references; once a stage is measured, it speaks for them.
VOCAL_COVERS = {"eq": {"vox_harsh", "vox_air_ratio", "stem_centroid|vocals"}, "deess": {"vox_sib"}, "compression": {"vox_crest", "vir_iqr", "stem_crest|vocals"},
                "space": {"vox_tail_level", "vox_tail_decay", "vox_tail_bright", "duck_depth_true", "space_contrast"}, "level": {"vir_med", "stem_level|vocals"},
                "words": {"csi", "csi_p10"}, "width": {"stem_width|vocals"}}
VOCAL_TITLES = {
    "tuning": "Vocal tuning is different from your vocal references",
    "eq": "The vocal's tone needs EQ to match your vocal references",
    "compression": "Vocal compression is different from your vocal references",
    "deess": "Vocal de-essing is different from your vocal references",
    "saturation": "Vocal saturation is different from your vocal references",
    "space": "Vocal reverb and delay are different from your vocal references",
    "width": "Vocal width is different from your vocal references",
    "vocoder": "Vocoder and harmonies are different from your vocal references",
    "level": "The vocal's level is different from your vocal references",
}


def vocal_items(report) -> tuple[list[Recommendation], set[tuple[str, str]]]:
    """Plan cards for the vocal-chain stages that differ, and the measurements they cover."""
    from mixlens.compare.vocalchain import DIFFERS, NOT_MEASURED

    if report is None or not report.measured or report.n_refs < 2:
        return [], set()
    items, covered = [], set()
    moves = {m.key: m for m in report.moves}
    for res in report.stages:
        if res.verdict == NOT_MEASURED and not res.summary:      # with a summary, it was measured and can't be judged fairly
            continue
        covered |= {tuple(f.split("|")) if "|" in f else (f, "") for f in VOCAL_COVERS.get(res.stage.key, ())}
        if res.verdict != DIFFERS or (moves and res.stage.key not in moves):
            continue
        move = moves.get(res.stage.key)
        ev = "; ".join(f"{m.metric.label}: you {m.fmt(m.yours)}, aim for {m.fmt(m.lo)} to {m.fmt(m.hi)}"
                       for m in res.metrics if m.direction in ("higher", "lower") and m.yours is not None and m.lo is not None)
        why = res.summary + (" (A rough reading: it can be fooled by the mix.)" if res.stage.rough else "")
        ev = ev or ("The curve is on the Vocal chain tab." if res.stage.key == "eq" else "")
        items.append(Recommendation(CHECK, f"Vocal: {move.title[0].lower() + move.title[1:]}" if move else VOCAL_TITLES.get(res.stage.key, ""), why,
                                    " ".join(move.do if move else res.moves) or "Solo your vocal next to a reference vocal and compare.", ev, VOCAL,
                                    feature=f"vocal_stage:{res.stage.key}"))
    return items, covered


def depth_item(depth) -> tuple[Recommendation | None, set[tuple[str, str]]]:
    """One card when the mix sounds flat, standing in for the measurements behind that verdict."""
    from mixlens.compare.balance import A_BIT_FLAT, FLAT

    if depth is None or depth.label not in (FLAT, A_BIT_FLAT) or not depth.flat_parts:
        return None, set()
    covered = {tuple(p.split("|")) if "|" in p else (p, "") for p in depth.flat_parts}
    title = "The mix sounds flat next to your references" if depth.label == FLAT else "The mix is a little flatter than your references"
    why = ". ".join(depth.drivers) + "." if depth.drivers else depth.headline
    return Recommendation(FIX if depth.label == FLAT else CHECK, title, why, depth.advice or "Add movement between sections.",
                          "See the Space & depth tab.", SPACE, feature="depth"), covered


def build_plan(recs: list[Recommendation], arrangement: ArrangementReport | None, has_range: bool = True,
               unmastered: bool = False, extra: list[Recommendation] = (), covered: set[tuple[str, str]] = frozenset(),
               ignored: set[str] = frozenset()) -> MixPlan:
    """`extra`: cards from the other tabs (depth, vocal chain); `covered`: (feature, band) pairs
    those cards speak for, so the same thing isn't said twice; `ignored`: `item_key`s you've
    chosen to ignore, left out (and set aside on `MixPlan.ignored`)."""
    by_key = {key: PlanStage(key, title, blurb) for key, title, blurb in STAGES}
    if unmastered:
        by_key[MASTER] = PlanStage(MASTER, "When you master it", UNMASTERED_BLURB)
    recs = list(extra) + [r for r in recs if (r.feature, r.band) not in covered]
    for rec in recs:
        if rec.severity != NOTE:
            if unmastered and _rec_stage(rec) == MASTER:
                rec = replace(rec, severity=CHECK)
            by_key[_rec_stage(rec)].items.append(rec)
    if arrangement:
        by_key[ARRANGEMENT].items[:0] = arrangement.suggestions
    left_out = []
    for stage in by_key.values():
        left_out += [i for i in stage.items if item_key(i) in ignored]
        stage.items = [i for i in stage.items if item_key(i) not in ignored]
    stages = [s for s in by_key.values() if s.items]
    _cap_fix_first(stages)
    suggestions = [i for i in by_key[ARRANGEMENT].items if isinstance(i, Suggestion)]
    return MixPlan(stages, _headline(stages, arrangement, has_range, suggestions), left_out)


def _cap_fix_first(stages: list[PlanStage]) -> None:
    """Only the first few fixes, in working order, keep the 'Fix first' label; the rest
    become 'Take a look'. Peak safety always keeps it."""
    seen = 0
    for stage in stages:
        for i, item in enumerate(stage.items):
            if getattr(item, "severity", "") != FIX:
                continue
            seen += 1
            if seen > MAX_FIX_FIRST and stage.key != SAFETY:
                stage.items[i] = replace(item, severity=CHECK)


def _headline(stages: list[PlanStage], report: ArrangementReport | None, has_range: bool, suggestions: list[Suggestion]) -> str:
    keys = {s.key: s for s in stages}
    safety = keys.get(SAFETY)
    if safety and any(getattr(i, "severity", "") == FIX for i in safety.items):
        return "Sort out the peak problem first, then work down the list."
    if safety:
        return "Fix the peak warning, then work down the list."
    if report and report.fit_warning:
        return report.fit_warning
    if not has_range or not report or not report.has_refs:
        return "Your mix hasn't been compared with any references yet: add and measure some on the References page."
    if not report.measured:
        return "This version hasn't had the arrangement analysis yet: analyze it again to get layer suggestions."
    few = report.n_refs < 3 and not report.target
    if few:
        s = "" if report.n_refs == 1 else "s"
        return f"Treat these as ideas to try: you only have {report.n_refs} reference{s}. Add at least 3, ideally 8 to 20, for firmer advice."
    firm = [i for i in suggestions if i.confidence in ("high", "medium")]
    if len(firm) >= 2:
        return "The biggest wins are in the arrangement, so start there: changing what's playing will shift the rest of this list."
    if suggestions:
        return "A few arrangement ideas to try, then work down the list."
    if stages:
        return f"Arrangement looks in line with your references. Start with {stages[0].title.lower()}."
    return "Nothing stands out against your references. Trust your ears from here."


def titles(recs: list[Recommendation], suggestions: list[Suggestion]) -> set[str]:
    return {r.title for r in recs if r.severity != NOTE} | {s.title for s in suggestions}


def plan_titles(plan: MixPlan) -> set[str]:
    return {i.title for s in plan.stages for i in s.items}


@dataclass
class Progress:
    previous: str
    resolved: list[str]
    new: list[str]
    remaining: list[str]


def progress_since(previous: str, before: set[str], now: set[str]) -> Progress:
    return Progress(previous, sorted(before - now), sorted(now - before), sorted(now & before))


# ---------------------------------------------------------------- write-up
def strip_try(action: str) -> str:
    """Cards label the action "Try:", so it shouldn't say it twice."""
    if action.startswith("Try "):
        action = action[4:]
        return action[0].upper() + action[1:]
    return action


def _plain_item(item) -> list[str]:
    if isinstance(item, Suggestion):
        lines = [f"- **{item.title}** ({item.confidence} confidence, {item.support})"]
        if item.where:
            lines.append(f"  - Where: {item.where}")
        lines += [f"  - Why: {item.why}", f"  - Try: {strip_try(item.action)}"]
        if item.caveat:
            lines.append(f"  - Note: {item.caveat}")
        lines.append(f"  - Measured: {item.evidence}")
        return lines
    lines = [f"- **{item.title}**", f"  - Why: {item.why}", f"  - Try: {strip_try(item.action)}"]
    if item.evidence:
        lines.append(f"  - Measured: {item.evidence}")
    return lines


def write_brief(song: str, version: str, style: str, plan: MixPlan, report: ArrangementReport | None, notes: list[Recommendation],
                progress: Progress | None = None, dynamics_headline: str = "", depth_headline: str = "", instrumental: bool = False) -> str:
    n = report.n_set if report else 0
    if n:
        compared = f"Compared with the {n} reference{'s' if n != 1 else ''} picked for {song}"
        if report.target:
            compared += f", with arrangement suggestions based on {report.target} only"
        if instrumental:
            compared += " (vocals removed, to match your instrumental)"
        compared += "."
    else:
        compared = "No references compared yet."
    out = [f"# {song} {version}: mix notes", "", compared, "", plan.headline, ""]
    for note in notes:
        out.append(f"> {note.title}: {note.why}")
    if notes:
        out.append("")
    if report and report.fit_warning and plan.headline != report.fit_warning:
        out += [f"> {report.fit_warning}", ""]
    if dynamics_headline:
        out.append(f"- **Dynamics:** {dynamics_headline}")
    if depth_headline:
        out.append(f"- **Depth:** {depth_headline}")
    if report and len(report.closest) > 1:
        out.append(f"- **Closest reference:** {report.closest[0].title}")
    if progress and (progress.resolved or progress.new):
        out += ["", f"## Since {progress.previous}", ""]
        out += [f"- Sorted: {t}" for t in progress.resolved] + [f"- New: {t}" for t in progress.new]
    for stage in plan.stages:
        out += ["", f"## {stage.title}", ""]
        if stage.blurb:
            out += [stage.blurb, ""]
        for item in stage.items:
            out += _plain_item(item)
    if plan.ignored:
        n = len(plan.ignored)
        out += ["", f"_Left out: {n} suggestion{'s' if n != 1 else ''} you've chosen to ignore._"]
    if report and report.sections:
        out += ["", "## Section by section", "", "| Section | Size | Playing | Compared with references |", "|---|---|---|---|"]
        for s in report.sections:
            size = "big" if s.tier == "lift" else "quieter"
            note = s.note or ("in line" if report.has_refs else "-")
            out.append(f"| {s.name} | {size} | {', '.join(s.playing) or 'nothing'} | {note} |")
    if report and report.notes:
        out += ["", "## Where your references disagree", ""] + [f"- {n}" for n in report.notes]
    if report and report.closest:
        single = len(report.closest) == 1
        out += ["", "## How your reference differs" if single else "## Your closest references", ""]
        for r in report.closest:
            head = f"**{r.title}**" + ("" if single else f" ({r.similarity:.0f}% similar)")
            out.append(f"- {head}" + (": it has " + "; ".join(r.differences) if r.differences else ": no big differences"))
    out += ["", "_The instrument split comes from an AI separator, so it can mistake one sound for another. "
                "Layer suggestions are prompts to listen and try something, not facts about your session._", ""]
    return "\n".join(out)
