"""References page: one bank of reference songs, each with tags. Every one of your songs
picks its own references from the bank, so the same reference can serve several songs."""
from __future__ import annotations

import re
from pathlib import Path

import pandas as pd
import plotly.express as px
import streamlit as st
import yaml

import jobs
import nav
import theme
import widgets
from mixlens.compare.deviation import classify_level
from mixlens.compare.consistency import rank_bank
from mixlens.compare.envelope import DIFFERENT, ODD, leave_one_out_audit
from mixlens.compare.glossary import feature_name
from mixlens.db.repo import song_range_key
from mixlens.io.ingest import find_in_bank, save_references
from mixlens.io.sidecar import clean_tags, load_references_yaml, remove_reference, update_reference_meta
from mixlens.pipeline import ACCOMPANIMENT_TAG, analyze_reference, build_style_envelopes

NO_SONG = "(just managing the bank)"
STEM_LIKE = re.compile(r"__(mix|vox_dry|vox_wet|inst)\.", re.I)


def render(repo, cfg, project_root) -> None:
    theme.page_header("References", "Your song bank: every reference lives here once. Pick which ones each of your songs is measured against.")
    references_dir: Path = project_root / "references"
    entries = load_references_yaml(references_dir)

    if st.session_state.get("_ref_from_compare"):
        back_to = st.session_state.get("_current_song") or "your song"
        if st.button(f"← Back to {back_to}", key="bank_btn_back"):
            st.session_state.pop("_ref_from_compare", None)
            nav.go(nav.SONG, st.session_state.get("_current_song"))
    song = _song_picker(repo, project_root)
    _render_add(repo, cfg, references_dir, entries, song, project_root)
    if not entries:
        theme.callout("<b>Your bank is empty.</b> Add songs whose <i>mix</i> you love above, tag them (a genre, a mood, an era), "
                      "then pick them for the songs you're working on.")
        return

    picked = repo.get_song_refs(song) if song else []
    status = _status(repo, entries)
    closeness = _closeness(repo, song) if song else {}
    _render_song_summary(repo, song, picked, status, closeness)
    _render_bank(repo, references_dir, entries, song, picked, status, closeness)
    _auto_measure(repo, cfg, references_dir, entries, song, status)
    _render_measure(repo, cfg, references_dir, entries, song, picked, status)
    if song:
        _render_set_checks(repo, cfg, song, entries, picked)


# ---------------------------------------------------------------- which song
def _songs(repo, project_root: Path) -> list[str]:
    names = set(repo.list_songs()["song_id"])
    for yml in (project_root / "mixes").glob("*/song.yaml"):
        try:
            name = str((yaml.safe_load(yml.read_text()) or {}).get("song", "")).strip()
        except (OSError, yaml.YAMLError):
            continue
        if name:
            names.add(name)
    return sorted(names)


def _song_picker(repo, project_root: Path) -> str | None:
    songs = _songs(repo, project_root)
    if not songs:
        return None
    options = songs + [NO_SONG]
    widgets.follow_current_song("ref_song", options)
    choice = st.selectbox("Picking references for", options, key="ref_song",
                          help="Ticks in the bank below are this song's references. Switch songs to give each one its own set.")
    if choice != NO_SONG:
        widgets.set_current_song(choice, "ref_song")
    return None if choice == NO_SONG else choice


def _closeness(repo, song: str) -> dict[str, float]:
    """{path: 0-100} how close each measured reference sounds to the song's latest version."""
    versions = repo.get_versions_for_song(song)
    if versions.empty:
        return {}
    feats = repo.get_features(entity="version", entity_id=int(versions.iloc[-1]["version_id"]))
    if feats.empty:
        return {}
    values = {(r["feature"], r["band"]): float(r["value"]) for _i, r in feats.iterrows()}
    refs = repo.list_refs()
    path_of = dict(zip(refs["ref_id"].astype(int), refs["path"]))
    # an instrumental is ranked against the references with their vocals removed, as it is when compared
    bank = repo.bank_features(instrumental=bool((repo.get_song(song) or {}).get("instrumental")))
    return {path_of[rid].replace(ACCOMPANIMENT_TAG, ""): s for rid, s in rank_bank(values, bank).items() if rid in path_of}


def _set_picks(repo, song: str, paths, undo_label: str = "") -> None:
    """Save a song's picks, keeping the old ones so a big change can be undone."""
    before = repo.get_song_refs(song)
    repo.set_song_refs(song, sorted(set(paths)))
    if undo_label:
        st.session_state["_bank_undo"] = (song, before, undo_label)
    _bump()


