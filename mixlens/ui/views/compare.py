"""A song's page: what to do next first, then the numbers behind it, and how it changed across versions."""
from __future__ import annotations

import pandas as pd
import streamlit as st

import nav
import theme
import widgets
from mixlens.compare.glossary import ACTIONS, explain, feature_name, format_value, pretty_band, what_it_measures
from mixlens.compare.dynamics import PLR_CUTS, Z_CUTS, summarize_dynamics
from mixlens.compare.envelope import reference_count
from mixlens.compare.plan import write_brief
from mixlens.pipeline import mix_plan_for, reference_range_key
from mixlens.compare.balance import build_balance
from plots import ltas_vs_envelope_figure, space_sheen_scatter
from views import compare_parts, history, vocal_chain
from views.analyze import _discover_songs, _start_analysis, _versions, add_version, saved_version, version_menu

VOCALS, INSTRUMENTALS = "Songs with vocals", "Instrumentals"


def render(repo, cfg, project_root) -> None:
    versions_df = repo.get_all_versions()
    folders = _discover_songs(project_root)
    songs = sorted(set(versions_df["song_id"]) | set(folders))
    before = st.session_state.get("cmp_song")
    widgets.follow_current_song("cmp_song", songs)
    song = st.session_state.get("cmp_song")
    if st.button("← All songs", key="goto_songs", type="tertiary") or song not in songs:
        nav.go(nav.HOME)
    widgets.set_current_song(song, "cmp_song")
    if before not in (None, song):
        st.session_state.pop("cmp_version", None)   # another song: open on its latest version

    song_versions = versions_df[versions_df["song_id"] == song].sort_values("version_id")
    analyzed = song_versions["version"].astype(str).tolist()
    saved = _versions(folders[song]) if song in folders else []
    version_opts = analyzed + [v for v in saved if v not in analyzed]
    if not version_opts:
        theme.page_header(song, "This song has no mixes yet.")
        if st.button("Add a version", type="primary", key="song_add_first"):
            add_version(song)
        return
    if st.session_state.get("cmp_version") not in version_opts:
        st.session_state["cmp_version"] = analyzed[-1] if analyzed else version_opts[-1]

    theme.page_header(song, "What to do next, the numbers behind it, and how it's changed.")
    c1, c_aim, c2, c3, c4 = st.columns([1.5, 2.6, 1.5, 1.9, .7], vertical_alignment="bottom")
    version = c1.selectbox("Version", version_opts, key="cmp_version",
                           format_func=lambda v: v if v in analyzed else f"{v} (not analyzed)")
    if c2.button("Add a version", key="song_add", use_container_width=True):
        add_version(song)
    if c3.button("Stuck on this mix?", key="song_stuck", use_container_width=True,
                 help="Compare your own instrument groups with each other, to find what's crowding the mix."):
        nav.go(nav.STUCK)
    with c4.popover("⋯", use_container_width=True, help="Re-analyze or delete this version"):
        version_menu(repo, cfg, project_root, song, version, version in analyzed)
    if version not in analyzed:
        saved_version(repo, cfg, project_root, song, version)
        return
    version_id = int(song_versions[song_versions["version"].astype(str) == version].iloc[0]["version_id"])

    info = repo.get_song(song) or {}
    style, instrumental = info.get("style") or "", bool(info.get("instrumental"))
    _render_reference_line(repo, song, style)

    refs_have_vocals = True
    if instrumental:
        # Worked out from the references themselves: if the separator finds next to no vocal in
        # them, they're instrumentals and are compared whole. You can still override it.
        guessed, kind_key = _refs_kind(repo, song)
        with st.expander("Instrumental: how it's compared" + ("" if guessed else " (your references look like instrumentals)")):
            kind = st.radio(
                "Your references are…", [VOCALS, INSTRUMENTALS], horizontal=True, key=kind_key,
                index=0 if guessed else 1,
                help="References with vocals are compared with their vocals removed, so it's like for like with your instrumental.",
            )
        refs_have_vocals = kind == VOCALS
    range_key = reference_range_key(style, instrumental, refs_have_vocals, song=song)

    titles = repo.get_ref_titles(range_key)
    target = None
    if titles:
        everything = "All my references"
        options = [everything] + sorted(set(titles.values()))
        target_key = f"cmp_target_{song}"   # per song: aiming one song at a reference says nothing about the next
        widgets.guard(target_key, options)
        choice = c_aim.selectbox("Aim at", options, key=target_key,
                              help="Compare against the whole reference set, or base the arrangement suggestions on one song you're trying to get close to.")
        if choice != everything:
            target = next((i for i, t in titles.items() if t == choice), None)
    result = mix_plan_for(repo, cfg, song, version, version_id, range_key, instrumental, target)
    recs, results, has_range = result["recs"], result["results"], result["has_range"]
    arrangement, plan = result["report"], result["plan"]

    features_df = repo.get_features(entity="version", entity_id=version_id)
    values = {(r["feature"], r["band"]): float(r["value"]) for _i, r in features_df.iterrows()}
    envelopes = repo.get_envelopes(range_key)
    report = build_balance(values, envelopes)
    n_refs = reference_count(envelopes)

    tab_overview, tab_arr, tab_vocal, tab_inst, tab_depth, tab_tone, tab_history, tab_numbers = st.tabs(
        ["Overview", "Arrangement", "Vocal chain", "Instruments", "Space & depth", "Tone", "History", "All numbers"]
    )

    # ---- Overview: the verdicts and what to do ----
    with tab_overview:
        _render_safety(repo.get_checks(version_id))
        dyn = summarize_dynamics(values, envelopes)
        trusted = n_refs >= 3
        depth = f"{report.depth.label}: {report.depth.headline}" if report and report.depth and trusted else ""
        brief = write_brief(song, version, style, plan, arrangement, [r for r in recs if r.severity == "note"], result["progress"],
                            dyn.headline if dyn and (dyn.basis != "references" or trusted) else "", depth, instrumental)
        o1, o2 = st.columns([3, 1.2], vertical_alignment="bottom")
        with o1:
            _render_label(repo, version_id)
        o2.download_button("Download these notes", brief, file_name=f"{song}_{version}_mix_notes.md", mime="text/markdown",
                           key="brief_download", use_container_width=True)
        compare_parts.plan_section(plan, result["progress"], recs, arrangement, repo, song)
        _render_dynamics(repo, version_id, range_key, result.get("unmastered", False))
        if instrumental:
            st.caption(
                "Instrumental: vocal measurements don't apply. " + (
                    ("Compared against your references with their vocals removed (approximate: a little vocal bleed remains)."
                     if has_range else "")
                    if refs_have_vocals else ("Compared against your references' full mix." if has_range else "")
                )
            )

    def reanalyze() -> None:
        song_dir = project_root / "mixes" / song
        _start_analysis(repo, cfg, project_root, song_dir, song, version, force=True)

    # ---- Arrangement: what plays when, and what could be added ----
    with tab_arr:
        if not arrangement.measured:
            compare_parts.reanalyze_callout("Arrangement analysis isn't available yet.", reanalyze)
        else:
            ref_id = target if target is not None else (arrangement.closest[0].ref_id if arrangement.closest else None)
            compare_parts.arrangement_tab(arrangement, repo.get_timeline("ref", ref_id) if ref_id is not None else None,
                                          titles.get(ref_id, ""), "the one you're aiming at" if target is not None else "your closest", instrumental,
                                          set(repo.ignored_suggestions(song)))
            _render_section_names(repo, cfg, project_root, song, version, version_id)

    # ---- Vocal chain: your vocal against your vocal references ----
    with tab_vocal:
        vocal_chain.render(repo, cfg, project_root, song, version, version_id, instrumental)

    # ---- Instruments: how the elements sit ----
    with tab_inst:
        if report is None:
            compare_parts.reanalyze_callout("Instrument balance isn't available yet.", reanalyze)
        else:
            compare_parts.instruments_tab(report, instrumental, n_refs)

    # ---- Space & depth: is it flat? ----
    with tab_depth:
        if report is None:
            compare_parts.reanalyze_callout("Depth analysis isn't available yet.", reanalyze)
        else:
            motion = [r for r in (
                _motion_row("Stereo image movement", "width_motion", values, envelopes),
                _motion_row("Tonal movement", "spectral_motion", values, envelopes),
                _motion_row("Loudness movement between sections", "lra", values, envelopes),
            ) if r]
            compare_parts.depth_tab(report, motion, n_refs)
        if not instrumental:
            _render_space_sheen(repo, reference_range_key(style, False, song=song), song, version, features_df)

    # ---- Tone ----
    with tab_tone:
        if not has_range:
            theme.callout("<b>Add references to see tonal balance.</b> The spectrum is plotted against the range your references cover.")
        else:
            st.markdown("##### Tonal balance")
            st.caption(
                "Your mix's average spectrum (lime) against the band covering the middle 80% of your references (shaded). "
                "0 dB is the average level between 250 Hz and 4 kHz, so this shows shape, not loudness."
            )
            env_df = pd.DataFrame([e.__dict__ for e in envelopes.values()])
            st.plotly_chart(ltas_vs_envelope_figure(features_df, env_df), use_container_width=True)

    # ---- History: every version of this song ----
    with tab_history:
        history.render_tab(repo, song, song_versions, instrumental)

    # ---- All numbers ----
    with tab_numbers:
        if not has_range:
            theme.callout("<b>Add references to compare the numbers.</b>")
            return
        with st.expander("How to read these", expanded=False):
            st.markdown(
                "- *ok* means inside the range your references cover (their middle 80%). *watch* is moderately outside, "
                "a hint only. *flag* is clearly outside.\n"
                "- A flag isn't an error. If your references don't share the sound you want, the flag is telling you about the references."
            )
        flagged = [r for r in results if r.level != "ok" and r.feature != "arr_tempo"]
        st.markdown("##### Everything outside your references' range")
        if flagged:
            flag_df = pd.DataFrame([
                {"measurement": feature_name(r.feature) + (f" ({pretty_band(r.band)})" if r.band else ""),
                 "how far off": {"flag": "clearly", "watch": "a bit"}[r.level],
                 "you": format_value(r.feature, r.value),
                 "your references": (f"{format_value(r.feature, r.ref_low)} to {format_value(r.feature, r.ref_high)}"
                                     if r.ref_low is not None else ""),
                 "meaning": explain(r.feature, r.direction), "_z": abs(r.z)}
                for r in flagged
            ]).sort_values("_z", ascending=False).drop(columns="_z")
            st.dataframe(flag_df, use_container_width=True, hide_index=True,
                         column_config={"meaning": st.column_config.TextColumn("what it means", width="large")})
            with st.expander("What each measurement is"):
                for feat in sorted({r.feature for r in flagged}):
                    st.markdown(f"**{feature_name(feat)}** (`{feat}`): {what_it_measures(feat)}")
        else:
            st.success("Nothing outside the range.") if n_refs >= 3 else st.caption("Nothing outside the range, but with so few references that doesn't mean much yet.")


