"""Keeping everything up to date without asking. Once per session, when the app opens:

- the latest version of each song is re-analyzed if it predates an analysis the app now has,
- references that a song uses but that aren't measured (or are out of date) get measured,
- vocal chains get filled in for songs and references that lack them (seconds each),
- versions get the limiter-ceiling reading that tells a master from an unmastered mix.

All of it runs in the background lanes (your own mixes first), with the usual banner.
"""
from __future__ import annotations

from pathlib import Path

import streamlit as st

import jobs
from mixlens.io.sidecar import load_references_yaml
from mixlens.pipeline import (ACCOMPANIMENT_TAG, CEILING_FEATURE, add_ceiling_share_to_version, add_vocal_chain_to_reference,
                              add_vocal_chain_to_version, analyze_reference, analyze_version)

CURRENT_FEATURE = "layer_presence"   # the newest whole-analysis measurement: missing means out of date
VOCAL_FEATURE = "vc_ltas"


def _has(repo, entity: str, entity_id: int, feature: str) -> bool:
    df = repo.get_features(entity=entity, entity_id=entity_id)
    return bool((df["feature"] == feature).any())


def stale_versions(repo, project_root: Path) -> list[tuple[str, str]]:
    out = []
    versions = repo.get_all_versions()
    for song, g in versions.groupby("song_id"):
        latest = g.sort_values("version_id").iloc[-1]
        if (project_root / "mixes" / song / "song.yaml").exists() and not _has(repo, "version", int(latest["version_id"]), CURRENT_FEATURE):
            out.append((song, str(latest["version"])))
    return out


def refs_to_measure(repo, project_root: Path) -> list:
    entries = load_references_yaml(project_root / "references")
    used = set()
    for s in repo.list_songs()["song_id"]:
        used |= set(repo.get_song_refs(s))
    refs = repo.list_refs()
    ids = dict(zip(refs["path"], refs["ref_id"]))
    todo = []
    for e in entries:
        if e.path not in used or not (project_root / "references" / e.path).exists():
            continue
        rid, acc = ids.get(e.path), ids.get(e.path + ACCOMPANIMENT_TAG)
        if rid is None or acc is None or not _has(repo, "ref", int(rid), CURRENT_FEATURE):
            todo.append(e)
    return todo


def run(repo, cfg, project_root: Path) -> None:
    if st.session_state.get("_upkeep_done"):
        return
    st.session_state["_upkeep_done"] = True
    cache = project_root / ".cache"

    stale = [(s, v) for s, v in stale_versions(repo, project_root) if not jobs.is_running("analyze", s, v)]
    for song, version in stale:
        def redo(song=song, version=version) -> str:
            analyze_version(project_root / "mixes" / song, version, cfg, repo, cache, force=True)
            return f"{song} {version} is up to date with the latest analysis."
        jobs.submit("analyze", f"Updating {song} {version} to the latest analysis", redo, song=song, version=version,
                    done_label=f"{song} {version} is updated")

    todo = [] if jobs.is_running("references") else refs_to_measure(repo, project_root)
    if todo:
        def measure(report) -> str:
            failed = []
            for i, e in enumerate(todo, 1):
                report(f"{i} of {len(todo)}: {e.title or e.path}")
                try:
                    analyze_reference(e, project_root / "references", cfg, repo, cache)
                except Exception as ex:  # noqa: BLE001 -- listed in the result
                    failed.append(f"{e.title or e.path} ({type(ex).__name__})")
            return f"{len(todo) - len(failed)} of {len(todo)} references measured." + (" Couldn't: " + "; ".join(failed) if failed else "")
        jobs.submit("references", f"Measuring {len(todo)} reference{'s' if len(todo) != 1 else ''} your songs use", measure,
                    done_label="References are measured")

    if not jobs.is_running("vocalchain"):
        _fill_vocal_chains(repo, cfg, project_root, cache, skip={s for s, _v in stale})
    if not jobs.is_running("ceiling"):
        _fill_ceiling(repo, cfg, project_root, skip={s for s, _v in stale})


def _fill_ceiling(repo, cfg, project_root: Path, skip: set[str]) -> None:
    """The limiter-ceiling reading for versions analyzed before it existed, so a mastered
    mix stops reading as unmastered without a full re-analysis."""
    versions = repo.get_all_versions()
    todo = [(r["song_id"], str(r["version"])) for _i, r in versions.iterrows()
            if r["song_id"] not in skip and (project_root / "mixes" / r["song_id"]).exists()
            and not _has(repo, "version", int(r["version_id"]), CEILING_FEATURE)]
    if not todo:
        return

    def fill(report) -> str:
        done = 0
        for i, (song, version) in enumerate(todo, 1):
            report(f"{i} of {len(todo)}: {song} {version}")
            try:
                done += add_ceiling_share_to_version(project_root / "mixes" / song, version, cfg, repo)
            except Exception:  # noqa: BLE001 -- a missing file just leaves that one unmeasured
                pass
        return f"Checked {done} mix{'es' if done != 1 else ''} for mastering."

    jobs.submit("ceiling", f"Checking which mixes are mastered ({len(todo)})", fill, done_label="Mastering check is done")


def _fill_vocal_chains(repo, cfg, project_root: Path, cache: Path, skip: set[str]) -> None:
    """Vocal chains for analyzed versions and measured references that predate them."""
    versions = repo.get_all_versions()
    v_todo = []
    for _i, r in versions.iterrows():
        info = repo.get_song(r["song_id"]) or {}
        if r["song_id"] in skip or info.get("instrumental") or not (project_root / "mixes" / r["song_id"]).exists():
            continue
        if _has(repo, "version", int(r["version_id"]), CURRENT_FEATURE) and not _has(repo, "version", int(r["version_id"]), VOCAL_FEATURE):
            v_todo.append((r["song_id"], str(r["version"])))
    entries = {e.path: e for e in load_references_yaml(project_root / "references")}
    refs = repo.list_refs()
    r_todo = [entries[p] for p, rid in zip(refs["path"], refs["ref_id"])
              if p in entries and (project_root / "references" / p).exists()
              and _has(repo, "ref", int(rid), CURRENT_FEATURE) and not _has(repo, "ref", int(rid), VOCAL_FEATURE)]
    if not v_todo and not r_todo:
        return

    def fill(report) -> str:
        total, done = len(v_todo) + len(r_todo), 0
        for i, (song, version) in enumerate(v_todo, 1):
            report(f"{i} of {total}: {song} {version}")
            try:
                done += add_vocal_chain_to_version(project_root / "mixes" / song, version, cfg, repo, cache)
            except Exception:  # noqa: BLE001 -- a missing file just leaves that one unmeasured
                pass
        for i, e in enumerate(r_todo, len(v_todo) + 1):
            report(f"{i} of {total}: {e.title or e.path}")
            try:
                done += add_vocal_chain_to_reference(e, project_root / "references", cfg, repo, cache)
            except Exception:  # noqa: BLE001
                pass
        return f"Measured {done} vocal chain{'s' if done != 1 else ''}."

    jobs.submit("vocalchain", f"Measuring vocal chains ({len(v_todo) + len(r_todo)})", fill, done_label="Vocal chains are measured")
