"""Vocal chain tab on a song's page: say what vocal you're after, get the few moves that get you there, and see
every stage of the chain against your vocal references."""
from __future__ import annotations

import html
from pathlib import Path

import plotly.graph_objects as go
import streamlit as st

import jobs
import theme
from mixlens.compare.vocalchain import DIFFERS, IN_LINE, NOT_MEASURED, PINNED, PINNABLE, STAGE_TITLES
from mixlens.compare.vocalsound import DIALS, REFS
from mixlens.io.sidecar import load_references_yaml
from mixlens.pipeline import VOCAL_FEATURE, add_vocal_chain_to_reference, add_vocal_chain_to_version, vocal_chain_for

CHIPS = {DIFFERS: ("check", "Adjust"), IN_LINE: ("ok", "In line"), PINNED: ("note", "Your style"), NOT_MEASURED: ("note", "Can't tell")}


def render(repo, cfg, project_root: Path, song: str, version: str, version_id: int, instrumental: bool) -> None:
    if instrumental:
        theme.callout("<b>No vocal in this song.</b> The vocal chain comparison is for songs with vocals.")
        return
    _measure_missing(repo, cfg, project_root, song, version, version_id)
    report = vocal_chain_for(repo, version_id, song)

    theme.callout(f"<b>{html.escape(report.headline)}</b>")
    theme.about("Set the vocal you're after, and pick references whose *vocals* you love. The bars show where your vocal sits between "
                "your references' extremes, and the moves get you to your sound without what it usually costs: lost words, mud, a buried voice.\n\n"
                "Your references' vocals are pulled out of their mixes by a separator. Yours is read both that way and from your own dry and wet "
                "files, and nothing is flagged unless both agree. Reverb is read from your own files only, since separating a vocal strips it. "
                "It can't name plugins or presets or judge a performance: it measures what the chain did. Stages marked *rough* can be fooled.",
                "vocal_chain")
    _dials(repo, song, report)
    _moves(report)
    _settings(repo, song)
    theme.stage_header("Every stage", "Your chain in order, each stage against the sound you picked or your vocal references.")
    for res in report.stages:
        _stage_card(res)


# ---------------------------------------------------------------- the sound you're after
def _save_dial(repo, song: str, dial: str, key: str) -> None:
    """Keep one dial for this song. Clicking the picked option again clears it, which means no change."""
    if st.session_state[key]:
        repo.set_pref(song, "vocal_sound", {**repo.get_pref(song, "vocal_sound", {}), dial: st.session_state[key]})
    else:
        st.session_state[key] = repo.vocal_sound(song)[dial]


def _dials(repo, song: str, report) -> None:
    theme.stage_header("The vocal you're after", "Set it once and every song starts from it. Change it here when a song wants something else.")
    views, picked = {v.dial.key: v for v in report.dials}, repo.vocal_sound(song)
    for d in DIALS:
        options = {**d.labels, **({} if d.scale else {REFS: "Like my references"})}
        key = f"vc_sound_{song}_{d.key}"
        st.session_state[key] = picked[d.key]
        left, right = st.columns([3, 2], vertical_alignment="center")
        left.segmented_control(d.title, list(options), key=key, format_func=options.get, on_change=_save_dial, args=(repo, song, d.key, key))
        if d.key in views:
            right.markdown(_strip(views[d.key]), unsafe_allow_html=True)
    if repo.get_pref(song, "vocal_sound", {}):
        one, two = st.columns(2)
        if one.button("Use this sound for every song", key=f"btn_sound_all_{song}"):
            repo.set_pref("*", "vocal_sound", picked)
            repo.set_pref(song, "vocal_sound", {})
            st.rerun()
        if two.button("Back to my usual sound", key=f"btn_sound_reset_{song}"):
            repo.set_pref(song, "vocal_sound", {})
            st.rerun()


