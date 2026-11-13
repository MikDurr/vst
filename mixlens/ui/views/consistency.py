"""Consistency page: your finished songs side by side. Mix choices should line up so they
sound like one project; arrangements should differ so they don't blur into one song."""
from __future__ import annotations

import html

import pandas as pd
import streamlit as st

import theme
import widgets
from mixlens.compare.consistency import (ALIKE, CONSISTENT, NOT_COMPARED, SPREAD, STANDS_OUT, VARIED, build_consistency)
from plots import consistency_offsets_figure, similarity_heatmap, tone_overlay_figure

CHIPS = {
    STANDS_OUT: ("check", "Stands out"), SPREAD: ("check", "Spread out"), CONSISTENT: ("ok", "Consistent"),
    NOT_COMPARED: ("note", "Not compared"), VARIED: ("ok", "Varied"), ALIKE: ("thin", "Too alike"),
}
ORDER = {STANDS_OUT: 0, SPREAD: 1, ALIKE: 0, CONSISTENT: 2, VARIED: 2, NOT_COMPARED: 3}


def render(repo, cfg, project_root) -> None:
    theme.page_header("Consistency", "Do your songs sound like one project, without sounding like one song?")
    versions = repo.get_all_versions()
    songs_all = sorted(versions["song_id"].unique()) if not versions.empty else []
    if len(songs_all) < 2:
        theme.callout("<b>This needs at least two analyzed songs.</b> Analyze the final version of each song on the Analyze page, "
                      "then come back to see whether they hang together.")
        return

    picked = _pick(versions, songs_all)
    if len(picked) < 2:
        st.caption("Pick at least two songs.")
        return

    songs = {song: _values(repo, vid) for song, vid in picked.items()}
    report = build_consistency(songs, repo.bank_features())

    theme.callout(f"<b>{html.escape(report.headline)}</b>")
    if report.unmastered:
        names = _join(report.unmastered)
        st.caption(f"{names} look{'s' if len(report.unmastered) == 1 else ''} unmastered (quiet, with lots of headroom), so "
                   "loudness and squash only compare the mastered songs. Everything else compares fine before mastering.")
    if not report.has_bank:
        st.caption("Measure some references on the References page: they set how big a difference has to be before it counts.")

    tab_match, tab_differ, tab_tone = st.tabs(["Should match", "Should differ", "Tone side by side"])
    with tab_match:
        st.caption("Mix choices that make songs sound like they belong together: level, tone, width, how the vocal sits.")
        st.plotly_chart(consistency_offsets_figure(report.match, report.songs), use_container_width=True)
        for res in sorted(report.match, key=lambda r: ORDER[r.verdict]):
            _match_card(res)
    with tab_differ:
        st.caption("What keeps songs from sounding the same: tempo, energy shape, instrumentation, groove and harmony. "
                   "Two songs count as too alike when they're much closer than two typical songs in your reference bank.")
        if report.too_alike:
            for x, y, sim, shared in report.too_alike:
                st.warning(f"{x} and {y} are {sim:.0f}% alike in arrangement" + (f", especially in {_join(shared)}" if shared else "") +
                           ". Change up one of them: a different tempo feel, a new lead sound, or a different shape to the big sections.")
        st.plotly_chart(similarity_heatmap(report.similarity, "How alike their arrangements are"), use_container_width=True)
        st.caption("50% is about as alike as two random songs from your reference bank. Much higher starts to sound samey.")
        for res in sorted(report.differ, key=lambda r: ORDER[r.verdict]):
            _differ_card(res, report.songs)
    with tab_tone:
        curves = {s: _ltas(v) for s, v in songs.items()}
        curves = {s: c for s, c in curves.items() if not c.empty}
        if len(curves) >= 2:
            st.caption("Each line is one song's tonal balance minus the average of the songs you picked. Lines inside the green "
                       "strip match the others. A line that sits above or below across a whole region is the one to EQ.")
            st.plotly_chart(tone_overlay_figure(curves), use_container_width=True)


def _pick(versions: pd.DataFrame, songs_all: list[str]) -> dict[str, int]:
    """Which songs, and which version of each: the latest by default (usually the final one)."""
    if "con_songs" not in st.session_state:
        st.session_state["con_songs"] = songs_all
    elif not set(st.session_state["con_songs"]) <= set(songs_all):  # a song was deleted since
        st.session_state["con_songs"] = [s for s in st.session_state["con_songs"] if s in songs_all]
    chosen = st.multiselect("Songs", songs_all, key="con_songs",
                            help="Your finished songs, or the ones that will sit together on a release.")
    picked: dict[str, int] = {}
    if not chosen:
        return picked
    cols = st.columns(min(4, len(chosen)))
    for i, song in enumerate(chosen):
        rows = versions[versions["song_id"] == song].sort_values("version_id")
        opts = rows["version"].tolist()
        key = f"con_v_{song}"
        widgets.guard(key, opts)
        if key not in st.session_state:
            st.session_state[key] = opts[-1]
        version = cols[i % len(cols)].selectbox(f"{song} version", opts, key=key)
        picked[song] = int(rows[rows["version"] == version].iloc[0]["version_id"])
    return picked


def _values(repo, version_id: int) -> dict:
    df = repo.get_features(entity="version", entity_id=version_id)
    return {(r["feature"], r["band"]): float(r["value"]) for _i, r in df.iterrows()}


def _ltas(values: dict) -> pd.Series:
    pts = {}
    for (f, b), v in values.items():
        if f == "ltas":
            try:
                pts[float(b.removesuffix("Hz"))] = v
            except ValueError:
                pass
    return pd.Series(pts).sort_index()


def _join(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def _card(chip: tuple[str, str], title: str, body: str, tries: list[str], evidence: str) -> None:
    kind, label = chip
    tries_html = "".join(f'<p class="try"><b>Try:</b> {html.escape(t)}</p>' for t in tries)
    ev = f'<div class="ev">{html.escape(evidence)}</div>' if evidence else ""
    st.markdown(f'<div class="rec"><div class="top"><span class="chip {kind}">{label}</span><h4>{html.escape(title)}</h4></div>'
                f"<p>{html.escape(body)}</p>{tries_html}{ev}</div>", unsafe_allow_html=True)


def _match_card(res) -> None:
    unit = res.aspect.unit
    parts = []
    for p in res.points:
        if p.left_out:
            parts.append(f"{p.song}: left out ({p.left_out})")
        else:
            parts.append(f"{p.song} {p.value:.1f} {unit}")
    _card(CHIPS[res.verdict], res.aspect.title, res.summary, res.fixes, " · ".join(parts))


def _differ_card(res, songs: list[str]) -> None:
    pairs = sorted(res.pair_similarity.items(), key=lambda kv: -kv[1])
    evidence = " · ".join(f"{x} & {y} {s:.0f}% alike" for (x, y), s in pairs)
    tries = []
    if res.verdict == ALIKE:
        tries = [{
            "tempo": "Move one song's tempo, or give it a half-time or double-time feel.",
            "energy": "Change the shape of one song: a bigger drop into the hook, a slower build, or a later first chorus.",
            "instruments": "Give one song a signature element the others don't have, or drop one the others all share.",
            "groove": "Change the hat and percussion pattern on one song: straighter, swung, sparser or busier.",
            "harmony": "Try a different chord density or register: sparse and low on one, wide and high on another.",
            "movement": "Let one song's arrangement move more (parts entering and leaving) or stay deliberately static.",
        }[res.aspect.key]]
    _card(CHIPS[res.verdict], res.aspect.title, res.summary, tries, evidence)