def _status(repo, entries) -> dict[str, str]:
    """{path: 'measured' | 'not measured' | 'needs re-measuring'}."""
    refs = repo.list_refs()
    known = set(refs["path"]) if not refs.empty else set()
    stale = set()
    for style in {s for e in entries for s in (e.style,)}:
        stale |= repo.refs_missing_feature(style, "layer_presence")  # measured before the arrangement analysis existed
    out = {}
    for e in entries:
        if e.path not in known or e.path + ACCOMPANIMENT_TAG not in known:
            out[e.path] = "not measured"
        elif e.path in stale or e.path + ACCOMPANIMENT_TAG in stale:
            out[e.path] = "needs re-measuring"
        else:
            out[e.path] = "measured"
    return out


def _render_song_summary(repo, song, picked, status, closeness) -> None:
    if not song:
        return
    undo = st.session_state.get("_bank_undo")
    if undo and undo[0] == song:
        u1, u2 = st.columns([4, 1], vertical_alignment="center")
        u1.caption(undo[2])
        if u2.button("Undo", key="bank_btn_undo", use_container_width=True):
            repo.set_song_refs(song, undo[1])
            st.session_state.pop("_bank_undo", None)
            _bump()
            st.rerun()
    n_ready = sum(status.get(p) == "measured" for p in picked)
    if picked:
        text = f"<b>{song}</b> is measured against the <b>{len(picked)}</b> reference{'s' if len(picked) != 1 else ''} ticked below"
        if n_ready < len(picked):
            text += f". {len(picked) - n_ready} of them still need measuring"
    else:
        text = (f"<b>{song}</b> has no references yet. Tick the ones you want below (the tags narrow it down)"
                + (", or start from the ones that sound closest to it" if closeness else ""))
    theme.callout(text + ".")
    measured_close = sorted((p for p in closeness if status.get(p) == "measured"), key=lambda p: -closeness[p])
    if not picked and len(measured_close) >= 3:
        n = min(8, len(measured_close))
        if st.button(f"Tick the {n} closest to {song}", type="primary", key="bank_btn_tick_closest",
                     help="Picked by how close they sound to your latest version: tone, width, balance, tempo, energy, "
                          "instrumentation and groove. Untick any you don't want."):
            _set_picks(repo, song, measured_close[:n], f"Ticked the {n} closest references.")
            st.rerun()


# ---------------------------------------------------------------- the bank
def _bump() -> None:
    """New key for the bank table, so it redraws from what's saved instead of replaying old edits."""
    st.session_state["_bank_rev"] = st.session_state.get("_bank_rev", 0) + 1


def _all_tags(entries) -> list[str]:
    return sorted({t for e in entries for t in e.all_tags})