def _refs_have_vocals(repo, song: str) -> bool:
    feats = repo.features_for_paths(repo.get_song_refs(song))
    vox = feats[(feats["feature"] == "stem_level") & (feats["band"] == "vocals")]["value"]
    return vox.empty or float(vox.median()) > -25


def _refs_kind(repo, song: str) -> tuple[bool, str]:
    """(do the references have vocals, the key of the radio that overrides it). The key carries the guess,
    so changing the references to the other kind asks again instead of keeping the old answer."""
    guessed = _refs_have_vocals(repo, song)
    return guessed, f"cmp_refs_kind_{song}_{'vocal' if guessed else 'inst'}"


def _render_reference_line(repo, song: str, style: str) -> None:
    """Which references this song is measured against, with a way to change them."""
    paths = repo.get_song_refs(song)
    measured = set(repo.ref_tags())
    n = sum(p in measured for p in paths)
    if n:
        text = f"Compared with the <b>{n}</b> reference{'s' if n != 1 else ''} you picked for {song}."
    elif paths:
        text = f"None of the references you picked for {song} are measured yet. Measure them on the References page."
    else:
        text = f"No references picked for {song} yet. Pick some from your song bank on the References page."
    c1, c2 = st.columns([4, 1.3])
    c1.markdown(f"<div style='padding-top:.45rem'>{text}</div>", unsafe_allow_html=True)
    if c2.button("Change references", key="goto_bank_refs", use_container_width=True):
        st.session_state["ref_song"] = song
        st.session_state["_ref_from_compare"] = True
        nav.go(nav.REFERENCES)


