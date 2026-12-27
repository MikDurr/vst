"""The tabs on a song's page: plan, arrangement, instruments, space and depth."""
from __future__ import annotations

import html
import re

import pandas as pd
import streamlit as st

import theme
from mixlens.compare.balance import A_LITTLE, DEPTH_CUTS, RangeRow, describe, is_finding
from mixlens.compare.glossary import format_value
from mixlens.compare.plan import item_key
from plots import arrangement_figure, range_figure, share_figure


def _fmt(r: RangeRow) -> str:
    return format_value(r.feature, r.value)


def _findings(rows: list[RangeRow], trusted: bool = True) -> None:
    """One plain line for each row clearly outside your references (the same ones that are on
    the mix plan). Rows just outside the band are named, but not as something to fix."""
    out = [r for r in rows if is_finding(r)]
    near = [r for r in rows if r.status.startswith(A_LITTLE)]
    if not out:
        if near and trusted:
            st.caption("Nothing far outside your references' range. Just outside: "
                       + "; ".join(f"{r.label.lower()} ({r.status})" for r in near) + ".")
        elif rows and rows[0].status and trusted:
            st.success("Everything here sits inside your references' range.")
        return
    for r in sorted(out, key=lambda r: -abs(r.z or 0)):
        direction = "high" if (r.z or 0) > 0 else "low"
        found = describe(r.feature, r.band, direction)
        st.markdown(f"- **{found[0] if found else r.label}.** {found[1] if found else ''}")


def reanalyze_callout(what: str, on_click) -> None:
    import jobs

    if jobs.is_running("analyze"):
        theme.callout(f"<b>{what}</b> This version is being updated to the latest analysis in the background; this fills in "
                      "when it's done.")
        return
    theme.callout(f"<b>{what}</b> This version was analyzed before this analysis existed. It's updated automatically when "
                  "the app opens, or you can update it now.")
    st.button("Update it now", on_click=on_click, key=f"reanalyze_{what}")


def references_callout() -> None:
    theme.callout(
        "<b>Nothing to compare against yet.</b> Tick some references for this song on the References page (it can pick the "
        "closest ones for you). They're measured automatically."
    )


def few_references_callout(n: int) -> None:
    theme.callout(
        f"<b>Only {n} reference{'s' if n != 1 else ''} so far.</b> With so few, your references' range is nearly a single "
        "point, so nothing can look out of range and the comparisons can't be trusted yet. Tick more references for this song "
        "(at least 3, ideally 8 to 20)."
    )


def instruments_tab(report, instrumental: bool, n_refs: int = 99) -> None:
    trusted = n_refs >= 3
    theme.callout(
        "We split your mix into <b>drums, bass, synths/guitars/pads and vocals</b> so we can see how they sit together. "
        "The split is done by an AI separator, so it's approximate: treat small differences as noise, and trust big ones."
    )
    if not report.has_reference:
        references_callout()
    elif not trusted:
        few_references_callout(n_refs)

    st.markdown("##### How loud is each element?")
    st.caption("Level against the whole mix. The shaded band is where your references sit; the lime dot is you.")
    st.plotly_chart(range_figure(report.levels, "Level of each element (dB re the whole mix)", _fmt), use_container_width=True)
    _findings(report.levels, trusted)

    st.markdown("##### How wide is each element?")
    st.caption("Stereo width of each element. Higher means wider; very low means nearly mono.")
    st.plotly_chart(range_figure(report.widths, "Stereo width of each element (dB, side vs mid)", _fmt), use_container_width=True)
    _findings(report.widths, trusted)

    st.markdown("##### Who owns which frequencies?")
    st.caption("For each range, how the energy is split between the elements. If one element owns a range it doesn't "
               "normally own in your references, something else is probably being masked there.")
    if report.share:
        st.plotly_chart(share_figure(report.share), use_container_width=True)

    if report.low_end:
        st.markdown("##### Kick and bass")
        st.plotly_chart(range_figure(report.low_end, "The low end", _fmt), use_container_width=True)
        _findings(report.low_end, trusted)

    if report.masking:
        st.markdown("##### Who's crowding whom?")
        st.caption("How much two elements fill the same frequencies at the same time and level. Higher means more crowded, "
                   "so one is more likely to mask the other.")
        worst = sorted(report.masking, key=lambda r: -(r.z if r.z is not None else r.value))[:8]
        st.plotly_chart(range_figure(worst, "Most crowded pairs", _fmt), use_container_width=True)
        _findings(report.masking, trusted)

    with st.expander("Brightness and dynamics of each element"):
        st.plotly_chart(range_figure(report.brightness, "Brightness (octaves above 1 kHz)", _fmt), use_container_width=True)
        _findings(report.brightness, trusted)
        st.plotly_chart(range_figure(report.crest, "Dynamics (crest factor, dB)", _fmt), use_container_width=True)
        _findings(report.crest, trusted)