def _render_bank(repo, references_dir: Path, entries, song, picked, status, closeness) -> None:
    st.subheader(f"Song bank · {len(entries)} song{'s' if len(entries) != 1 else ''}")
    c1, c2, c3 = st.columns([2.2, 2.2, 1.3], vertical_alignment="bottom")
    query = c1.text_input("Search", key="ref_search", placeholder="Artist, title or note")
    tags_on = c2.multiselect("Tags", _all_tags(entries), key="ref_tag_filter", placeholder="Any tag",
                             help="Shows songs with any of the tags you pick.")
    only_picked = c3.checkbox("Only ticked", key="ref_only_picked", disabled=not song)

    chosen = set(picked)
    shown = []
    for e in entries:
        hay = f"{e.artist} {e.title} {e.note} {e.path}".lower()
        if query and query.lower() not in hay:
            continue
        if tags_on and not set(tags_on) & set(e.all_tags):
            continue
        if only_picked and e.path not in chosen:
            continue
        shown.append(e)

    if not shown:
        st.caption("Nothing matches. Clear the search or tags to see the whole bank.")
        return
    # Ticked first, then the closest-sounding: what you're working with sits at the top.
    shown.sort(key=lambda e: (e.path not in chosen, -closeness.get(e.path, -1)))

    if song:
        b1, b2, _ = st.columns([1.6, 1.6, 3])
        if b1.button(f"Tick all {len(shown)} shown", key="bank_btn_tick_all"):
            _set_picks(repo, song, chosen | {e.path for e in shown}, f"Ticked {len(shown)} songs.")
            st.rerun()
        if b2.button("Untick all shown", key="bank_btn_untick_all", disabled=not (chosen & {e.path for e in shown})):
            _set_picks(repo, song, chosen - {e.path for e in shown}, f"Unticked {len(chosen & {e.path for e in shown})} songs.")
            st.rerun()

    use_col = "Use" if song else None
    pending = st.session_state.setdefault("_bank_delete", set())
    pending &= {e.path for e in entries}
    rows = [{
        **({use_col: e.path in chosen} if song else {}),
        "Title": e.title, "Artist": e.artist,
        **({"Match": closeness.get(e.path)} if closeness else {}),
        "Tags": ", ".join(e.all_tags), "Note": e.note,
        "Status": status.get(e.path, ""), "Delete": e.path in pending, "_path": e.path,
    } for e in shown]
    base = pd.DataFrame(rows)
    key = f"bank_editor_{st.session_state.get('_bank_rev', 0)}"
    st.data_editor(
        base, key=key, use_container_width=True, hide_index=True,
        disabled=["Status", "_path", "Match"], column_order=[c for c in base.columns if c != "_path"],
        column_config={
            **({use_col: st.column_config.CheckboxColumn(use_col, help=f"Measure {song} against this song.", width="small")} if song else {}),
            "Tags": st.column_config.TextColumn("Tags", help="Separate tags with commas, e.g. dream, 2020s, airy vocals"),
            "Delete": st.column_config.CheckboxColumn("Delete", help="Tick, then press Delete below.", width="small"),
            "Status": st.column_config.TextColumn("Status", width="small"),
            "Match": st.column_config.ProgressColumn("Match", min_value=0, max_value=100, format="%.0f%%", width="small",
                                                     help=f"How close it sounds to {song}'s latest version. 50% is a typical pair of songs."),
        },
        # Every edit is saved the moment it's made: a separate Save button loses clicks made
        # while a cell is still being edited, and unsaved edits vanish when the filter changes.
        on_change=_apply_edits, args=(key, rows, repo, references_dir, song, use_col),
    )
    st.caption("Double-click a cell to edit the title, artist, tags or note. Changes save as soon as you make them.")

    to_delete = [r for r in rows if r["_path"] in pending] + [
        {"_path": p, "Title": p} for p in pending - {r["_path"] for r in rows}]
    if to_delete:
        n = len(to_delete)
        users = repo.songs_using(pending)
        warn = (f"{n} song{'s' if n != 1 else ''} marked for deletion: " + ", ".join(r["Title"] or r["_path"] for r in to_delete) +
                f". Deleting removes {'it' if n == 1 else 'them'} from the bank, deletes the copied audio file and any measurements.")
        if users:
            warn += " Used by: " + ", ".join(users) + "."
        st.warning(warn)
        d1, d2, _ = st.columns([1.4, 1.4, 3])
        busy = jobs.is_running("references") or jobs.is_running("vocalchain")
        if d1.button(f"Delete {n} song{'s' if n != 1 else ''}", key="bank_btn_delete", disabled=busy,
                     help="Wait for the measuring to finish first." if busy else None):
            for path in pending:
                remove_reference(references_dir, path)
                repo.delete_ref(path)
            for style in {e.style for e in entries if e.path in pending}:
                build_style_envelopes(repo, style)  # quick: no audio work, just re-summarises what's left
            st.session_state["_bank_delete"] = set()
            st.session_state.pop("_bank_undo", None)   # its picks may include a song that's gone
            _bump()
            st.toast(f"Deleted {n}.")
            st.rerun()
        if d2.button("Keep them", key="bank_btn_keep"):
            st.session_state["_bank_delete"] = set()
            _bump()
            st.rerun()


def _apply_edits(key: str, rows: list[dict], repo, references_dir: Path, song, use_col) -> None:
    """Save what was just edited in the bank table: ticks, details, delete marks."""
    edits = (st.session_state.get(key) or {}).get("edited_rows", {})
    picks_on, picks_off = set(), set()
    pending = st.session_state.setdefault("_bank_delete", set())
    saved = 0
    for idx, changes in edits.items():
        row = rows[int(idx)]
        path = row["_path"]
        if use_col and use_col in changes:
            (picks_on if changes[use_col] else picks_off).add(path)
        if "Delete" in changes:
            (pending.add if changes["Delete"] else pending.discard)(path)
        meta = {c: changes.get(c, row[c]) for c in ("Title", "Artist", "Tags", "Note")}
        if any(c in changes for c in meta):
            tags = clean_tags(meta["Tags"] or "")
            fields = (meta["Artist"] or "", meta["Title"] or "", meta["Note"] or "")
            update_reference_meta(references_dir, path, *fields, tags)
            repo.set_ref_meta(path, *fields, tags)
            saved += 1
    if song and (picks_on or picks_off):
        current = repo.get_song_refs(song)
        repo.set_song_refs(song, sorted((set(current) | picks_on) - picks_off))
        st.session_state.pop("_bank_undo", None)   # undoing the bulk change now would drop this tick too
        saved += 1
    _bump()  # redraw from what's saved, so the next edit starts clean
    if saved:
        st.toast("Saved.")