def _strip(v) -> str:
    """Your vocal on one dial: the stretch you're aiming for, and where you are."""
    lo, hi = v.band or (0, 0)
    dot = "" if v.yours is None else f'<span class="marker" style="left:{2 + v.yours * 96:.0f}%"></span>'
    label = "can't tell for this vocal" if v.yours is None else "not there yet" if not lo - .02 <= v.yours <= hi + .02 else "nearly there" if v.off else "you're here"
    return (f'<div class="dial"><div class="bar"><i style="left:{lo * 100:.0f}%;width:{(hi - lo) * 100:.0f}%"></i>{dot}</div>'
            f"<div class='ends'><span>{html.escape(v.dial.ends[0])}</span><b>{label}</b><span>{html.escape(v.dial.ends[1])}</span></div></div>")


def _moves(report) -> None:
    if not report.top:
        return
    theme.stage_header("Do these first", "In chain order. Do one, listen, then the next.")
    for i, m in enumerate(report.top, 1):
        do = "".join(f'<p class="try"><b>Do:</b> {html.escape(x)}</p>' for x in m.do)
        ev = f'<div class="ev">{html.escape(m.evidence)}</div>' if m.evidence else ""
        listen = f"<p><b>Listen for:</b> {html.escape(m.listen)}</p>" if m.listen else ""
        st.markdown(f'<div class="rec"><div class="top"><span class="chip check">{i}</span><h4>{html.escape(m.title)}</h4></div>'
                    f"<p>{html.escape(m.why)}</p>{do}{listen}{ev}</div>", unsafe_allow_html=True)


# ---------------------------------------------------------------- measuring what's missing
def _measure_missing(repo, cfg, project_root: Path, song: str, version: str, version_id: int) -> None:
    """Fill in vocal-chain numbers for this version and its vocal references in the background:
    a few seconds each, since the separations are already cached."""
    if jobs.is_running("vocalchain"):
        return
    feats = repo.get_features(entity="version", entity_id=version_id)
    need_version = not (feats["feature"] == VOCAL_FEATURE).any()
    measured_paths = set(repo.list_refs()["path"])
    paths = [p for p in repo.vocal_ref_paths(song) if p in measured_paths]
    have = set(repo.features_for_paths(paths).query("feature == @VOCAL_FEATURE")["entity_id"]) if paths else set()
    refs = repo.list_refs()
    ids = dict(zip(refs["path"], refs["ref_id"]))
    need_refs = [p for p in paths if ids.get(p) not in have]
    if not need_version and not need_refs:
        return
    if st.session_state.get(f"_vc_tried_{version_id}") == (need_version, tuple(need_refs)):
        return  # already tried this exact set; don't loop on files that can't be read
    st.session_state[f"_vc_tried_{version_id}"] = (need_version, tuple(need_refs))
    entries = {e.path: e for e in load_references_yaml(project_root / "references")}
    cache = project_root / ".cache"

    def run(report) -> str:
        done, failed = 0, []
        total = len(need_refs) + int(need_version)
        if need_version:
            report(f"1 of {total}: {song} {version}")
            try:
                done += add_vocal_chain_to_version(project_root / "mixes" / song, version, cfg, repo, cache)
            except Exception as e:  # noqa: BLE001 -- reported in the result
                failed.append(f"{song} {version} ({type(e).__name__})")
        for i, p in enumerate(need_refs, int(need_version) + 1):
            e = entries.get(p)
            report(f"{i} of {total}: {e.title if e else p}")
            try:
                done += bool(e) and add_vocal_chain_to_reference(e, project_root / "references", cfg, repo, cache)
            except Exception as ex:  # noqa: BLE001
                failed.append(f"{e.title if e else p} ({type(ex).__name__})")
        return f"Measured {done} vocal chain{'s' if done != 1 else ''}." + (" Couldn't: " + "; ".join(failed) if failed else "")

    jobs.submit("vocalchain", f"Measuring vocal chains for {song}", run, song=song, version=version,
                done_label="Vocal chains are measured")