def depth_tab(report, motion_rows: list[RangeRow], n_refs: int = 99) -> None:
    theme.callout(
        "A mix sounds <b>flat</b> when little changes over time and little is happening across the stereo field. "
        "This looks at how much the stereo image and the tone move through the song, and how wide the main layers are."
    )
    if report is None or not report.has_reference or report.depth is None:
        references_callout()
        return
    if n_refs < 3:
        few_references_callout(n_refs)
        return
    d = report.depth
    theme.gauge_card(d.label, d.headline, d.position, d.drivers, d.advice, "Compared with your references.",
                     DEPTH_CUTS, -3.0, 3.0, ("Flat", "Good depth", "Lively"))
    if motion_rows:
        st.markdown("##### The measurements behind it")
        st.plotly_chart(range_figure(motion_rows, "Movement over the song", _fmt), use_container_width=True)


def _item_card(item, ignore=None, slot: str = "") -> None:
    if hasattr(item, "confidence"):
        theme.suggestion_card(item)
    else:
        theme.rec_card(item)
    if ignore:
        _ignore_control(item, *ignore, slot)


def _ignore_control(item, repo, song: str, slot: str) -> None:
    """A quiet "Ignore" under a card: for this song, or every song. It runs as a callback, so the
    plan that draws next already leaves the card out."""
    key = item_key(item)
    with st.container(key=f"ignore_{slot}"):
        with st.popover("Ignore", icon=":material/visibility_off:"):
            st.caption("Leave this out of the plan and your notes from now on, even on new versions. "
                       "You can bring it back from the list at the bottom of the plan.")
            st.button(f"For {song}", key=f"ign_song_{slot}", use_container_width=True,
                      on_click=_ignore, args=(repo, song, key, item.title, False))
            st.button("For all my songs", key=f"ign_all_{slot}", use_container_width=True,
                      on_click=_ignore, args=(repo, song, key, item.title, True))


def _ignore(repo, song: str, key: str, title: str, all_songs: bool) -> None:
    repo.ignore_suggestion(song, key, title, all_songs)
    st.toast(f"Ignored{' for all your songs' if all_songs else ''}: {title}")


def _unignore(repo, song: str, key: str, title: str) -> None:
    repo.unignore_suggestion(song, key)
    st.toast(f"Back in the plan: {title}")


def ignored_section(repo, song: str) -> None:
    ignored = repo.ignored_suggestions(song)
    if not ignored:
        return
    n = len(ignored)
    with st.expander(f"{n} suggestion{'s' if n != 1 else ''} you've ignored"):
        st.caption("These stay out of the plan, your notes and the Songs page on every new version. "
                   "Bringing back one you ignored for all your songs brings it back everywhere.")
        for i, (key, info) in enumerate(sorted(ignored.items(), key=lambda kv: kv[1]["title"].lower())):
            c1, c2 = st.columns([5, 1.3], vertical_alignment="center")
            scope = "all your songs" if info["all_songs"] else "this song"
            c1.markdown(f"{html.escape(info['title'])} <span class='muted'>· {scope}</span>", unsafe_allow_html=True)
            c2.button("Bring back", key=f"unign_{i}", use_container_width=True, on_click=_unignore, args=(repo, song, key, info["title"]))


def plan_section(plan, progress, recs, report=None, repo=None, song: str = "") -> None:
    """Everything to do, in working order. Warnings about the comparison itself come first."""
    ignore = (repo, song) if repo is not None and song else None
    st.subheader("Your mix plan")
    st.markdown(f'<p class="summary-line">{html.escape(plan.headline)}</p>', unsafe_allow_html=True)
    for rec in recs:
        if rec.severity == "note":
            theme.rec_card(rec)
    if report and report.fit_warning and report.fit_warning != plan.headline:
        theme.callout(f"<b>Check your references.</b> {html.escape(report.fit_warning)}")
    if report and not report.measured and report.has_refs:
        theme.callout("Use <i>Analyze this version again</i> on the Arrangement tab.")
    if progress and (progress.resolved or progress.new):
        theme.callout(f"<b>Since {html.escape(progress.previous)}:</b> {len(progress.resolved)} sorted, {len(progress.new)} new, "
                      f"{len(progress.remaining)} still open.")
        with st.expander("What changed"):
            for t in progress.resolved:
                st.markdown(f"- Sorted: {t}")
            for t in progress.new:
                st.markdown(f"- New: {t}")
    slots: set[str] = set()

    def slot(item) -> str:
        """Named after the suggestion, not its place, so an open Ignore menu goes away with its card
        instead of jumping to whichever card moves up into its spot."""
        base = re.sub(r"[^a-z0-9]+", "_", item_key(item).lower()).strip("_")
        name, k = base, 1
        while name in slots:
            k += 1
            name = f"{base}_{k}"
        slots.add(name)
        return name

    for stage in plan.stages:
        theme.stage_header(stage.title, stage.blurb)
        for item in stage.items[:3]:
            _item_card(item, ignore, slot(item))
        rest = stage.items[3:]
        if rest:
            with st.expander(f"{len(rest)} more in {stage.title.lower()}"):
                for item in rest:
                    _item_card(item, ignore, slot(item))
    if ignore:
        ignored_section(repo, song)