# ---------------------------------------------------------------- adding
def _looks_like_your_own(name: str, project_root: Path) -> bool:
    """Stems and bounces of your own songs make poor references."""
    own = {p.name for p in (project_root / "mixes").glob("*/*.wav")}
    return bool(STEM_LIKE.search(name)) or name in own


def _render_add(repo, cfg, references_dir: Path, entries, song, project_root: Path) -> None:
    with st.expander("Add songs to the bank", expanded=not entries):
        st.caption("Full, untouched songs: WAV or FLAC, or 256 kbps+ AAC / 320 kbps MP3. Don't trim or normalise them. "
                   "Choose them for how they're mixed (vocal blend, reverb, sheen), not just because you like the song.")
        found = widgets.file_source("ref_src", label="Drop reference songs here")
        names = list(found)
        own = [n for n in names if _looks_like_your_own(n, project_root)]
        if own:
            st.warning("These look like your own stems or mixes, not references, so they're left out unless you add them back: " + ", ".join(own))
        picked = st.multiselect("Which of these are references?", names, default=[n for n in names if n not in own]) if names else []
        c1, c2 = st.columns(2)
        tags = c1.multiselect("Tags", _all_tags(entries), key="ref_add_tags", placeholder="Pick existing tags")
        new_tags = c2.text_input("New tags", key="ref_add_new_tags", placeholder="e.g. dream, airy vocals")
        tags = clean_tags(list(tags) + clean_tags(new_tags))
        also = st.checkbox(f"Also use them for {song}", value=True, key="ref_add_use") if song else False
        sources = {n: found[n] for n in picked}
        if sources:
            st.caption("Tags are optional: they only help you find songs later. Measuring starts as soon as they're added.")
        if st.button(f"Add {len(sources) or ''} song{'s' if len(sources) != 1 else ''}", disabled=not sources,
                     type="primary", key="bank_btn_add"):
            files = [(n, load()) for n, load in sources.items()]
            known = {p for p in (find_in_bank(references_dir, data) for _n, data in files) if p}
            added = save_references(references_dir, tags, files)
            if also:   # songs that were already in the bank get ticked too
                repo.set_song_refs(song, sorted(set(repo.get_song_refs(song)) | known | {e.path for e in added}))
                st.session_state.pop("_bank_undo", None)
            widgets.reset_source("ref_src")
            _bump()
            if added:
                _start_measuring(repo, cfg, references_dir, list(added), rerun=False)
            msg = f"Added {len(added)} song{'s' if len(added) != 1 else ''}. Measuring in the background. " if added else ""
            if known:
                msg += f"{len(known)} already in the bank" + (f", ticked for {song}." if also else ".")
            st.toast(msg.strip())
            st.rerun()


# ---------------------------------------------------------------- measuring
def _render_measure(repo, cfg, references_dir: Path, entries, song, picked, status) -> None:
    todo_all = [e for e in entries if status.get(e.path) != "measured"]
    todo_song = [e for e in todo_all if e.path in set(picked)]
    st.subheader("Measure")
    done = len(entries) - len(todo_all)
    theme.callout(
        f"<b>{done} of {len(entries)} measured.</b> A reference has to be measured once before any song can use it, which takes "
        "about 3-4 minutes per song. It's split into drums, bass, synths/guitars/pads and vocals, then measured as it is and "
        "with the vocals removed (for instrumentals)."
    )
    busy = jobs.is_running("references")
    c1, c2, _ = st.columns([2, 2, 2])
    clicked = None
    if song and todo_song:
        if c1.button(f"Measure {song}'s {len(todo_song)}", type="primary", disabled=busy, key="bank_btn_measure_song"):
            clicked = todo_song
    if todo_all and (not song or len(todo_all) > len(todo_song)):
        if c2.button(f"Measure all {len(todo_all)} unmeasured", type="primary" if not todo_song else "secondary",
                     disabled=busy, key="bank_btn_measure_all"):
            clicked = todo_all
    if not todo_all:
        redo = st.checkbox("Re-measure everything, even songs already done", key="ref_remeasure")
        if redo and st.button(f"Re-measure all {len(entries)}", disabled=busy, key="bank_btn_remeasure"):
            clicked = entries
    if clicked:
        _start_measuring(repo, cfg, references_dir, clicked)