def _motion_row(label, feature, values, envs):
    from mixlens.compare.balance import _row

    return _row(label, feature, "", values, envs)


def _render_space_sheen(repo, range_key: str, song: str, version: str, features_df) -> None:
    ref_features = repo.get_features_for_style(range_key, entity="ref")
    rows = []
    for ref_id, group in ref_features.groupby("entity_id"):
        sc, ar = group[group["feature"] == "space_contrast"]["value"], group[group["feature"] == "air_ratio"]["value"]
        if len(sc) and len(ar):
            rows.append({"entity": "ref", "space_contrast": sc.iloc[0], "air_ratio": ar.iloc[0], "label": f"ref {ref_id}"})
    mine = features_df.set_index("feature")["value"] if not features_df.empty else {}
    if "space_contrast" in mine and "air_ratio" in mine:
        rows.append({"entity": "yours", "space_contrast": mine["space_contrast"], "air_ratio": mine["air_ratio"], "label": f"{song} {version}"})
    if rows:
        st.markdown("##### Vocal space and sheen")
        st.caption("Right = wetter vocal over a drier instrumental. Up = brighter, airier top end. "
                   "Violet dots are your references; the star is this mix. Aim to land inside the cloud you like.")
        st.plotly_chart(space_sheen_scatter(pd.DataFrame(rows)), use_container_width=True)


