"""Library: the home page. Every song at a glance, with where it stands, one click from its page."""
from __future__ import annotations

import html
from datetime import datetime

import streamlit as st

import jobs
import theme
import widgets
from mixlens.compare.plan import SAFETY
from mixlens.compare.recommend import CHECK, FIX
from mixlens.pipeline import mix_plan_for, reference_range_key
from views.compare import LABELS, VOCALS, _refs_kind

PER_ROW = 3


def render(repo, cfg, project_root) -> None:
    versions = repo.get_all_versions()
    if versions.empty:
        theme.page_header("Your songs", "Drop in a mix and give it a name. Everything else is optional and fills itself in.")
        theme.callout("<b>No songs yet.</b> Add your first mix: just the bounced mix and a song name. BPM, sections, vocal stems "
                      "and references can all come later.")
        if st.button("Add a mix", type="primary", key="lib_add_first"):
            _go("Analyze")
        return

    n = versions["song_id"].nunique()
    theme.page_header("Your songs", f"{n} song{'s' if n != 1 else ''}. Pick one to see what to do next.")
    c1, c2 = st.columns([1, 4], vertical_alignment="center")
    if c1.button("Add a mix", type="primary", key="lib_add", use_container_width=True):
        _go("Analyze")
    query = c2.text_input("Find a song", key="lib_query", placeholder="Find a song", label_visibility="collapsed")

    latest = versions.sort_values("version_id").groupby("song_id").tail(1)
    latest = latest.sort_values("analyzed_at", ascending=False)   # most recently worked on first
    if query:
        latest = latest[latest["song_id"].str.contains(query, case=False, regex=False)]
        if latest.empty:
            st.caption("No song matches that.")
            return
    rows = [latest.iloc[i:i + PER_ROW] for i in range(0, len(latest), PER_ROW)]
    for chunk in rows:
        cols = st.columns(PER_ROW)
        for col, (_i, v) in zip(cols, chunk.iterrows()):
            with col:
                _card(repo, cfg, v, versions[versions["song_id"] == v["song_id"]])


def _go(page: str, song: str | None = None) -> None:
    if song:
        widgets.set_current_song(song)
        st.session_state["cmp_song"] = song
        st.session_state.pop("cmp_version", None)   # open on the latest version
    st.session_state["nav_target"] = page
    st.rerun()


def _summary(repo, cfg, song: str, version: str, version_id: int, instrumental: bool) -> dict:
    """The plan's headline and counts, cached until anything is measured or the song's picks change.
    Matches the song's page, including how an instrumental's references are compared."""
    refs_have_vocals = True
    if instrumental:
        guessed, kind_key = _refs_kind(repo, song)
        kind = st.session_state.get(kind_key)
        refs_have_vocals = kind == VOCALS if kind else guessed
    key = (version_id, refs_have_vocals, repo.data_revision(), tuple(repo.get_song_refs(song)), tuple(repo.vocal_ref_paths(song)),
           tuple(repo.vocal_pins()), instrumental, tuple(sorted(repo.ignored_suggestions(song))))
    cache = st.session_state.setdefault("_lib_cache", {})
    if cache.get(song, (None,))[0] == key:
        return cache[song][1]
    range_key = reference_range_key("", instrumental, refs_have_vocals, song=song)
    result = mix_plan_for(repo, cfg, song, version, version_id, range_key, instrumental)
    stages = result["plan"].stages
    items = [i for s in stages for i in s.items]
    safety = next((s for s in stages if s.key == SAFETY), None)
    # the first real move, in working order; a peak warning shows as its own chip instead
    first = next((i for s in stages if s.key != SAFETY for i in s.items if getattr(i, "severity", "") == FIX), None) \
        or next((i for s in stages if s.key != SAFETY for i in s.items), None)
    out = {"headline": ("Start with: " + first.title) if first else result["plan"].headline,
           "peaks": None if safety is None else "fix" if any(getattr(i, "severity", "") == FIX for i in safety.items) else "check",
           "fix": sum(getattr(i, "severity", "") == FIX for s in stages if s.key != SAFETY for i in s.items),
           "check": sum(getattr(i, "severity", "") == CHECK or hasattr(i, "confidence") for s in stages if s.key != SAFETY for i in s.items),
           "progress": result["progress"]}
    cache[song] = (key, out)
    return out


def _when(stamp) -> str:
    try:
        d = datetime.fromisoformat(str(stamp))
    except ValueError:
        return ""
    return d.strftime("%-d %b")


def _card(repo, cfg, v, song_versions) -> None:
    song, version, version_id = v["song_id"], str(v["version"]), int(v["version_id"])
    info = repo.get_song(song) or {}
    instrumental = bool(info.get("instrumental"))
    busy = jobs.is_running("analyze", song)
    n_refs = len(repo.get_song_refs(song))
    label = repo.get_label(version_id)

    chips = []
    if busy:
        chips.append('<span class="chip note">Updating…</span>')
    if label and label.get("rating") in LABELS:
        chips.append(f'<span class="chip {"ok" if label["rating"] == "held_up" else "check" if label["rating"] == "neutral" else "fix"}">'
                     f'{html.escape(LABELS[label["rating"]])}</span>')
    meta = [f"{version}", f"{len(song_versions)} version{'s' if len(song_versions) != 1 else ''}"]
    if info.get("bpm"):
        meta.append(f"{float(info['bpm']):.0f} BPM")
    meta.append("instrumental" if instrumental else "vocal")
    meta.append(f"{n_refs} reference{'s' if n_refs != 1 else ''}" if n_refs else "no references yet")
    when = _when(v.get("analyzed_at"))
    if when:
        meta.append(when)

    s = _summary(repo, cfg, song, version, version_id, instrumental)
    counts = []
    if s["peaks"]:
        counts.append(f'<span class="chip {s["peaks"]}">{"Peak problem" if s["peaks"] == "fix" else "Peaks near the limit"}</span>')
    if s["fix"]:
        counts.append(f'<span class="chip fix">{s["fix"]} fix first</span>')
    more = f'<p class="more">{"Plus " if s["fix"] else ""}{s["check"]} more to look at</p>' if s["check"] else ""
    if not counts and not more:
        counts.append('<span class="chip ok">Nothing stands out</span>')
    progress = s["progress"]
    since = (f'<p class="since">Since {html.escape(progress.previous)}: {len(progress.resolved)} sorted, {len(progress.new)} new</p>'
             if progress and (progress.resolved or progress.new) else "")

    with st.container(key=f"songcard_{song}"):
        st.markdown(
            f'<div class="song-card"><div class="top"><h4>{html.escape(song)}</h4>{"".join(chips)}</div>'
            f'<p class="meta">{html.escape(" · ".join(meta))}</p>'
            f'<p class="head">{html.escape(s["headline"])}</p>'
            f'<div class="counts">{"".join(counts)}</div>{more}{since}</div>',
            unsafe_allow_html=True,
        )
        b1, b2 = st.columns(2)
        if b1.button("Open", key=f"lib_open_{song}", type="primary", use_container_width=True):
            _go("Song", song)
        if b2.button("New version", key=f"lib_new_{song}", use_container_width=True):
            st.session_state.update({"up_song_mode": "Add to an existing song", "up_song_pick": song, "_up_last_pick": None})
            _go("Analyze", song)