def _auto_measure(repo, cfg, references_dir: Path, entries, song, status) -> None:
    """References a song is using but that aren't measured yet hold its comparison back, so
    they're measured in the background without asking. Once per session per set, so a file
    that can't be read doesn't loop."""
    if jobs.is_running("references"):
        return
    used = set()
    for s in {*repo.list_songs()["song_id"], *([song] if song else [])}:   # the open song may not be analyzed yet
        used |= set(repo.get_song_refs(s))
    todo = [e for e in entries if e.path in used and status.get(e.path) != "measured"]
    sig = tuple(sorted(e.path for e in todo))
    if todo and st.session_state.get("_auto_measured") != sig:
        st.session_state["_auto_measured"] = sig
        _start_measuring(repo, cfg, references_dir, todo, rerun=False)


def _start_measuring(repo, cfg, references_dir: Path, targets: list, rerun: bool = True) -> None:
    cache = references_dir.parent / ".cache"

    def run(report) -> str:
        # Each finished song counts straight away, and one bad file doesn't stop the rest.
        failed: list[str] = []
        for i, entry in enumerate(targets, 1):
            report(f"{i} of {len(targets)}: {entry.title or entry.path}")
            try:
                analyze_reference(entry, references_dir, cfg, repo, cache)
            except Exception as e:  # noqa: BLE001 -- reported below, not swallowed
                failed.append(f"{entry.title or entry.path} ({type(e).__name__}: {e})")
            build_style_envelopes(repo, entry.style)
        msg = f"{len(targets) - len(failed)} of {len(targets)} reference(s) measured."
        if failed:
            msg += " Couldn't measure: " + "; ".join(failed)
        return msg

    jobs.submit("references", f"Measuring {len(targets)} reference{'s' if len(targets) != 1 else ''}", run,
                done_label="References are measured")
    if rerun:
        st.rerun()


# ---------------------------------------------------------------- the song's set
def _render_set_checks(repo, cfg, song: str, entries, picked) -> None:
    key = song_range_key(song, bool((repo.get_song(song) or {}).get("instrumental")))
    df = repo.get_features_for_style(key, entity="ref")
    if df.empty:
        return
    titles = repo.get_ref_titles(key)
    by_path = {e.path: e for e in entries}
    artists = pd.Series([by_path[p].artist for p in picked if p in by_path and by_path[p].artist])
    over = artists.value_counts()
    over = over[over > 3]
    if len(over):
        st.warning(f"More than 3 of {song}'s references are by " + ", ".join(over.index) + ". The range will reflect one engineer's fingerprint.")
    n = df["entity_id"].nunique()
    if n < 8:
        st.caption(f"{song} has {n} measured reference{'s' if n != 1 else ''}. 8 to 20 is ideal; with fewer, treat the comparison as a rough guide.")

    with st.expander(f"Check {song}'s references for an odd one out"):
        st.caption("Measures each reference against the others in this song's set. Every song differs from the rest in a few places, "
                   "so a song only counts as the odd one out when it differs in far more places than the others do.")
        audit = leave_one_out_audit(df, key, lambda v, env: classify_level(v, env, cfg))
        if len(audit) < 4:
            st.caption("This needs at least 4 measured references to say anything useful.")
        odd = audit[audit["verdict"] == ODD]
        different = audit[audit["verdict"] == DIFFERENT]
        if not odd.empty:
            names = ", ".join(titles.get(int(i), str(i)) for i in odd["entity_id"])
            st.warning(f"Stands out from the rest: {names}. Listen to it next to the others and decide whether it belongs with {song}.")
        elif different.empty and len(audit) >= 4:
            st.success("No reference stands out: the set hangs together.")
        table = pd.DataFrame({
            "Reference": [titles.get(int(i), str(i)) for i in audit["entity_id"]],
            "Verdict": audit["verdict"],
            "Areas that differ": audit["n_areas"],
            "Differs most in": [", ".join(dict.fromkeys(feature_name(a) for a in areas[:5])) for areas in audit["areas"]],
        }).sort_values("Areas that differ", ascending=False)
        st.dataframe(table, use_container_width=True, hide_index=True)
    with st.expander(f"See how {song}'s references are spread"):
        feats = sorted(df[df["band"] == ""]["feature"].unique())
        feat = st.selectbox("Measurement", feats, key="ref_dist_feature", format_func=feature_name)
        st.plotly_chart(
            theme.style_figure(px.histogram(df[(df["feature"] == feat) & (df["band"] == "")], x="value", title=feature_name(feat))),
            use_container_width=True,
        )