def _render_safety(checks: pd.DataFrame) -> None:
    """Always-visible peak safety line, so clipping and true peak never hide in a sub-page."""
    if checks.empty:
        return
    mix = checks[checks["stem"] == "mix"]
    def val(name):
        r = mix[mix["check_name"] == name]
        return None if r.empty else r.iloc[0]
    tp, clip, isp = val("true_peak"), val("clip_runs"), val("isp_overs")
    bad = [c for c in (tp, clip, isp) if c is not None and c["level"] == "fail"]
    warn = [c for c in (tp,) if c is not None and c["level"] == "warn"]
    state = "fail" if bad else "warn" if warn else "ok"
    parts = []
    if tp is not None:
        parts.append(f"true peak {tp['value']:.1f} dBTP")
    if clip is not None:
        parts.append("clipping found" if clip["level"] == "fail" else "no clipping")
    chip = {"ok": ("ok", "Peaks safe"), "warn": ("check", "Peaks close to the limit"), "fail": ("fix", "Peak problem")}[state]
    st.markdown(f'<p class="summary-line"><span class="chip {chip[0]}">{chip[1]}</span> &nbsp;{" · ".join(parts)}</p>', unsafe_allow_html=True)


def _render_section_names(repo, cfg, project_root, song: str, version: str, version_id: int) -> None:
    """Name the sections any time, not just at upload. Starts from the sections the app found,
    in bars; saving re-analyzes in the background so results say 'hook 1' instead of 'bars 33-48'."""
    from mixlens.io.ingest import save_sections
    from mixlens.io.sidecar import load_song_yaml

    song_dir = project_root / "mixes" / song
    if not (song_dir / "song.yaml").exists():
        return
    info = load_song_yaml(song_dir)
    with st.expander("Name your sections (optional)"):
        timeline = repo.get_timeline("version", version_id) or {}
        bpm = info.bpm or timeline.get("bpm") or timeline.get("tempo")
        if info.section_bars:
            rows = [{"section": n, "first bar": a, "last bar": b} for n, (a, b) in info.section_bars.items()]
        elif bpm:
            bar = 240.0 / bpm
            rows = [{"section": ("big " if s["tier"] == "lift" else "") + f"section {i}", "first bar": int(s["start"] / bar) + 1,
                     "last bar": max(int(s["start"] / bar) + 1, int(round(s["end"] / bar)))}
                    for i, s in enumerate(timeline.get("sections", []), 1) if s.get("tier") != "silent"]
        else:
            rows = []
        st.caption("These start from the sections the app found. Rename them (verse 1, hook 1…), fix the bars as shown in "
                   "your DAW's ruler, add or delete rows, then save. The song is re-analyzed in the background.")
        edited = st.data_editor(pd.DataFrame(rows or {"section": [], "first bar": [], "last bar": []}), num_rows="dynamic",
                                use_container_width=True, hide_index=True, key=f"sections_editor_{song}",
                                column_config={"first bar": st.column_config.NumberColumn(min_value=1, step=1, format="%d"),
                                               "last bar": st.column_config.NumberColumn(min_value=1, step=1, format="%d")})
        if st.button("Save sections and update", key=f"btn_sections_{song}"):
            secs = {str(r["section"]).strip(): (int(r["first bar"]), int(r["last bar"])) for _i, r in edited.iterrows()
                    if str(r["section"]).strip() and pd.notna(r["first bar"]) and pd.notna(r["last bar"]) and r["last bar"] >= r["first bar"]}
            save_sections(song_dir, secs)
            _start_analysis(repo, cfg, project_root, song_dir, song, version, force=True)
            st.toast("Saved. Updating the analysis in the background.")
            st.rerun()


