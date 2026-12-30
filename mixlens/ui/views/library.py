"""Songs: the home page, and the one place to find, open and add songs. Each card says where that song stands."""
from __future__ import annotations

import html
from datetime import datetime

import streamlit as st

import jobs
import nav
import theme
from mixlens.compare.plan import SAFETY
from mixlens.compare.recommend import CHECK, FIX
from mixlens.pipeline import mix_plan_for, reference_range_key
from views.analyze import NEW_SONG, _discover_songs, _versions
from views.compare import LABELS, VOCALS, _refs_kind

PER_ROW = 3


def render(repo, cfg, project_root) -> None:
    versions = repo.get_all_versions()
    folders = _discover_songs(project_root)
    names = set(versions["song_id"]) | set(folders)
    if not names:
        theme.page_header("Your songs", "Drop in a mix and give it a name. Everything else is optional and fills itself in.")
        theme.callout("<b>No songs yet.</b> Add your first mix: just the bounced mix and a song name. BPM, sections, vocal stems "
                      "and references can all come later.")
        if st.button("Add a song", type="primary", key="lib_add_first"):
            add_song()
        return

    n = len(names)
    theme.page_header("Your songs", f"{n} song{'s' if n != 1 else ''}. Open one to see what to do next.")
    c1, c2 = st.columns([1, 4], vertical_alignment="center")
    if c1.button("Add a song", type="primary", key="lib_add", use_container_width=True):
        add_song()
    query = c2.text_input("Find a song", key="lib_query", placeholder="Find a song", label_visibility="collapsed")

    # most recently worked on first; songs that aren't analyzed yet lead, since they're waiting on you
    latest = versions.sort_values("version_id").groupby("song_id").tail(1).sort_values("analyzed_at", ascending=False)
    rows = [(name, None) for name in sorted(set(folders) - set(latest["song_id"]))] + [(v["song_id"], v) for _i, v in latest.iterrows()]
    if query:
        rows = [r for r in rows if query.lower() in r[0].lower()]
        if not rows:
            st.caption("No song matches that.")
            return
    for k in range(0, len(rows), PER_ROW):
        for col, (name, v) in zip(st.columns(PER_ROW), rows[k:k + PER_ROW]):
            with col:
                saved = _versions(folders[name]) if name in folders else []
                if v is None:
                    _new_card(name, saved)
                else:
                    mine = versions[versions["song_id"] == name]
                    _card(repo, cfg, v, mine, [x for x in saved if x not in set(mine["version"].astype(str))])


def add_song() -> None:
    """Open the add form for a new song, clearing what a new version of another song left in it."""
    if st.session_state.get("up_song_mode") != NEW_SONG:
        st.session_state.update({"up_song_mode": NEW_SONG, "up_song_name": "", "up_version": "v1", "up_bpm_text": "", "up_instrumental": False})
    st.session_state.pop("_add_from", None)
    nav.go(nav.ADD)


def _new_card(song: str, saved: list[str]) -> None:
    """A song whose files are saved but which has no analysis yet."""
    busy = jobs.is_running("analyze", song)
    with st.container(key=f"songcard_{song}"):
        st.markdown(f'<div class="song-card"><div class="top"><h4>{html.escape(song)}</h4>'
                    f'<span class="chip {"note" if busy else "check"}">{"Analyzing…" if busy else "Not analyzed yet"}</span></div>'
                    f'<p class="meta">{html.escape(", ".join(saved))}</p>'
                    f'<p class="head">{"Its results show up here when it&#39;s done." if busy else "Open it to run the analysis."}</p></div>',
                    unsafe_allow_html=True)
        if st.button("Open", key=f"lib_open_{song}", type="primary", use_container_width=True):
            nav.go(nav.SONG, song)


def _summary(repo, cfg, song: str, version: str, version_id: int, instrumental: bool) -> dict:
    """The plan's headline and counts, cached until anything is measured or the song's picks change.
    Matches the song's page, including how an instrumental's references are compared."""
    refs_have_vocals = True
    if instrumental:
        guessed, kind_key = _refs_kind(repo, song)
        kind = st.session_state.get(kind_key)
        refs_have_vocals = kind == VOCALS if kind else guessed
    key = (version_id, refs_have_vocals, repo.data_revision(), tuple(repo.get_song_refs(song)), tuple(repo.vocal_ref_paths(song)),
           tuple(repo.vocal_pins()), tuple(sorted(repo.vocal_sound(song).items())), instrumental, tuple(sorted(repo.ignored_suggestions(song))))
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


def _card(repo, cfg, v, song_versions, unanalyzed: list[str]) -> None:
    song, version, version_id = v["song_id"], str(v["version"]), int(v["version_id"])
    info = repo.get_song(song) or {}
    instrumental = bool(info.get("instrumental"))
    busy = jobs.is_running("analyze", song)
    n_refs = len(repo.get_song_refs(song))
    label = repo.get_label(version_id)

    chips = []
    if busy:
        chips.append('<span class="chip note">Updating…</span>')
    elif unanalyzed:
        chips.append(f'<span class="chip check">{html.escape(unanalyzed[-1])} not analyzed</span>')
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
        if st.button("Open", key=f"lib_open_{song}", type="primary", use_container_width=True):
            nav.go(nav.SONG, song)