def arrangement_tab(report, ref_timeline, ref_title: str, ref_reason: str, instrumental: bool, ignored=frozenset()) -> None:
    theme.about(
        "Your mix and each reference are cut into **big sections and quieter sections**, then the app looks at what plays in each. "
        "Suggestions only appear when your references actually do it. The instrument split comes from an AI separator and can "
        "mistake one sound for another (a bright synth can read as guitar), so treat these as ideas to try, not facts about your session.",
        "arrangement")
    if not report.measured:
        return
    if not report.has_refs:
        references_callout()
    elif report.n_refs < 3 and not report.target:
        few_references_callout(report.n_refs)
    if report.fit_warning:
        theme.callout(f"<b>Check your references.</b> {html.escape(report.fit_warning)}")
    if report.timeline and report.timeline.get("levels"):
        st.markdown("##### What plays when")
        has_ref = bool(ref_timeline and ref_timeline.get("levels"))
        st.caption("Brighter means louder." + (" Both songs share one time scale, so you can see how long each stays big." if has_ref else ""))
        span = max(report.timeline.get("n_sec", 0), (ref_timeline or {}).get("n_sec", 0)) or None
        bpm = report.timeline.get("bpm")
        st.plotly_chart(arrangement_figure(report.timeline, "Your mix", x_max=span), use_container_width=True)
        if has_ref:
            st.markdown(f"**Reference ({ref_reason}):** {ref_title}")
            st.plotly_chart(arrangement_figure(ref_timeline, "This reference", x_max=span, bar_bpm=bpm), use_container_width=True)

    if report.has_refs:
        st.markdown("##### Parts to try")
        shown = [s for s in report.suggestions if item_key(s) not in ignored]
        hidden = len(report.suggestions) - len(shown)
        if shown:
            for s in shown:
                theme.suggestion_card(s)
            if hidden:
                st.caption(f"{hidden} more you've ignored. Bring them back from the bottom of the Overview tab.")
        elif hidden:
            st.caption(f"The {'idea' if hidden == 1 else f'{hidden} ideas'} here {'is' if hidden == 1 else 'are'} ones you've ignored. "
                       "Bring them back from the bottom of the Overview tab.")
        else:
            st.success("Nothing clearly missing or overdone compared with your references." if report.n_refs >= 3 else
                       "Nothing stands out, though that doesn't mean much with so few references.")
        for note in report.notes:
            st.markdown(f"- {note}")
        if not report.guitar_checked:
            st.caption("Guitar and keys weren't checked, because the 6-stem separator didn't run for this version.")

    if report.sections:
        st.markdown("##### Section by section")
        st.caption("Sections are found from the audio, so they may not match your song's parts exactly. Add section names when uploading to see them here.")
        st.dataframe(pd.DataFrame([{
            "section": s.name, "against your references": s.note or ("in line" if report.has_refs else "-"),
            "size": "big" if s.tier == "lift" else "quieter", "playing": ", ".join(s.playing) or "nothing", "hats": s.hats,
        } for s in report.sections]), use_container_width=True, hide_index=True)

    if report.rows and report.has_refs:
        with st.expander("How much each element plays, against your references"):
            st.dataframe(pd.DataFrame([{
                "sections": "big" if r.tier == "lift" else "quieter", "element": r.label, "you": f"{r.you:.0f}%",
                "references": "-" if r.ref_median is None else f"{r.ref_median:.0f}% (typical)",
                "references that have it": f"{r.refs_playing} of {r.n}", "result": r.status or "-",
            } for r in report.rows]), use_container_width=True, hide_index=True)

    if report.closest:
        single = len(report.closest) == 1
        st.markdown("##### How your reference differs" if single else "##### Your closest references")
        st.caption("What that reference has, compared with your mix: arrangement, balance and tone.")
        for r in report.closest:
            head = f"**{r.title}**" + ("" if single else f" ({r.similarity:.0f}% similar)")
            st.markdown(head + (": " + "; ".join(r.differences) + "." if r.differences else ": no big differences."))