LABELS = {"held_up": "Still happy", "neutral": "Neutral", "regret": "Wish I'd redone it"}


def _render_label(repo, version_id: int) -> None:
    """How this version is holding up, saved the moment you pick. Feeds the Regret page."""
    current = repo.get_label(version_id)
    key = f"label_pick_{version_id}"
    if key not in st.session_state:
        st.session_state[key] = current["rating"] if current else None

    def save() -> None:
        pick = st.session_state.get(key)
        if pick:
            old = repo.get_label(version_id) or {}
            repo.set_label(version_id, pick, tag=old.get("tag") or "", note=old.get("note") or "")
            st.toast("Saved. Over time, the Regret page shows what your regretted mixes have in common.")

    st.segmented_control("How's this version holding up?", list(LABELS), key=key, format_func=LABELS.get, on_change=save,
                         help="Optional. Label versions as you revisit them, and once there are enough the Regret page "
                              "shows what the mixes you wish you'd redone have in common.")


def _render_dynamics(repo, version_id: int, range_key: str, unmastered: bool = False) -> None:
    """How compressed is it? One verdict, a gauge, then the measurements behind it."""
    feats = repo.get_features(entity="version", entity_id=version_id)
    values = {(r["feature"], r["band"]): float(r["value"]) for _i, r in feats.iterrows()}
    summary = summarize_dynamics(values, repo.get_envelopes(range_key))
    if summary is None:
        return
    st.subheader("Dynamics")
    st.caption("How compressed the mix is. Compression can't be read off the audio directly, so this looks at its "
               "effects: flattened short-term dynamics, peaks pinned to the average, lost punch and pumping.")
    if unmastered:
        theme.callout("<b>This mix looks unmastered</b> (quiet, with lots of headroom), so it will read as open until it's "
                      "mastered. Judge this again on the mastered version.")
    if summary.basis == "references":
        theme.dynamics_card(summary, Z_CUTS, -3.0, 3.0)
    else:
        theme.dynamics_card(summary, PLR_CUTS, 3.0, 18.0)

    extra = [f"Vocal: {v}" for v in summary.vocal]
    if summary.pumping and summary.pumping.status == "pumping":
        extra.append("Pumping: the mix ducks after each kick more than your references do. " + ACTIONS[("pump_depth", "high")])
    for line in extra:
        st.markdown(f"- {line}")

    def table(rows):
        return pd.DataFrame([{
            "measurement": r.name, "you": format_value(r.feature, r.value),
            "your references": (f"{format_value(r.feature, r.ref_low)} to {format_value(r.feature, r.ref_high)}" if r.ref_low is not None else "-"),
            "result": r.status or "-",
        } for r in rows])

    if summary.rows or summary.bands:
        with st.expander("The measurements behind the verdict"):
            st.dataframe(table(summary.rows + summary.bands + ([summary.pumping] if summary.pumping else [])),
                         use_container_width=True, hide_index=True)
    if summary.sections:
        st.markdown("##### By section")
        if summary.section_note:
            st.markdown(summary.section_note)
        st.dataframe(pd.DataFrame([{
            "section": s["section"], "loudness": f"{s['loudness']:.1f} LUFS" if s["loudness"] is not None else "-",
            "micro-dynamics": f"{s['crest']:.1f} dB" if s["crest"] is not None else "-", "result": s["status"] or "-",
        } for s in summary.sections]), use_container_width=True, hide_index=True)
