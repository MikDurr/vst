"""History page: vir_med, csi, space_contrast, air_ratio, true_peak across versions."""
from __future__ import annotations

import pandas as pd
import streamlit as st

import widgets

import theme

from mixlens.compare.glossary import feature_name, format_value, trend_note, what_it_measures

from plots import history_line_figure

TRACKED_VOCAL = ["vir_med", "csi", "space_contrast", "air_ratio", "true_peak"]
# An instrumental has no vocal measurements; track the whole-mix ones instead.
TRACKED_INSTRUMENTAL = ["lufs_i", "st_crest", "transient_ratio", "air_ratio", "true_peak"]


def render(repo, cfg) -> None:
    theme.page_header("History", "Follow a song across versions and see what really changed.")
    with st.expander("How to read this page", expanded=False):
        st.markdown(
            "Each chart follows one measurement across the versions of a song, oldest to newest, so you can see "
            "whether a change actually moved the thing you were trying to fix.\n\n"
            "- Read the **trend**, not the absolute number. The numbers mean most on the Compare page, against references.\n"
            "- A metric that barely changes between versions means your edits weren't touching it.\n"
            "- **Diff two versions** at the bottom lists every measurement that changed, biggest first."
        )

    versions_df = repo.get_all_versions()
    if versions_df.empty:
        st.info("No analyzed versions yet.")
        return

    songs = sorted(versions_df["song_id"].unique())
    widgets.follow_current_song("hist_song", songs)
    song = st.selectbox("Song", songs, key="hist_song")
    widgets.set_current_song(song)
    song_versions = versions_df[versions_df["song_id"] == song].sort_values("version_id")
    instrumental = bool((repo.get_song(song) or {}).get("instrumental"))
    TRACKED_FEATURES = TRACKED_INSTRUMENTAL if instrumental else TRACKED_VOCAL
    if instrumental:
        st.caption("Instrumental song: tracking whole-mix measurements (no vocal measurements apply).")

    rows = []
    for _idx, v in song_versions.iterrows():
        feats = repo.get_features(entity="version", entity_id=int(v["version_id"]))
        checks = repo.get_checks(int(v["version_id"]))
        for feature in TRACKED_FEATURES:
            if feature == "true_peak":
                sub = checks[checks["check_name"] == "true_peak"]
                if not sub.empty:
                    rows.append({"version": v["version"], "feature": "true_peak", "value": sub.iloc[0]["value"]})
            else:
                sub = feats[(feats["feature"] == feature) & (feats["band"] == "")]
                if not sub.empty:
                    rows.append({"version": v["version"], "feature": feature, "value": sub.iloc[0]["value"]})

    if not rows:
        st.info("No tracked features found for this song yet.")
        return

    df = pd.DataFrame(rows)
    cols = st.columns(2)
    for i, feature in enumerate(TRACKED_FEATURES):
        if feature not in df["feature"].values:
            continue
        with cols[i % 2]:
            sub = df[df["feature"] == feature]["value"].tolist()
            if len(sub) >= 2:
                st.plotly_chart(history_line_figure(df, feature), use_container_width=True)
                st.caption(f"**{feature_name(feature)}**: {what_it_measures(feature)}")
                st.caption(trend_note(feature, sub[0], sub[-1]))
            else:  # one point is not a trend: show the number, not an empty chart
                theme.stat_tile(format_value(feature, sub[0]), feature_name(feature),
                                what_it_measures(feature) + " Analyze another version to see how it changes.")

    _render_diff(repo, song, song_versions)


def _render_diff(repo, song: str, song_versions: pd.DataFrame) -> None:
    st.subheader("Diff two versions")
    version_options = list(song_versions["version"])
    if len(version_options) < 2:
        st.caption("Need at least two analyzed versions to diff.")
        return

    widgets.guard("hist_diff_a", version_options)
    widgets.guard("hist_diff_b", version_options)
    col1, col2 = st.columns(2)
    with col1:
        version_a = st.selectbox("From", version_options, index=max(0, len(version_options) - 2), key="hist_diff_a")
    with col2:
        version_b = st.selectbox("To", version_options, index=len(version_options) - 1, key="hist_diff_b")

    if version_a == version_b:
        st.caption("Pick two different versions.")
        return

    id_a = int(song_versions[song_versions["version"] == version_a].iloc[0]["version_id"])
    id_b = int(song_versions[song_versions["version"] == version_b].iloc[0]["version_id"])
    feats_a = repo.get_features(entity="version", entity_id=id_a).set_index(["feature", "band"])["value"]
    feats_b = repo.get_features(entity="version", entity_id=id_b).set_index(["feature", "band"])["value"]

    common = sorted(set(feats_a.index) & set(feats_b.index))
    rows = []
    for feature, band in common:
        va, vb = feats_a[(feature, band)], feats_b[(feature, band)]
        delta = vb - va
        if abs(delta) < 1e-6:
            continue
        rows.append(
            {"measurement": feature_name(feature) + (f" [{band}]" if band else ""), version_a: va, version_b: vb, "delta": delta}
        )

    if not rows:
        st.caption("No feature differences between these versions.")
        return

    diff_df = pd.DataFrame(rows).sort_values("delta", key=abs, ascending=False)
    st.caption("Sorted by size of change. Sizes aren't comparable across measurements (they use different units).")
    st.dataframe(diff_df, use_container_width=True, hide_index=True)