# ---------------------------------------------------------------- settings
def _settings(repo, song: str) -> None:
    with st.expander("Vocal references, and stages to leave alone"):
        refs = repo.list_refs()
        refs = refs[~refs["path"].str.endswith("#accompaniment")]
        titles = {r["path"]: (f"{r['artist']} - {r['title']}" if r["artist"] else r["title"]) or r["path"] for _i, r in refs.iterrows()}
        own = repo.get_pref(song, "vocal_refs") or []
        current = [p for p in (own or repo.get_song_refs(song)) if p in titles]
        st.caption("The vocals you want yours to sound like. They don't have to be the songs whose mix you're matching. "
                   + ("Using your own picks." if own else f"Using {song}'s mix references until you pick some."))
        key = f"vc_refs_{song}"
        if key not in st.session_state:
            st.session_state[key] = current
        st.multiselect("Vocal references", list(titles), key=key, format_func=lambda p: titles.get(p, p),
                       on_change=_save_vocal_refs, args=(repo, song, key))
        if own and st.button("Use the mix references instead", key=f"btn_vc_reset_{song}"):
            repo.set_pref(song, "vocal_refs", [])
            st.session_state.pop(key, None)
            st.rerun()

        st.caption("Stages listed here are shown but never flagged, in every song. The five things above are set there instead.")
        pkey = "vc_pins"
        if pkey not in st.session_state:
            st.session_state[pkey] = [k for k in repo.vocal_pins() if k in PINNABLE]
        st.multiselect("Leave these alone", PINNABLE, key=pkey, format_func=lambda k: STAGE_TITLES[k],
                       on_change=lambda: repo.set_pref("*", "vocal_pins", list(st.session_state[pkey])))


def _save_vocal_refs(repo, song: str, key: str) -> None:
    repo.set_pref(song, "vocal_refs", list(st.session_state[key]))
    st.toast("Saved.")


# ---------------------------------------------------------------- cards
def _stage_card(res) -> None:
    kind, label = CHIPS[res.verdict]
    title = res.stage.title + (" · rough" if res.stage.rough else "")
    body = res.summary or res.stage.blurb
    if res.verdict == NOT_MEASURED:
        body = res.summary or "Not measured yet, or there's nothing to compare it with. Missing readings fill in by themselves."
    tries = "".join(f'<p class="try"><b>Try:</b> {html.escape(m)}</p>' for m in res.moves)
    ev = " · ".join(f"{m.metric.label}: you {m.fmt(m.yours)}, aim for {m.fmt(m.lo)} to {m.fmt(m.hi)}"
                    for m in res.metrics if m.yours is not None and m.lo is not None)
    ev_html = f'<div class="ev">{html.escape(ev)}</div>' if ev else ""
    rough = '<p class="caveat">This one is a rough reading and can be fooled by the mix.</p>' if res.stage.rough else ""
    st.markdown(f'<div class="rec"><div class="top"><span class="chip {kind}">{label}</span><h4>{html.escape(title)}</h4></div>'
                f"<p>{html.escape(body)}</p>{tries}{rough}{ev_html}</div>", unsafe_allow_html=True)
    if res.eq_curve is not None and res.verdict != NOT_MEASURED:
        st.plotly_chart(_eq_figure(res.eq_curve), use_container_width=True, key=f"vc_eq_{id(res)}")


def _eq_figure(df) -> go.Figure:
    fig = go.Figure()
    fig.add_trace(go.Scatter(x=df["hz"], y=df["hi"], mode="lines", line=dict(width=0), showlegend=False, hoverinfo="skip"))
    fig.add_trace(go.Scatter(x=df["hz"], y=df["lo"], mode="lines", fill="tonexty", line=dict(width=0),
                             fillcolor="rgba(28,243,243,0.22)", name="references (middle 80%)", hoverinfo="skip"))
    fig.add_trace(go.Scatter(x=df["hz"], y=df["med"], mode="lines", name="references (typical)", line=dict(dash="dot", color="#FFFFFF", width=2)))
    fig.add_trace(go.Scatter(x=df["hz"], y=df["yours"], mode="lines+markers", name="your vocal",
                             line=dict(color=theme.LIME, width=4), marker=dict(size=7, color=theme.LIME)))
    fig.update_layout(xaxis_type="log", xaxis_title="Hz", yaxis_title="dB (1-4 kHz = 0)", title="Vocal tone")
    return theme.style_figure(fig, height=360)
